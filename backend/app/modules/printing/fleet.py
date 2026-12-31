from __future__ import annotations

import asyncio
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from hashlib import sha256
from typing import Literal
from uuid import UUID

from printstash_core.gcode import declared_print_artifact_format
from printstash_core.printers import PrintArtifactFormat, ProviderCapabilities
from sqlalchemy import ColumnElement, NotNullable, and_, case, func, or_, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.affected import affected
from app.db.models import (
    ArtifactMaterialRequirement,
    CollectionRole,
    CompatibilityPolicy,
    DispatchResolution,
    FeedHoldReason,
    File,
    FilePlateMaterialRequirement,
    FileType,
    JobPriority,
    MaterialSlotState,
    Metadata,
    Model,
    MultipartBuildAttempt,
    OperatorGateState,
    PrintBatch,
    PrintDispatchFailure,
    Printer,
    PrinterDispatchLease,
    PrinterHistorySync,
    PrinterMaterialSlot,
    PrinterProvider,
    PrinterRole,
    PrinterStatus,
    PrinterTool,
    PrintJob,
    PrintJobFeedAssignment,
    PrintJobState,
    RoutingStrategy,
    User,
)
from app.db.models.printing import (
    ACTIVE_PRINT_STATE_PREDICATE,
    ACTIVE_PRINT_STATES,
    PENDING_RELEASE_PREDICATE,
)
from app.db.scopes import live
from app.db.transactions import begin_write
from app.modules.identity import printer_rbac, rbac
from app.modules.media.sliced_gcode import (
    is_sliced_filename,
    plate_filament_rows,
    selected_plate,
)
from app.modules.printing import (
    dispatch_leases,
    feed_assignments,
    history_wait,
    materials,
    print_reviews,
    print_spools,
    printer_refusals,
    production_attempts,
    queue_lanes,
    restored_jobs,
    spool_reservations,
    start_options,
    start_schedule,
)
from app.modules.printing.failure_categories import clear_failure_category
from app.modules.printing.job_lifecycle import PRINT_JOB
from app.modules.printing.maintenance_windows import active_maintenance_ids
from app.modules.printing.native_dispatch import effective_capabilities
from app.modules.printing.plate_reading import PlateReading
from app.modules.printing.printer_files import build_traceable_remote_filename
from app.modules.printing.printer_fit import (
    PrintFit,
    RoutingSnapshot,
    effective_physical_slots,
)
from app.modules.printing.printer_names import FleetMachines, MachineFit
from app.modules.printing.printer_provider import (
    CapabilityLookup,
    can_schedule_printer,
    capabilities_for_provider,
    routing_capabilities,
)
from app.modules.printing.production_costing import finish_job_cost
from app.schemas.fleet import (
    BatchCreate,
    PrinterRoutingUpdate,
    QueueJobCreate,
    QueueJobUpdate,
)
from app.schemas.print_start import StartAsap, StartRequest


class FleetError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


_RESOLVABLE_STATES = frozenset(ACTIVE_PRINT_STATES) - {PrintJobState.QUEUED}
_PRINTER_EXECUTING_STATES = {PrinterStatus.PRINTING, PrinterStatus.PAUSED}
NO_MACHINE_COMPATIBLE_PRINTER = "no_machine_compatible_printer"


def _occupies_its_printer(now: datetime) -> ColumnElement[bool]:
    """A job the printer has been given, whatever its last status says.

    A direct send has no queue claim, and its lease ends when the printer
    acknowledges the start. Until the first progress report arrives the printer
    still looks ready. A start that never shows up stops counting once a report
    could no longer be matched to it, so it cannot reserve the printer forever.
    A Bambu printer can take minutes to show it.
    """
    state = col(PrintJob.state)
    confirmed_at = col(PrintJob.start_confirmed_at)
    bambu_ids = select(Printer.id).where(Printer.provider == PrinterProvider.BAMBU_LAN)
    return or_(
        state == PrintJobState.UPLOADING,
        and_(
            state == PrintJobState.STARTED,
            or_(
                confirmed_at >= now - dispatch_leases.START_OBSERVATION_MAX_AGE,
                and_(
                    confirmed_at >= now - dispatch_leases.NEXT_RUN_NAMED_FOR,
                    col(PrintJob.printer_id).in_(bambu_ids),
                ),
            ),
        ),
        and_(
            col(PrintJob.dispatch_claimed_at).is_not(None),
            state.in_(_RESOLVABLE_STATES),
        ),
    )


def build_routing_snapshot(
    session: Session,
    file_ids: set[int] | None = None,
    *,
    refused: Collection[int] = (),
) -> RoutingSnapshot:
    """Read the fleet for routing.

    ``refused`` names printers that just refused a start, before their recorded
    status says why. They receive nothing, like one being dispatched to or one
    whose history may still tell of a part on its bed.
    """
    now = utcnow()
    printer_rows = session.exec(
        select(Printer, PrinterDispatchLease.job_id, history_wait.unread(now))
        .outerjoin(
            PrinterDispatchLease,
            col(PrinterDispatchLease.printer_id) == col(Printer.id),
        )
        .outerjoin(
            PrinterHistorySync, col(PrinterHistorySync.printer_id) == col(Printer.id)
        )
        .where(live(Printer))
        .order_by(col(Printer.id))
    ).all()
    printers = tuple(printer for printer, _, _ in printer_rows)
    unread_ids = {int(row.id) for row, _, unread in printer_rows if unread and row.id}
    printer_ids = {int(row.id) for row in printers if row.id is not None}
    maintenance_ids = active_maintenance_ids(session, printer_ids, now)
    workload = session.exec(
        select(
            PrintJob.printer_id,
            func.count(col(PrintJob.id)),
            func.max(case((_occupies_its_printer(now), 1), else_=0)),
        )
        .where(
            col(PrintJob.printer_id).in_(printer_ids),
            ACTIVE_PRINT_STATE_PREDICATE,
            live(PrintJob),
        )
        .group_by(col(PrintJob.printer_id))
    ).all()
    counts = {int(pid): count for pid, count, _ in workload if pid is not None}
    dispatching_ids = frozenset(
        int(pid) for pid, _, busy in workload if pid is not None and busy
    )
    dispatching_ids = dispatching_ids.union(
        int(printer.id)
        for printer, lease_job, _ in printer_rows
        if lease_job is not None and printer.id is not None
    )
    pending_release_ids = {
        int(printer_id)
        for printer_id in session.exec(
            select(PrintJob.printer_id).where(
                col(PrintJob.printer_id).in_(printer_ids),
                PENDING_RELEASE_PREDICATE,
                live(PrintJob),
            )
        ).all()
        if printer_id is not None
    }
    slots_by_printer: dict[int, list[PrinterMaterialSlot]] = {}
    tools_by_printer: dict[int, list[PrinterTool]] = {}
    if printer_ids:
        for row in session.exec(
            select(PrinterMaterialSlot).where(
                col(PrinterMaterialSlot.printer_id).in_(printer_ids)
            )
        ).all():
            slots_by_printer.setdefault(row.printer_id, []).append(row)
        for row in session.exec(
            select(PrinterTool).where(col(PrinterTool.printer_id).in_(printer_ids))
        ).all():
            tools_by_printer.setdefault(row.printer_id, []).append(row)
    requirements_by_file: dict[int, list[ArtifactMaterialRequirement]] = {}
    nozzle_by_file: dict[int, float | None] = {}
    machine_by_file: dict[int, str | None] = {}
    artifact_formats_by_file: dict[int, PrintArtifactFormat] = {}
    has_sliced = False
    if file_ids:
        for file_id, filename in session.exec(
            select(NotNullable(col(File.id)), File.original_filename).where(
                col(File.id).in_(file_ids),
                live(File),
            )
        ).all():
            has_sliced |= is_sliced_filename(filename)
            artifact_formats_by_file[int(file_id)] = declared_print_artifact_format(
                filename
            )
        for row in session.exec(
            select(ArtifactMaterialRequirement).where(
                col(ArtifactMaterialRequirement.file_id).in_(file_ids)
            )
        ).all():
            requirements_by_file.setdefault(row.file_id, []).append(row)
        for file_id, nozzle, machine in session.exec(
            select(
                Metadata.file_id, Metadata.nozzle_diameter_mm, Metadata.printer_model
            ).where(col(Metadata.file_id).in_(file_ids))
        ).all():
            nozzle_by_file[int(file_id)] = nozzle
            machine_by_file[int(file_id)] = machine
    requirements_by_plate: dict[
        tuple[int, int], list[FilePlateMaterialRequirement]
    ] = {}
    if file_ids and has_sliced:
        for file_id, number, item in plate_filament_rows(session, file_ids):
            requirements_by_plate.setdefault((file_id, number), []).append(item)
    return RoutingSnapshot(
        requirements_by_plate=requirements_by_plate,
        printers=printers,
        active_maintenance_ids=maintenance_ids,
        active_counts=counts,
        dispatching_printer_ids=dispatching_ids.union(
            refused, unread_ids - pending_release_ids
        ),
        pending_release_ids=frozenset(pending_release_ids),
        slots_by_printer={key: tuple(value) for key, value in slots_by_printer.items()},
        tools_by_printer={key: tuple(value) for key, value in tools_by_printer.items()},
        requirements_by_file={
            key: tuple(value) for key, value in requirements_by_file.items()
        },
        nozzle_by_file=nozzle_by_file,
        artifact_formats_by_file=artifact_formats_by_file,
        machine_by_file=machine_by_file,
        machines=FleetMachines.read(session)
        if any(machine_by_file.values())
        else FleetMachines(),
    )


def _active_maintenance(session: Session, printer_id: int) -> bool:
    return printer_id in active_maintenance_ids(session, (printer_id,), utcnow())


def _waits_only_for_its_bed(printer: Printer, snapshot: RoutingSnapshot | None) -> bool:
    return (
        snapshot is not None
        and printer.id in snapshot.pending_release_ids
        and printer.id not in snapshot.dispatching_printer_ids
        and printer.id not in snapshot.active_maintenance_ids
        and not printer.drain_mode
        and printer.status == PrinterStatus.READY
    )


def _not_ready_reason(
    session: Session,
    printers: Sequence[Printer],
    snapshot: RoutingSnapshot | None,
    otherwise: str,
) -> str:
    if any(_waits_only_for_its_bed(printer, snapshot) for printer in printers):
        return start_schedule.BED_NOT_RELEASED
    if snapshot is not None and any(
        printer.id in snapshot.kept_ids
        and _idle(session, printer, replace(snapshot, kept_ids=frozenset()))
        for printer in printers
    ):
        return start_schedule.KEPT_FOR_SCHEDULED_PRINT
    if printers and all(map(printer_refusals.reports_an_error, printers)):
        return start_schedule.PRINTER_REPORTS_ERROR
    return otherwise


def _idle(session: Session, printer: Printer, snapshot: RoutingSnapshot | None) -> bool:
    if printer.drain_mode or printer.status != PrinterStatus.READY:
        return False
    printer_id = printer.id
    if printer_id is None or printer.deleted_at is not None:
        return False
    if snapshot is None:
        return (
            not _active_maintenance(session, printer_id)
            and session.get(PrinterDispatchLease, printer_id) is None
        )
    return (
        printer_id not in snapshot.dispatching_printer_ids
        and printer_id not in snapshot.active_maintenance_ids
        and printer_id not in snapshot.pending_release_ids
        and printer_id not in snapshot.kept_ids
    )


def _can_take_work(
    session: Session,
    printer: Printer,
    capabilities: ProviderCapabilities | None,
    snapshot: RoutingSnapshot | None,
) -> bool:
    return (
        capabilities is not None
        and can_schedule_printer(effective_capabilities(printer, capabilities))
        and _idle(session, printer, snapshot)
    )


def could_ever_take(
    printer: Printer,
    file_id: int,
    snapshot: RoutingSnapshot,
    *,
    capabilities: CapabilityLookup = capabilities_for_provider,
) -> bool:
    """Whether automatic routing may send the file here once the printer is free."""
    base = routing_capabilities(capabilities, printer.provider)
    if base is None:
        return False
    effective = effective_capabilities(printer, base)
    artifact_format = snapshot.artifact_formats_by_file.get(file_id)
    return (
        can_schedule_printer(effective)
        and (artifact_format is None or effective.accepts_format(artifact_format))
        and snapshot.machine_fit(printer.id, file_id) is not MachineFit.OTHER
    )


def printers_ready_for_work(
    session: Session,
    printer_ids: Collection[int],
    *,
    capabilities: CapabilityLookup = capabilities_for_provider,
) -> list[Printer]:
    """Which of ``printer_ids`` would accept a start now, the default one first."""
    snapshot = build_routing_snapshot(session)
    ready = [
        printer
        for printer in snapshot.printers
        if printer.id in printer_ids
        and _can_take_work(
            session,
            printer,
            routing_capabilities(capabilities, printer.provider),
            snapshot,
        )
    ]
    return sorted(ready, key=lambda printer: not printer.is_default)


def _unambiguous_tracking_spool(
    printer: Printer,
    file_id: int,
    snapshot: RoutingSnapshot,
) -> tuple[int | None, str | None, int | None]:
    """Resolve usage tracking from one matching effective loaded slot."""

    if printer.id is None:
        return None, None, None
    required = {
        row.material_type.strip().casefold()
        for row in snapshot.requirements_by_file.get(file_id, ())
        if row.material_type and row.material_type.strip()
    }
    rows = snapshot.slots_by_printer.get(int(printer.id), ())
    candidates = []
    for row in effective_physical_slots(printer, rows):
        if row.state != MaterialSlotState.LOADED or row.spool_id is None:
            continue
        material = row.material_type.strip().casefold() if row.material_type else None
        if required and material not in required:
            continue
        candidates.append(row)
    unique = {row.spool_id: row for row in candidates}
    if len(unique) != 1:
        return None, None, None
    row = next(iter(unique.values()))
    return row.spool_id, row.spool_name, row.spool_filament_id


def _active_counts(session: Session) -> dict[int, int]:
    return {
        int(printer_id): int(count)
        for printer_id, count in session.exec(
            select(PrintJob.printer_id, func.count(col(PrintJob.id)))
            .where(ACTIVE_PRINT_STATE_PREDICATE, live(PrintJob))
            .group_by(col(PrintJob.printer_id))
        ).all()
        if printer_id is not None
    }


def _artifact_format(
    session: Session,
    file_id: int | None,
    snapshot: RoutingSnapshot | None,
) -> PrintArtifactFormat | None:
    if file_id is None:
        return None
    if snapshot is not None and file_id in snapshot.artifact_formats_by_file:
        return snapshot.artifact_formats_by_file[file_id]
    artifact = session.get(File, file_id)
    if artifact is None or artifact.deleted_at is not None:
        return None
    return declared_print_artifact_format(artifact.original_filename)


def choose_printer(
    session: Session,
    strategy: RoutingStrategy,
    requested_printer_id: int | None,
    *,
    snapshot: RoutingSnapshot | None = None,
    file_id: int | None = None,
    plate_index: int | None = None,
    assignments: list[PrintJobFeedAssignment] | None = None,
    check_feeds: bool = False,
    target_group: str | None = None,
    compatibility_policy: CompatibilityPolicy = CompatibilityPolicy.SAFE,
    check_manual_compatibility: bool = True,
    confirmation: str | None = None,
    capabilities: CapabilityLookup = capabilities_for_provider,
) -> tuple[Printer | None, str | None]:
    """Pick the printer a print goes to, or say why none can take it yet.

    ``confirmation`` is the evidence of a mismatch a person accepted. Only it
    lets a file sliced for another machine through, and only to the printer it
    was given for: no policy and no automatic route does. A material station that
    rules the file out on one printer leaves the print waiting for another, and
    holds it only when none could ever take it.
    """
    if snapshot is None:
        printers = session.exec(
            select(Printer).where(live(Printer)).order_by(col(Printer.id))
        ).all()
    else:
        printers = snapshot.printers
    if target_group is not None:
        printers = [row for row in printers if row.group == target_group]
    artifact_format = _artifact_format(session, file_id, snapshot)

    support = {
        provider: routing_capabilities(capabilities, provider)
        for provider in {row.provider for row in printers}
    }

    def accepts(printer: Printer) -> bool:
        caps = support[printer.provider]
        if caps is None:
            raise FleetError("unknown_provider")
        return artifact_format is None or effective_capabilities(
            printer, caps
        ).accepts_format(artifact_format)

    def ready(printer: Printer) -> bool:
        return _can_take_work(session, printer, support[printer.provider], snapshot)

    fit = PrintFit(
        session=session,
        snapshot=snapshot,
        file_id=file_id,
        plate_index=plate_index,
        policy=compatibility_policy,
        confirmation=confirmation,
        assignments=assignments or (),
    )

    def feed_reason(printer: Printer) -> FeedHoldReason | None:
        return fit.feed_reason(printer) if check_feeds else None

    if strategy == RoutingStrategy.MANUAL:
        printer = next(
            (row for row in printers if row.id == requested_printer_id), None
        )
        if printer is None:
            raise FleetError("printer_not_found")
        if not accepts(printer):
            raise FleetError("artifact_format_not_supported")
        available = ready(printer)
        if available and (reason := feed_reason(printer)):
            return printer, reason
        if check_manual_compatibility and fit.needs_confirmation(printer):
            return printer, materials.CONFIRMATION_REQUIRED
        if available:
            return printer, None
        return printer, _not_ready_reason(
            session, [printer], snapshot, printer_refusals.waiting_reason(printer)
        )
    if strategy == RoutingStrategy.DEFAULT:
        printer = next((row for row in printers if row.is_default), None)
        if printer is None:
            return None, "default_printer_missing"
        if not accepts(printer):
            return None, "no_format_compatible_printer"
        if fit.machine(printer) is MachineFit.OTHER:
            return None, NO_MACHINE_COMPATIBLE_PRINTER
        if fit.mismatched(printer):
            return None, "no_material_compatible_printer"
        if ready(printer):
            return printer, feed_reason(printer)
        return printer, _not_ready_reason(
            session, [printer], snapshot, "default_printer_unavailable"
        )

    candidates = [row for row in printers if fit.machine(row) is not MachineFit.OTHER]
    eligible = [row for row in candidates if ready(row)]
    if not eligible:
        usable = [row for row in candidates if support[row.provider] and accepts(row)]
        others = [row for row in printers if fit.machine(row) is MachineFit.OTHER]
        return None, _not_ready_reason(
            session,
            usable,
            snapshot,
            NO_MACHINE_COMPATIBLE_PRINTER
            if others and (not candidates or any(ready(row) for row in others))
            else "no_eligible_printer",
        )
    eligible = [row for row in eligible if accepts(row)]
    if not eligible:
        return None, "no_format_compatible_printer"
    feedable = [row for row in eligible if fit.station_reason(row) is None]
    if not feedable:
        if all(fit.station_reason(row) for row in candidates if accepts(row)):
            return eligible[0], fit.station_reason(eligible[0])
        return None, "no_eligible_printer"
    eligible = [row for row in feedable if not fit.mismatched(row)]
    if not eligible:
        return None, "no_material_compatible_printer"
    counts = snapshot.active_counts if snapshot is not None else _active_counts(session)
    oldest = datetime.min
    eligible.sort(
        key=lambda row: (
            fit.rank(row),
            fit.machine(row) is not MachineFit.SAME,
            counts.get(row.id or 0, 0),
            row.last_seen_at or oldest,
            row.id or 0,
        )
    )
    for printer in eligible:
        if feed_reason(printer) is None:
            return printer, None
    return eligible[0], feed_reason(eligible[0])


def _queued_request(session: Session, key: str, fingerprint: str) -> PrintJob | None:
    job = session.exec(
        select(PrintJob).where(col(PrintJob.enqueue_request_key) == key)
    ).one_or_none()
    if job is not None and (
        job.enqueue_request_fingerprint != fingerprint or job.deleted_at is not None
    ):
        raise FleetError("enqueue_request_conflict")
    return job


def _queue_request_identity(
    payload: QueueJobCreate | BatchCreate, current_user: User, request_id: UUID
) -> tuple[str, str]:
    key = sha256(f"{current_user.id}:{request_id}".encode()).hexdigest()
    omit = {"compatibility_confirmation"}
    # Preserve fingerprints written by clients that supplied no target.
    if not payload.feed_assignment:
        omit.add("feed_assignment")
    if not payload.start_options:
        omit.add("start_options")
    if payload.spool_selection_target is None:
        omit.add("spool_selection_target")
    if isinstance(payload.start, StartAsap):
        omit.add("start")
    return key, sha256(payload.model_dump_json(exclude=omit).encode()).hexdigest()


def queue_replay(
    session: Session, payload: QueueJobCreate, actor: User, request_id: UUID | None
) -> PrintJob | None:
    if request_id is None:
        return None
    return _queued_request(
        session, *_queue_request_identity(payload, actor, request_id)
    )


def batch_replay(
    session: Session, payload: BatchCreate, actor: User, request_id: UUID | None
) -> tuple[PrintBatch, list[PrintJob]] | None:
    """The batch this exact request already created, if its reply was lost."""
    if request_id is None:
        return None
    first = _queued_request(
        session, *_queue_request_identity(payload, actor, request_id)
    )
    if first is None:
        return None
    assert first.batch_id is not None
    batch = session.get_one(PrintBatch, first.batch_id)
    jobs = session.exec(
        select(PrintJob)
        .where(PrintJob.batch_id == batch.id, live(PrintJob))
        .order_by(col(PrintJob.copy_index))
    ).all()
    return batch, list(jobs)


@dataclass(frozen=True)
class StockAdmission(PlateReading):
    actor: spool_reservations.StockActor
    observation: spool_reservations.StockObservation


async def observe_admission(
    session: Session,
    actor: User,
    *,
    file_id: int,
    plate_index: int | None,
    plan: tuple[print_spools.PlannedSpool, ...],
    selection_target: str | None,
    plate_resolved: bool = False,
) -> StockAdmission | None:
    if not plan or selection_target is None:
        return None
    if actor.id is None or not actor.is_superuser or not actor.is_active:
        raise OperationError("spoolman_permission_denied", kind=ErrorKind.FORBIDDEN)
    artifact = session.get(File, file_id)
    if artifact is None or artifact.deleted_at is not None:
        raise OperationError("file_not_found", kind=ErrorKind.NOT_FOUND)
    if artifact.file_type != FileType.GCODE:
        raise OperationError("file_not_gcode", kind=ErrorKind.INVALID)
    model = session.get(Model, artifact.model_id)
    if model is None or model.deleted_at is not None:
        raise OperationError("file_not_found", kind=ErrorKind.NOT_FOUND)
    artifact_hash = artifact.sha256
    authority = spool_reservations.StockActor(actor.id, actor.auth_version)
    plate = plate_index
    if not plate_resolved:
        session.expunge(artifact)
        session.rollback()
        plate = await asyncio.to_thread(selected_plate, artifact, plate_index)
    print_spools.check_plan(session, file_id, plan, plate)
    session.rollback()
    return StockAdmission(
        file_id,
        artifact_hash,
        plate,
        actor=authority,
        observation=await spool_reservations.observe(authority, selection_target),
    )


def lock_admission(
    session: Session,
    actor: User,
    stock: StockAdmission | None,
    selection_target: str | None,
    printer_id: int | None,
) -> print_spools.VerifiedSpoolTarget:
    """Lock stock before a job flush takes the browse revision and FK locks."""
    if stock is None or stock.actor.user_id != actor.id:
        raise OperationError("stock_review_required", kind=ErrorKind.CONFLICT)
    begin_write(session, immediate=True)
    if printer_id is not None:
        production_attempts.lock_printer(session, printer_id)
        printer_rbac.require_printer_role(session, actor, printer_id, PrinterRole.PRINT)
    spool_reservations.lock_stock(session)
    proof = print_spools.verify_selection_target(session, actor, selection_target)
    if proof is None:
        raise OperationError("spoolman_permission_denied", kind=ErrorKind.FORBIDDEN)
    return proof


def stage_stock_admission(
    session: Session,
    job: PrintJob,
    plan: tuple[print_spools.PlannedSpool, ...],
    selection: print_spools.VerifiedSpoolTarget,
    stock: StockAdmission,
    *,
    direct: bool = False,
    compatibility_confirmation: str | None = None,
) -> None:
    decision = spool_reservations.stage_admission(
        session,
        stock.actor,
        job,
        spool_reservations.StockCandidate(
            file_id=job.file_id,
            plate_index=job.plate_index,
            plan=plan,
            selection_target=selection.token,
            printer_id=job.printer_id,
            printer_name=job.printer_name,
            job_id=job.id,
            priority=job.priority,
        ),
        stock.observation,
        direct=direct,
        compatibility_confirmation=compatibility_confirmation,
    )
    if direct and decision.reason is not None:
        raise OperationError(decision.reason.value, kind=ErrorKind.CONFLICT)


def _require_live_artifact(session: Session, actor: User, artifact: File) -> None:
    model = session.get(Model, artifact.model_id, populate_existing=True)
    if model is None or model.deleted_at is not None or artifact.deleted_at is not None:
        raise FleetError("file_not_found")
    rbac.require_model_collection_role(
        session, actor, model.collection_id, CollectionRole.EDIT
    )


def plate_to_queue(
    session: Session,
    actor: User,
    artifact: File,
    payload: QueueJobCreate | BatchCreate,
    reading: PlateReading | None,
) -> int | None:
    if reading is None:
        return selected_plate(artifact, payload.plate_index)
    if payload.printer_id is not None:
        printer_rbac.require_printer_role(
            session, actor, payload.printer_id, PrinterRole.PRINT
        )
    _require_live_artifact(session, actor, artifact)
    return reading.plate_of(artifact)


def refuse_admission(reason: str | None) -> None:
    """Turn a reason that only a change of the request removes into an error."""
    if reason is not None and (
        reason == materials.CONFIRMATION_REQUIRED or reason in FeedHoldReason
    ):
        raise FleetError(reason)


def _keep_machine_evidence(
    session: Session,
    job: PrintJob,
    snapshot: RoutingSnapshot,
    confirmation: str | None,
) -> None:
    """Store the confirmation routing just relied on: the worker asks for it again."""
    if (
        job.spool_selection_target is None
        and job.routing_strategy is RoutingStrategy.MANUAL
        and snapshot.machine_fit(job.printer_id, job.file_id) is MachineFit.OTHER
    ):
        spool_reservations.set_compatibility_confirmation(session, job, confirmation)


def _require_bound_manual_confirmation(
    session: Session,
    file_id: int,
    printer_id: int,
    plate_index: int | None,
    policy: CompatibilityPolicy,
    confirmation: str | None,
) -> str | None:
    try:
        return materials.require_compatibility_confirmation(
            session, file_id, printer_id, plate_index, policy, confirmation
        )
    except OperationError as exc:
        raise FleetError(exc.code) from exc


def check_feeds(
    session: Session,
    printer: Printer | None,
    artifact_id: int,
    plate_index: int | None,
    payload: QueueJobCreate | BatchCreate,
) -> None:
    try:
        feed_assignments.validate(
            session,
            printer,
            artifact_id,
            plate_index,
            payload.feed_assignment,
            payload.strategy,
        )
        start_options.validate(
            printer, plate_index, payload.start_options, payload.strategy
        )
    except OperationError as exc:
        raise FleetError(exc.code) from exc


def start_target(
    payload: QueueJobCreate | BatchCreate, plate_index: int | None
) -> start_schedule.StartTarget:
    return start_schedule.StartTarget(
        payload.file_id,
        plate_index,
        payload.strategy,
        payload.printer_id,
        payload.target_group,
    )


def _queue_tail(session: Session) -> int:
    position = session.exec(
        select(func.max(col(PrintJob.queue_position))).where(
            PrintJob.state == PrintJobState.QUEUED, live(PrintJob)
        )
    ).one()
    return position if position is not None else 0


def enqueue_job(
    session: Session,
    payload: QueueJobCreate,
    current_user: User,
    *,
    request_id: UUID | None = None,
    stock: StockAdmission | None = None,
    capabilities: CapabilityLookup = capabilities_for_provider,
    plate: PlateReading | None = None,
) -> PrintJob:
    key = fingerprint = None
    if request_id is not None:
        key, fingerprint = _queue_request_identity(payload, current_user, request_id)
        existing = _queued_request(session, key, fingerprint)
        if existing is not None:
            return existing
    plan = payload.requested_plan()
    selection = (
        lock_admission(
            session,
            current_user,
            stock,
            payload.spool_selection_target,
            payload.printer_id,
        )
        if plan and payload.spool_selection_target is not None
        else None
    )
    artifact = session.get(
        File, payload.file_id, populate_existing=selection is not None
    )
    if artifact is None or artifact.deleted_at is not None:
        raise FleetError("file_not_found")
    assert artifact.id is not None
    if artifact.file_type != FileType.GCODE:
        raise FleetError("file_not_gcode")
    plate_index = plate_to_queue(
        session, current_user, artifact, payload, stock or plate
    )
    print_spools.check_plan(session, int(artifact.id), plan, plate_index)
    snapshot = build_routing_snapshot(session, {int(artifact.id)})
    printer, blocked_reason = choose_printer(
        session,
        payload.strategy,
        payload.printer_id,
        capabilities=capabilities,
        snapshot=snapshot,
        file_id=int(artifact.id),
        plate_index=plate_index,
        target_group=payload.target_group,
        compatibility_policy=(
            CompatibilityPolicy.SAFE
            if selection is not None
            else payload.compatibility_policy
        ),
        check_manual_compatibility=selection is None,
        confirmation=payload.compatibility_confirmation,
    )
    refuse_admission(blocked_reason)
    confirmation = None
    if selection is not None and payload.strategy == RoutingStrategy.MANUAL:
        assert printer is not None and printer.id is not None
        confirmation = _require_bound_manual_confirmation(
            session,
            payload.file_id,
            printer.id,
            plate_index,
            payload.compatibility_policy,
            payload.compatibility_confirmation,
        )
    check_feeds(session, printer, int(artifact.id), plate_index, payload)
    start = start_schedule.plan(
        session,
        payload.start,
        start_target(payload, plate_index),
        capabilities=capabilities,
    )
    position = _queue_tail(session)
    override = confirmation is not None or (
        selection is None
        and payload.compatibility_policy == CompatibilityPolicy.ALLOW_MISMATCH
    )
    job = PrintJob(
        printer_id=printer.id if printer else None,
        printer_name=printer.name if printer else None,
        file_id=artifact.id,
        model_id=artifact.model_id,
        remote_filename=build_traceable_remote_filename(
            artifact,
            plate_index=plate_index,
            native_project=printer is not None
            and printer.provider == PrinterProvider.BAMBU_LAN
            and plate_index is not None,
        ),
        plate_index=plate_index,
        state=PrintJobState.QUEUED,
        routing_strategy=payload.strategy,
        queue_position=position + 1,
        blocked_reason=blocked_reason,
        priority=payload.priority,
        target_group=payload.target_group,
        compatibility_policy=payload.compatibility_policy,
        material_override_by=current_user.id if override else None,
        material_override_at=utcnow() if override else None,
        requested_by=current_user.id,
        enqueue_request_key=key,
        enqueue_request_fingerprint=fingerprint,
        created_by=current_user.id,
        updated_by=current_user.id,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    start_schedule.apply(job, start)
    session.add(job)
    try:
        session.flush()
        print_spools.stage_plan(session, job, plan, selection_target=selection)
        if payload.feed_assignment:
            assert current_user.id is not None
            feed_assignments.replace(
                session, job, payload.feed_assignment, current_user.id
            )
        start_options.choose(session, job, payload.start_options)
        _keep_machine_evidence(
            session, job, snapshot, payload.compatibility_confirmation
        )
        if selection is not None and stock is not None:
            stage_stock_admission(
                session,
                job,
                plan,
                selection,
                stock,
                compatibility_confirmation=confirmation,
            )
        session.commit()
    except IntegrityError:
        session.rollback()
        if key is not None and fingerprint is not None:
            existing = _queued_request(session, key, fingerprint)
            if existing is not None:
                return existing
        raise
    session.refresh(job)
    return job


def require_batch_quantity(payload: BatchCreate) -> None:
    if payload.quantity > settings.fleet_batch_max_quantity:
        raise FleetError("batch_quantity_exceeds_limit")


def batch_artifact(session: Session, file_id: int, *, refresh: bool = False) -> File:
    artifact = session.get(File, file_id, populate_existing=refresh)
    if artifact is None or artifact.deleted_at is not None:
        raise FleetError("file_not_found")
    if artifact.file_type != FileType.GCODE:
        raise FleetError("file_not_gcode")
    return artifact


def create_batch(
    session: Session,
    payload: BatchCreate,
    current_user: User,
    *,
    commit: bool = True,
    request_id: UUID | None = None,
    stock: StockAdmission | None = None,
    capabilities: CapabilityLookup = capabilities_for_provider,
    plate: PlateReading | None = None,
) -> tuple[PrintBatch, list[PrintJob]]:
    """Queue every copy or none. The first copy carries the request's identity."""
    key = fingerprint = None
    if request_id is not None:
        replayed = batch_replay(session, payload, current_user, request_id)
        if replayed is not None:
            return replayed
        key, fingerprint = _queue_request_identity(payload, current_user, request_id)
    require_batch_quantity(payload)
    requested_plan = print_spools.plan_from_legacy(
        payload.spool_id, payload.spool_name, payload.spool_filament_id
    )
    selection = (
        lock_admission(
            session,
            current_user,
            stock,
            payload.spool_selection_target,
            payload.printer_id,
        )
        if payload.strategy is RoutingStrategy.MANUAL
        and requested_plan
        and payload.spool_selection_target is not None
        else None
    )
    artifact = batch_artifact(session, payload.file_id, refresh=selection is not None)
    assert artifact.id is not None
    plate_index = plate_to_queue(
        session, current_user, artifact, payload, stock or plate
    )
    start = start_schedule.plan(
        session,
        payload.start,
        start_target(payload, plate_index),
        capabilities=capabilities,
    )
    now = utcnow()
    batch = PrintBatch(
        file_id=int(artifact.id),
        model_id=artifact.model_id,
        quantity=payload.quantity,
        routing_strategy=payload.strategy,
        priority=payload.priority,
        target_group=payload.target_group,
        compatibility_policy=payload.compatibility_policy,
        requested_by=current_user.id,
        created_by=current_user.id,
        updated_by=current_user.id,
        created_at=now,
        updated_at=now,
    )
    session.add(batch)
    session.flush()
    snapshot = build_routing_snapshot(session, {int(artifact.id)})
    position = _queue_tail(session)
    jobs: list[PrintJob] = []
    confirmation = None
    for copy_index in range(1, payload.quantity + 1):
        printer, blocked = choose_printer(
            session,
            payload.strategy,
            payload.printer_id,
            capabilities=capabilities,
            snapshot=snapshot,
            file_id=int(artifact.id),
            plate_index=plate_index,
            target_group=payload.target_group,
            compatibility_policy=payload.compatibility_policy,
            check_manual_compatibility=selection is None,
            confirmation=payload.compatibility_confirmation,
        )
        try:
            refuse_admission(blocked)
        except FleetError:
            session.rollback()
            raise
        if selection is not None and copy_index == 1:
            assert printer is not None and printer.id is not None
            confirmation = _require_bound_manual_confirmation(
                session,
                payload.file_id,
                printer.id,
                plate_index,
                payload.compatibility_policy,
                payload.compatibility_confirmation,
            )
        check_feeds(session, printer, int(artifact.id), plate_index, payload)
        plan = (
            print_spools.plan_from_legacy(
                *_unambiguous_tracking_spool(printer, int(artifact.id), snapshot)
            )
            if printer is not None and payload.strategy != RoutingStrategy.MANUAL
            else requested_plan
        )
        position += 1
        override = confirmation is not None or (
            selection is None
            and payload.compatibility_policy == CompatibilityPolicy.ALLOW_MISMATCH
        )
        job = PrintJob(
            printer_id=printer.id if printer else None,
            printer_name=printer.name if printer else None,
            file_id=int(artifact.id),
            model_id=artifact.model_id,
            batch_id=batch.id,
            copy_index=copy_index,
            remote_filename=build_traceable_remote_filename(
                artifact,
                plate_index=plate_index,
                native_project=printer is not None
                and printer.provider == PrinterProvider.BAMBU_LAN
                and plate_index is not None,
            ),
            plate_index=plate_index,
            state=PrintJobState.QUEUED,
            routing_strategy=payload.strategy,
            queue_position=position,
            priority=payload.priority,
            target_group=payload.target_group,
            compatibility_policy=payload.compatibility_policy,
            blocked_reason=blocked,
            requested_by=current_user.id,
            enqueue_request_key=key if copy_index == 1 else None,
            enqueue_request_fingerprint=fingerprint if copy_index == 1 else None,
            material_override_by=current_user.id if override else None,
            material_override_at=now if override else None,
            created_by=current_user.id,
            updated_by=current_user.id,
            created_at=now,
            updated_at=now,
        )
        start_schedule.apply(job, start)
        session.add(job)
        try:
            session.flush()
        except IntegrityError:
            session.rollback()
            replayed = batch_replay(session, payload, current_user, request_id)
            if replayed is None:
                raise
            return replayed
        print_spools.stage_plan(session, job, plan, selection_target=selection)
        if payload.feed_assignment:
            assert current_user.id is not None
            feed_assignments.replace(
                session, job, payload.feed_assignment, current_user.id
            )
        start_options.choose(session, job, payload.start_options)
        _keep_machine_evidence(
            session, job, snapshot, payload.compatibility_confirmation
        )
        jobs.append(job)
        if printer is not None and printer.id is not None:
            printer_id = int(printer.id)
            snapshot.active_counts[printer_id] = (
                snapshot.active_counts.get(printer_id, 0) + 1
            )
    if selection is not None and stock is not None:
        spool_reservations.stage_batch_admission(
            session,
            stock.actor,
            jobs,
            spool_reservations.StockCandidate(
                file_id=stock.file_id,
                plate_index=plate_index,
                plan=requested_plan,
                selection_target=selection.token,
                priority=payload.priority,
            ),
            stock.observation,
            compatibility_confirmation=confirmation,
        )
    if commit:
        session.commit()
    else:
        session.flush()
    session.refresh(batch)
    for job in jobs:
        session.refresh(job)
    return batch, jobs


def release_bed(job: PrintJob, *, by: int | None) -> None:
    """Let the queue go on after *job*. No one signed in when its label was used."""
    now = utcnow()
    job.operator_gate_state = OperatorGateState.RELEASED
    job.operator_decided_by = by
    job.operator_decided_at = now
    job.updated_by = by
    job.updated_at = now


def operator_decision(
    session: Session,
    job_id: int,
    action: str,
    current_user: User,
) -> PrintJob:
    job = session.get(PrintJob, job_id)
    if job is None or job.deleted_at is not None:
        raise FleetError("queue_job_not_found")
    if action == "release" and restored_jobs.release(session, job, current_user):
        session.commit()
        session.refresh(job)
        return job
    if job.operator_gate_state != OperatorGateState.PENDING:
        raise FleetError("operator_decision_not_pending")
    if job.printer_id is None:
        raise FleetError("printer_not_found")
    printer = require_printer(session, job.printer_id)
    now = utcnow()
    if action == "release":
        release_bed(job, by=current_user.id)
        dispatch_leases.withdraw_earlier_holds(session, job)
    elif action == "hold":
        job.operator_gate_state = OperatorGateState.HELD
        printer.drain_mode = True
        printer.drain_reason = f"Operator hold after job {job.id}"
        printer.drain_updated_at = now
        printer.updated_by = current_user.id
        printer.updated_at = now
        session.add(printer)
        job.operator_decided_by = current_user.id
        job.operator_decided_at = now
        job.updated_by = current_user.id
        job.updated_at = now
    else:
        raise FleetError("operator_decision_invalid")
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


def _lock_queue_mutation(
    session: Session,
    job_id: int,
    *,
    include_lane: bool,
    include_batch: bool = False,
    destination_priority: JobPriority | None = None,
) -> tuple[PrintJob, list[PrintJob]]:
    begin_write(session, immediate=True)
    job = session.get(PrintJob, job_id)
    if job is None:
        raise FleetError("queue_job_not_found")
    scope = col(PrintJob.id) == job_id
    if include_lane:
        scope = or_(
            scope,
            and_(
                col(PrintJob.state) == PrintJobState.QUEUED,
                col(PrintJob.priority) == (destination_priority or job.priority),
                live(PrintJob),
            ),
        )
    if include_batch and job.batch_id is not None:
        scope = or_(
            scope,
            and_(
                col(PrintJob.batch_id) == job.batch_id,
                col(PrintJob.state) == PrintJobState.QUEUED,
                live(PrintJob),
            ),
        )
    locked = session.exec(
        select(PrintJob)
        .where(scope)
        .order_by(col(PrintJob.id))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    if job.deleted_at is not None or job.dedupe_absorbed_at is not None:
        raise FleetError("queue_job_not_found")
    if job.state != PrintJobState.QUEUED:
        raise FleetError("queue_job_not_editable")
    if any(row.spool_selection_target is not None for row in locked):
        spool_reservations.lock_stock(session)
    return job, list(locked)


def _settle_machine_confirmation(
    session: Session, job: PrintJob, evidence: str | None
) -> None:
    """Keep the evidence only while the edited job still relies on it."""
    confirmation = None
    if (
        job.routing_strategy == RoutingStrategy.MANUAL
        and job.compatibility_policy == CompatibilityPolicy.ALLOW_MISMATCH
    ):
        assert job.file_id is not None and job.printer_id is not None
        try:
            confirmation = materials.require_machine_confirmation(
                session,
                job.file_id,
                job.printer_id,
                job.plate_index,
                job.compatibility_policy,
                evidence,
            )
        except OperationError as exc:
            raise FleetError(exc.code) from exc
    spool_reservations.set_compatibility_confirmation(session, job, confirmation)


def _leave_feeds_behind(session: Session, job: PrintJob, actor_id: int) -> None:
    """Drop what was decided about the slots of the printer the job leaves.

    A hold about that printer goes with it, and the next claim asks again.
    """
    assert job.id is not None
    if feed_assignments.selections_for_jobs(session, {job.id}).get(job.id):
        feed_assignments.replace(session, job, [], actor_id)
        feed_assignments.set_hold(job, FeedHoldReason.REQUIRED)
    elif job.hold_reason in (FeedHoldReason.UNSUPPORTED, FeedHoldReason.STATE_UNKNOWN):
        feed_assignments.set_hold(job, None)


def update_queue_job(
    session: Session,
    job_id: int,
    payload: QueueJobUpdate,
    current_user: User,
    *,
    capabilities: CapabilityLookup = capabilities_for_provider,
) -> PrintJob:
    begin_write(session, immediate=True)
    implicit_printer_id = None
    if (
        payload.printer_id is None
        and payload.compatibility_policy == CompatibilityPolicy.ALLOW_MISMATCH
    ):
        current = session.get(PrintJob, job_id, populate_existing=True)
        if current is not None and current.spool_selection_target is not None:
            implicit_printer_id = current.printer_id
    lock_printer_id = payload.printer_id or implicit_printer_id
    if lock_printer_id is not None:
        production_attempts.lock_printer(session, lock_printer_id)
        printer_rbac.require_printer_role(
            session, current_user, lock_printer_id, PrinterRole.PRINT
        )
    job, locked = _lock_queue_mutation(
        session,
        job_id,
        include_lane=payload.queue_position is not None,
        include_batch=payload.start is not None,
        destination_priority=payload.priority,
    )
    if (
        payload.expected_updated_at is not None
        and ensure_utc(job.updated_at) != payload.expected_updated_at
    ) or (implicit_printer_id is not None and job.printer_id != implicit_printer_id):
        raise FleetError("queue_job_changed")
    claimed = affected(
        session,
        update(PrintJob)
        .where(
            col(PrintJob.id) == job_id,
            col(PrintJob.state) == PrintJobState.QUEUED,
            col(PrintJob.updated_at) == job.updated_at,
            live(PrintJob),
        )
        .values(updated_at=job.updated_at),
    )
    if claimed != 1:
        raise FleetError("queue_job_changed")
    original_route = (job.routing_strategy, job.printer_id, job.target_group)
    bound = job.spool_selection_target is not None
    evidence = payload.compatibility_confirmation or (
        spool_reservations.saved_confirmations(session, {job_id}).get(job_id)
    )
    if payload.strategy is not None or "printer_id" in payload.model_fields_set:
        strategy = payload.strategy or job.routing_strategy
        if strategy == RoutingStrategy.MANUAL and payload.printer_id is None:
            raise FleetError("printer_id_required")
        printer, blocked = choose_printer(
            session,
            strategy,
            payload.printer_id,
            capabilities=capabilities,
            snapshot=build_routing_snapshot(session, {job.file_id}),
            file_id=job.file_id,
            plate_index=job.plate_index,
            target_group=(
                payload.target_group
                if "target_group" in payload.model_fields_set
                else job.target_group
            ),
            compatibility_policy=(
                CompatibilityPolicy.SAFE
                if bound
                else payload.compatibility_policy or job.compatibility_policy
            ),
            check_manual_compatibility=not bound,
            confirmation=evidence,
        )
        refuse_admission(blocked)
        job.routing_strategy = strategy
        job.printer_id = printer.id if printer else None
        job.printer_name = printer.name if printer else None
        job.blocked_reason = blocked
    if payload.priority is not None and payload.priority != job.priority:
        job.priority = payload.priority
        lane = session.exec(
            select(PrintJob).where(
                PrintJob.id != job.id,
                PrintJob.state == PrintJobState.QUEUED,
                PrintJob.priority == payload.priority,
                live(PrintJob),
            )
        ).all()
        job.queue_position = max((row.queue_position for row in lane), default=0) + 1
    if "target_group" in payload.model_fields_set:
        job.target_group = payload.target_group
    if payload.compatibility_policy is not None:
        job.compatibility_policy = payload.compatibility_policy
        if (
            not bound
            and payload.compatibility_policy == CompatibilityPolicy.ALLOW_MISMATCH
        ):
            job.material_override_by = current_user.id
            job.material_override_at = utcnow()
    destination_changed = original_route[:2] != (job.routing_strategy, job.printer_id)
    if bound and (destination_changed or payload.compatibility_policy is not None):
        confirmation = None
        if job.routing_strategy == RoutingStrategy.MANUAL and (
            destination_changed
            or payload.compatibility_policy == CompatibilityPolicy.ALLOW_MISMATCH
        ):
            assert job.printer_id is not None
            confirmation = _require_bound_manual_confirmation(
                session,
                job.file_id,
                job.printer_id,
                job.plate_index,
                payload.compatibility_policy or CompatibilityPolicy.SAFE,
                payload.compatibility_confirmation,
            )
        spool_reservations.set_compatibility_confirmation(session, job, confirmation)
        if destination_changed and confirmation is None:
            job.compatibility_policy = CompatibilityPolicy.SAFE
        job.material_override_by = current_user.id if confirmation else None
        job.material_override_at = utcnow() if confirmation else None
    elif destination_changed or payload.compatibility_policy is not None:
        _settle_machine_confirmation(session, job, evidence)
    if payload.queue_position is not None:
        queued = queue_lanes.others(locked, job)
        turn = queue_lanes.turn_among(
            queued,
            job,
            payload.queue_position,
            None
            if current_user.is_superuser
            else printer_rbac.accessible_printer_ids(session, current_user),
        )
        queued.insert(turn, job)
        for position, row in enumerate(queued, start=1):
            row.queue_position = position
            row.updated_at = utcnow()
            session.add(row)
    assert current_user.id is not None
    if payload.feed_assignment is not None:
        printer = (
            session.get(Printer, job.printer_id) if job.printer_id is not None else None
        )
        try:
            feed_assignments.validate(
                session,
                printer,
                job.file_id,
                job.plate_index,
                payload.feed_assignment,
                job.routing_strategy,
            )
        except OperationError as exc:
            raise FleetError(exc.code) from exc
        if bound and payload.feed_assignment:
            plans = print_spools.spools_for_jobs(session, [job_id])
            spool_reservations.require_feed_mapping(
                plans.get(job_id, print_spools.EMPTY).planned,
                spool_reservations.feed_slots(payload.feed_assignment),
            )
        feed_assignments.replace(session, job, payload.feed_assignment, current_user.id)
    elif original_route != (
        job.routing_strategy,
        job.printer_id,
        job.target_group,
    ):
        _leave_feeds_behind(session, job, current_user.id)
    if destination_changed:
        start_options.keep_supported(session, job)
    if payload.start is not None:
        _reschedule_batch(
            session, job, locked, payload.start, current_user, capabilities
        )
    elif original_route != (job.routing_strategy, job.printer_id, job.target_group):
        start_schedule.replan(session, job, capabilities=capabilities)
    start_schedule.quiet_until_start(job)
    job.updated_by = current_user.id
    job.updated_at = utcnow()
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


def _reschedule_batch(
    session: Session,
    job: PrintJob,
    locked: Iterable[PrintJob],
    request: StartRequest,
    current_user: User,
    capabilities: CapabilityLookup,
) -> None:
    """One start time covers every copy still waiting, wherever each is headed."""
    copies = [
        row
        for row in locked
        if row.id == job.id
        or (job.batch_id is not None and row.batch_id == job.batch_id)
    ]
    plans: dict[start_schedule.StartTarget, start_schedule.StartPlan | None] = {}
    for row in copies:
        if row.id != job.id and not current_user.is_superuser:
            if row.printer_id is None:
                raise FleetError("queue_job_not_found")
            printer_rbac.require_printer_role(
                session, current_user, row.printer_id, PrinterRole.PRINT
            )
        target = start_schedule.StartTarget.of(row)
        if target not in plans:
            plans[target] = start_schedule.plan(
                session, request, target, capabilities=capabilities
            )
        start_schedule.apply(row, plans[target])
        row.updated_by = current_user.id
        row.updated_at = utcnow()
        session.add(row)


def delete_queue_job(session: Session, job_id: int, current_user: User) -> PrintJob:
    """Remove a not-yet-dispatched job without fabricating cancelled history."""
    job, locked = _lock_queue_mutation(session, job_id, include_lane=True)
    now = utcnow()
    if job.spool_selection_target is not None:
        spool_reservations.stage_no_start(session, job)
    PRINT_JOB.enter(job, PrintJobState.CANCELLED)
    job.finished_at = now
    job.blocked_reason = None
    job.deleted_at = now
    job.deleted_by = current_user.id
    job.updated_by = current_user.id
    job.updated_at = now
    session.add(job)
    remaining = queue_lanes.others(locked, job)
    for position, row in enumerate(remaining, start=1):
        if row.queue_position != position:
            row.queue_position = position
            row.updated_at = now
            session.add(row)
    session.commit()
    session.refresh(job)
    return job


def resolve_active_job(
    session: Session,
    job_id: int,
    resolution: Literal["cancelled", "failed"],
    current_user: User,
) -> PrintJob:
    """Close stale PrintStash history without sending a printer command.

    An admitted start whose answer is missing cannot be closed here, because an
    idle status can precede it and closing would free the printer. The answer,
    or the expiry of its reservation, moves the job on: ``resolve_dispatch``
    then asks what the printer did. A printer that was deleted has nothing left
    to protect and reports nothing more, so its jobs can always be closed.
    """
    begin_write(session, immediate=True)
    current = session.get(PrintJob, job_id)
    if (
        current is not None
        and current.spool_selection_target
        and current.printer_id is not None
    ):
        production_attempts.lock_printer(session, current.printer_id)
    job = production_attempts.lock_job(session, job_id)
    if job is None or job.deleted_at is not None or job.dedupe_absorbed_at is not None:
        raise FleetError("queue_job_not_found")
    if job.state not in _RESOLVABLE_STATES:
        raise FleetError("queue_job_not_resolvable")
    printer = (
        session.get(Printer, job.printer_id) if job.printer_id is not None else None
    )
    if printer is not None and printer.deleted_at is not None:
        printer = None
    if printer is not None and printer.status in _PRINTER_EXECUTING_STATES:
        raise FleetError("printer_still_active")

    uploading = job.state == PrintJobState.UPLOADING
    start_sent = job.start_requested_at is not None
    if uploading and start_sent and printer is not None:
        raise FleetError("start_unanswered")
    bound_upload = (
        uploading and not start_sent and job.spool_selection_target is not None
    )
    dispatch_leases.lock_stock_settlement(session, [job])
    now = utcnow()
    reached_the_printer = job.state is not PrintJobState.UPLOADING
    PRINT_JOB.enter(
        job,
        PrintJobState.CANCELLED if resolution == "cancelled" else PrintJobState.FAILED,
    )
    job.error = "operator_marked_failed" if resolution == "failed" else None
    job.finished_at = now
    if reached_the_printer:
        dispatch_leases.hold_bed(session, job, printer, part_left=True)
    if bound_upload:
        dispatch_leases.release_unstarted(session, job)
    else:
        finish_job_cost(job)
        attempt = production_attempts.record(
            session, job, observed=True, end_observed=False
        )
        dispatch_leases.release(session, job_id)
        if job.spool_selection_target is not None:
            session.flush()
            spool_reservations.stage_terminal(
                session,
                job,
                production_attempt_id=attempt.id if attempt is not None else None,
            )
    job.blocked_reason = None
    job.updated_by = current_user.id
    job.updated_at = now
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


def resolve_dispatch(
    session: Session, job: PrintJob, resolution: DispatchResolution, user: User
) -> PrintJob:
    if job.spool_selection_target is not None and job.printer_id is not None:
        begin_write(session, immediate=True)
        production_attempts.lock_printer(session, job.printer_id)
    if not dispatch_leases.settle_unknown(session, job, resolution, actor_id=user.id):
        raise FleetError("queue_job_not_resolvable")
    if resolution is DispatchResolution.PRINTED:
        printer = (
            session.get(Printer, job.printer_id) if job.printer_id is not None else None
        )
        dispatch_leases.hold_bed(session, job, printer, part_left=True)
        finish_job_cost(job)
        attempt = production_attempts.record(
            session, job, observed=True, end_observed=False
        )
        if job.spool_selection_target is not None:
            session.flush()
            spool_reservations.stage_terminal(
                session,
                job,
                production_attempt_id=attempt.id if attempt is not None else None,
            )
    session.commit()
    session.refresh(job)
    return job


def retry_queue_job(
    session: Session,
    job_id: int,
    current_user: User,
    *,
    capabilities: CapabilityLookup = capabilities_for_provider,
) -> PrintJob:
    begin_write(session, immediate=True)
    job = production_attempts.lock_job(session, job_id)
    if job is None or job.deleted_at is not None:
        raise FleetError("queue_job_not_found")
    if (
        session.exec(
            select(MultipartBuildAttempt.id).where(
                MultipartBuildAttempt.job_id == job_id
            )
        ).first()
        is not None
    ):
        raise FleetError("build_reprint_requires_new_job")
    if job.state != PrintJobState.FAILED or not job.retryable:
        raise FleetError("queue_job_not_retryable")
    if job.operator_gate_state is OperatorGateState.PENDING:
        raise FleetError("operator_release_required")
    requested_printer_id = (
        job.printer_id if job.routing_strategy == RoutingStrategy.MANUAL else None
    )
    printer, blocked = choose_printer(
        session,
        job.routing_strategy,
        requested_printer_id,
        capabilities=capabilities,
        snapshot=build_routing_snapshot(session, {job.file_id}),
        file_id=job.file_id,
        plate_index=job.plate_index,
        target_group=job.target_group,
        compatibility_policy=(
            CompatibilityPolicy.SAFE
            if job.spool_selection_target is not None
            else job.compatibility_policy
        ),
        check_manual_compatibility=job.spool_selection_target is None,
        confirmation=spool_reservations.saved_confirmations(session, {job_id}).get(
            job_id
        ),
    )
    if job.spool_selection_target is not None:
        spool_reservations.lock_stock(session)
        if printer is not None and job.routing_strategy == RoutingStrategy.MANUAL:
            assert printer.id is not None
            try:
                # The worker rechecks with the printer locked before re-claiming stock.
                spool_reservations.require_saved_compatibility(session, job, printer.id)
            except OperationError as exc:
                if exc.code != materials.CONFIRMATION_REQUIRED:
                    raise FleetError(exc.code) from exc
                blocked = exc.code
        spool_reservations.stage_no_start(session, job)
    failure = PrintDispatchFailure(
        job_id=job_id,
        printer_id=job.printer_id,
        printer_name=job.printer_name,
        error=job.error,
        failed_at=job.finished_at or job.updated_at,
    )
    if production_attempts.retire_for_retry(session, job) is None:
        session.add(failure)
    job.printer_id = printer.id if printer else None
    job.printer_name = printer.name if printer else None
    job.blocked_reason = blocked
    start_schedule.apply(job, None)
    job.operator_gate_state = OperatorGateState.NOT_REQUIRED
    PRINT_JOB.enter(job, PrintJobState.QUEUED)
    job.error = None
    job.retryable = False
    job.dispatch_claimed_at = None
    job.start_requested_at = None
    job.start_confirmed_at = None
    job.updated_by = current_user.id
    job.updated_at = utcnow()
    session.add(job)
    session.flush()
    clear_failure_category(session, job_id)
    print_reviews.forget(session, job)
    session.commit()
    session.refresh(job)
    return job


def update_routing(
    session: Session,
    printer_id: int,
    payload: PrinterRoutingUpdate,
    current_user: User,
    *,
    capabilities: CapabilityLookup = capabilities_for_provider,
) -> Printer:
    begin_write(session, immediate=True)
    printer = session.get(
        Printer, printer_id, with_for_update=True, populate_existing=True
    )
    if printer is None or printer.deleted_at is not None:
        raise FleetError("printer_not_found")
    if payload.is_default is not None:
        if payload.is_default:
            caps = routing_capabilities(capabilities, printer.provider)
            if caps is None or not can_schedule_printer(
                effective_capabilities(printer, caps)
            ):
                raise FleetError("default_printer_conflict")
            for row in session.exec(
                select(Printer).where(Printer.is_default == True)  # noqa: E712
            ).all():
                row.is_default = False
                row.updated_by = current_user.id
                row.updated_at = utcnow()
                session.add(row)
        printer.is_default = payload.is_default
    if payload.drain_mode is not None:
        printer.drain_mode = payload.drain_mode
        printer.drain_updated_at = utcnow()
        if not payload.drain_mode and "drain_reason" not in payload.model_fields_set:
            printer.drain_reason = None
    if "drain_reason" in payload.model_fields_set:
        printer.drain_reason = payload.drain_reason
    printer.updated_by = current_user.id
    printer.updated_at = utcnow()
    session.add(printer)
    try:
        session.flush()
        if payload.is_default:
            start_schedule.replan_for_printer(
                session, printer_id, capabilities=capabilities
            )
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise FleetError("default_printer_conflict") from exc
    session.refresh(printer)
    return printer


def require_printer(session: Session, printer_id: int) -> Printer:
    printer = session.get(Printer, printer_id)
    if printer is None or printer.deleted_at is not None:
        raise FleetError("printer_not_found")
    return printer
