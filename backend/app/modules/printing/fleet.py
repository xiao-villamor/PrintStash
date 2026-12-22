from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import datetime
from hashlib import sha256
from math import isfinite
from typing import Literal
from uuid import UUID

from printstash_core.gcode import declared_print_artifact_format
from printstash_core.printers import PrintArtifactFormat
from sqlalchemy import ColumnElement, NotNullable, and_, case, func, or_, true, update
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
    MaterialSource,
    Metadata,
    Model,
    MultipartBuildAttempt,
    OperatorGateState,
    PrintBatch,
    Printer,
    PrinterDispatchLease,
    PrinterMaintenanceLog,
    PrinterMaintenanceWindow,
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
    FAILED_PRINT_STATE_PREDICATE,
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
    materials,
    print_spools,
    production_attempts,
    restored_jobs,
    spool_reservations,
)
from app.modules.printing.energy import bindings as energy_bindings
from app.modules.printing.failure_categories import clear_failure_category
from app.modules.printing.feed_fit import Feed, FeedFit, Need, fit_requirements
from app.modules.printing.printer_files import build_traceable_remote_filename
from app.modules.printing.printer_provider import capabilities_for_provider
from app.modules.printing.production_costing import finish_job_cost
from app.schemas.fleet import (
    BatchCreate,
    FleetPrinterTelemetry,
    MaintenanceLogCreate,
    MaintenanceLogUpdate,
    MaintenanceWindowCreate,
    MaintenanceWindowUpdate,
    PrinterRoutingUpdate,
    QueueJobCreate,
    QueueJobUpdate,
)


class FleetError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


_ACTIVE_STATES = frozenset(ACTIVE_PRINT_STATES)
_RESOLVABLE_STATES = _ACTIVE_STATES - {PrintJobState.QUEUED}
_PRINTER_EXECUTING_STATES = {PrinterStatus.PRINTING, PrinterStatus.PAUSED}


@dataclass(frozen=True)
class RoutingSnapshot:
    printers: tuple[Printer, ...]
    active_maintenance_ids: frozenset[int]
    active_counts: dict[int, int]
    pending_release_ids: frozenset[int]
    slots_by_printer: dict[int, tuple[PrinterMaterialSlot, ...]]
    tools_by_printer: dict[int, tuple[PrinterTool, ...]]
    requirements_by_file: dict[int, tuple[ArtifactMaterialRequirement, ...]]
    nozzle_by_file: dict[int, float | None]
    dispatching_printer_ids: frozenset[int] = frozenset()
    requirements_by_plate: dict[tuple[int, int], list[FilePlateMaterialRequirement]] = (
        dataclass_field(default_factory=dict)
    )
    artifact_formats_by_file: dict[int, PrintArtifactFormat] = dataclass_field(
        default_factory=dict
    )


def _occupies_its_printer(now: datetime) -> ColumnElement[bool]:
    """A job the printer has been given, whatever its last status says.

    A direct send has no queue claim, and its lease ends when the printer
    acknowledges the start. Until the first progress report arrives the printer
    still looks ready. A start that never shows up stops counting once a report
    could no longer be matched to it, so it cannot reserve the printer forever.
    """
    state = col(PrintJob.state)
    return or_(
        state == PrintJobState.UPLOADING,
        and_(
            state == PrintJobState.STARTED,
            col(PrintJob.start_confirmed_at)
            >= now - dispatch_leases.START_OBSERVATION_MAX_AGE,
        ),
        and_(
            col(PrintJob.dispatch_claimed_at).is_not(None),
            state.in_(_RESOLVABLE_STATES),
        ),
    )


def build_routing_snapshot(
    session: Session, file_ids: set[int] | None = None
) -> RoutingSnapshot:
    now = utcnow()
    printer_rows = session.exec(
        select(Printer, PrinterDispatchLease.job_id)
        .outerjoin(
            PrinterDispatchLease,
            col(PrinterDispatchLease.printer_id) == col(Printer.id),
        )
        .where(live(Printer))
        .order_by(col(Printer.id))
    ).all()
    printers = tuple(printer for printer, _ in printer_rows)
    printer_ids = {int(row.id) for row in printers if row.id is not None}
    maintenance_ids = (
        {
            int(printer_id)
            for printer_id in session.exec(
                select(PrinterMaintenanceWindow.printer_id).where(
                    PrinterMaintenanceWindow.printer_id.in_(printer_ids),  # type: ignore[union-attr]
                    live(PrinterMaintenanceWindow),
                    PrinterMaintenanceWindow.starts_at <= now,
                    PrinterMaintenanceWindow.ends_at > now,
                )
            ).all()
        }
        if printer_ids
        else set()
    )
    workload = session.exec(
        select(
            PrintJob.printer_id,
            func.count(col(PrintJob.id)),
            func.max(case((_occupies_its_printer(now), 1), else_=0)),
        )
        .where(
            col(PrintJob.printer_id).in_(printer_ids),
            col(PrintJob.state).in_(_ACTIVE_STATES),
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
        for printer, lease_job in printer_rows
        if lease_job is not None and printer.id is not None
    )
    pending_release_ids = {
        int(printer_id)
        for printer_id in session.exec(
            select(PrintJob.printer_id).where(
                PrintJob.printer_id.in_(printer_ids),  # type: ignore[union-attr]
                PrintJob.operator_gate_state == OperatorGateState.PENDING,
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
                PrinterMaterialSlot.printer_id.in_(printer_ids)  # type: ignore[union-attr]
            )
        ).all():
            slots_by_printer.setdefault(row.printer_id, []).append(row)
        for row in session.exec(
            select(PrinterTool).where(
                PrinterTool.printer_id.in_(printer_ids)  # type: ignore[union-attr]
            )
        ).all():
            tools_by_printer.setdefault(row.printer_id, []).append(row)
    requirements_by_file: dict[int, list[ArtifactMaterialRequirement]] = {}
    nozzle_by_file: dict[int, float | None] = {}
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
                ArtifactMaterialRequirement.file_id.in_(file_ids)  # type: ignore[union-attr]
            )
        ).all():
            requirements_by_file.setdefault(row.file_id, []).append(row)
        for file_id, nozzle in session.exec(
            select(Metadata.file_id, Metadata.nozzle_diameter_mm).where(
                Metadata.file_id.in_(file_ids)  # type: ignore[union-attr]
            )
        ).all():
            nozzle_by_file[int(file_id)] = nozzle
    requirements_by_plate: dict[
        tuple[int, int], list[FilePlateMaterialRequirement]
    ] = {}
    if file_ids and has_sliced:
        for file_id, number, item in plate_filament_rows(session, file_ids):
            requirements_by_plate.setdefault((file_id, number), []).append(item)
    return RoutingSnapshot(
        requirements_by_plate=requirements_by_plate,
        printers=printers,
        active_maintenance_ids=frozenset(maintenance_ids),
        active_counts=counts,
        dispatching_printer_ids=dispatching_ids,
        pending_release_ids=frozenset(pending_release_ids),
        slots_by_printer={key: tuple(value) for key, value in slots_by_printer.items()},
        tools_by_printer={key: tuple(value) for key, value in tools_by_printer.items()},
        requirements_by_file={
            key: tuple(value) for key, value in requirements_by_file.items()
        },
        nozzle_by_file=nozzle_by_file,
        artifact_formats_by_file=artifact_formats_by_file,
    )


def _active_maintenance(session: Session, printer_id: int) -> bool:
    now = utcnow()
    return (
        session.exec(
            select(PrinterMaintenanceWindow).where(
                PrinterMaintenanceWindow.printer_id == printer_id,
                live(PrinterMaintenanceWindow),
                PrinterMaintenanceWindow.starts_at <= now,
                PrinterMaintenanceWindow.ends_at > now,
            )
        ).first()
        is not None
    )


def _eligible(
    session: Session,
    printer: Printer,
    snapshot: RoutingSnapshot | None = None,
) -> bool:
    caps = capabilities_for_provider(printer.provider)
    maintained = (
        int(printer.id or 0) in snapshot.active_maintenance_ids
        if snapshot is not None
        else _active_maintenance(session, printer.id or 0)
    )
    return (
        printer.deleted_at is None
        and not printer.drain_mode
        and printer.status == PrinterStatus.READY
        and caps.can_upload
        and caps.can_start
        and (
            printer.id not in snapshot.dispatching_printer_ids
            if snapshot is not None
            else session.get(PrinterDispatchLease, printer.id) is None
        )
        and not maintained
        and (
            snapshot is None or int(printer.id or 0) not in snapshot.pending_release_ids
        )
    )


def effective_physical_slots(
    printer: Printer, rows: Iterable[PrinterMaterialSlot]
) -> list[PrinterMaterialSlot]:
    # A Moonraker spool number describes external tracking. Even when a legacy
    # row carries catalog fields, it cannot establish a physical feed. A QIDI
    # Box slot proves occupancy only, and its spool_id holds FilaMan's number.
    provider_current = (
        printer.provider_material_sync_enabled
        and printer.status not in {PrinterStatus.UNKNOWN, PrinterStatus.OFFLINE}
    )
    physical = [
        row
        for row in rows
        if row.source == MaterialSource.MANUAL
        or (
            row.source == MaterialSource.BAMBU_AMS
            and provider_current
            and row.observed_at is not None
        )
    ]
    provider_keys = {
        row.slot_key for row in physical if row.source == MaterialSource.BAMBU_AMS
    }
    return [
        row
        for row in physical
        if row.source != MaterialSource.MANUAL or row.slot_key not in provider_keys
    ]


def _fleet_power(
    snapshot: energy_bindings.PowerSnapshot | None,
) -> dict[str, object] | None:
    if snapshot is None:
        return None
    return {
        "connection_name": snapshot.connection_name,
        "health": snapshot.health,
        "watts": None if snapshot.milliwatts is None else snapshot.milliwatts / 1000,
        "observed_at": snapshot.observed_at,
    }


def _fill_percent(value: float | None) -> float | None:
    # AMS trays report -1 when the fill level is unknown; omit any value outside
    # a real percentage instead of passing a sentinel to the fleet card.
    if value is None or not 0 <= value <= 100:
        return None
    return value


def _compatibility_rank(
    printer: Printer,
    file_id: int | None,
    snapshot: RoutingSnapshot | None,
    plate_index: int | None = None,
) -> int:
    """Return 0 compatible, 1 unknown, 2 known mismatch."""

    if file_id is None or snapshot is None or printer.id is None:
        return 1
    requirements = (
        snapshot.requirements_by_file.get(file_id, ())
        if plate_index is None
        else snapshot.requirements_by_plate.get((file_id, plate_index), [])
    )
    if plate_index is not None and not requirements:
        return 1
    required = {
        row.material_type.strip().casefold()
        for row in requirements
        if row.material_type and row.material_type.strip()
    }
    nozzle = snapshot.nozzle_by_file.get(file_id)
    if not required and nozzle is None:
        return 1
    rows = snapshot.slots_by_printer.get(int(printer.id), ())
    effective = effective_physical_slots(printer, rows)
    explicit = [row for row in effective if row.state != MaterialSlotState.UNKNOWN]
    has_unknown = any(row.state == MaterialSlotState.UNKNOWN for row in effective)
    has_incomplete_loaded = any(
        row.state == MaterialSlotState.LOADED and not row.material_type
        for row in effective
    )
    feed_fit = fit_requirements(
        [
            Need(row.tool_index, row.material_type, row.color_hex)
            for row in requirements
            if row.material_type and row.material_type.strip()
        ],
        [
            Feed(row.material_type, row.color_hex, row.tool_key)
            for row in effective
            if row.state == MaterialSlotState.LOADED
            and row.material_type
            and row.material_type.strip()
        ],
    )
    short = bool(feed_fit.short_types)
    if (
        required
        and explicit
        and not has_unknown
        and not has_incomplete_loaded
        and short
    ):
        return 2
    if required and (not explicit or short):
        return 1
    if feed_fit.fit == FeedFit.UNMAPPED:
        return 1
    if nozzle is not None:
        tool_rows = snapshot.tools_by_printer.get(int(printer.id), ())
        provider_tool_keys = {
            row.tool_key
            for row in tool_rows
            if row.source != MaterialSource.MANUAL
            and printer.provider_material_sync_enabled
            and row.observed_at is not None
            and printer.status not in {PrinterStatus.UNKNOWN, PrinterStatus.OFFLINE}
        }
        effective_tools = [
            row
            for row in tool_rows
            if (
                row.source == MaterialSource.MANUAL
                and row.tool_key not in provider_tool_keys
            )
            or (
                row.source != MaterialSource.MANUAL
                and printer.provider_material_sync_enabled
                and row.observed_at is not None
                and printer.status not in {PrinterStatus.UNKNOWN, PrinterStatus.OFFLINE}
            )
        ]
        nozzles = [
            row.nozzle_diameter_mm
            for row in effective_tools
            if row.nozzle_diameter_mm is not None
        ]
        if not nozzles:
            return 1
        if not any(abs(value - nozzle) <= 0.01 for value in nozzles):
            return 2
    return 0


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
            .where(col(PrintJob.state).in_(_ACTIVE_STATES), live(PrintJob))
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
    if snapshot is not None:
        snapshotted = snapshot.artifact_formats_by_file.get(file_id)
        if snapshotted is not None:
            return snapshotted
    artifact = session.get(File, file_id)
    if artifact is None or artifact.deleted_at is not None:
        return None
    return declared_print_artifact_format(artifact.original_filename)


def _accepts_artifact(
    printer: Printer, artifact_format: PrintArtifactFormat | None
) -> bool:
    return artifact_format is None or capabilities_for_provider(
        printer.provider
    ).accepts_format(artifact_format)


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
) -> tuple[Printer | None, str | None]:
    printers = list(
        snapshot.printers
        if snapshot is not None
        else session.exec(
            select(Printer).where(live(Printer)).order_by(col(Printer.id))
        ).all()
    )
    if target_group is not None:
        printers = [row for row in printers if row.group == target_group]
    artifact_format = _artifact_format(session, file_id, snapshot)

    def feed_reason(printer: Printer) -> str | None:
        if (
            not check_feeds
            or snapshot is None
            or plate_index is None
            or file_id is None
        ):
            return None
        if printer.provider != PrinterProvider.BAMBU_LAN or printer.id is None:
            return None
        slots = {
            row.slot_key: row
            for row in snapshot.slots_by_printer.get(printer.id, ())
            if row.source == MaterialSource.BAMBU_AMS
            and row.observed_at is not None
            and printer.provider_material_sync_enabled
        }
        if assignments:
            if not slots:
                return FeedHoldReason.STATE_UNKNOWN
            for selection in assignments:
                if reason := feed_assignments.selection_reason(selection, slots):
                    return reason
        elif any(key.startswith("ams:") for key in slots):
            needs = snapshot.requirements_by_plate.get((file_id, plate_index), [])
            if not needs:
                return FeedHoldReason.STATE_UNKNOWN
            if len(needs) > 1:
                return FeedHoldReason.REQUIRED
        return None

    if strategy == RoutingStrategy.MANUAL:
        printer = next(
            (row for row in printers if row.id == requested_printer_id), None
        )
        if printer is None:
            raise FleetError("printer_not_found")
        if not _accepts_artifact(printer, artifact_format):
            raise FleetError("artifact_format_not_supported")
        if _eligible(session, printer, snapshot) and (reason := feed_reason(printer)):
            return printer, reason
        if (
            check_manual_compatibility
            and compatibility_policy == CompatibilityPolicy.SAFE
            and _compatibility_rank(printer, file_id, snapshot, plate_index) == 2
        ):
            return printer, materials.CONFIRMATION_REQUIRED
        return (
            printer,
            None if _eligible(session, printer, snapshot) else "printer_unavailable",
        )
    if strategy == RoutingStrategy.DEFAULT:
        printer = next((row for row in printers if row.is_default), None)
        if printer is None:
            return None, "default_printer_missing"
        if not _accepts_artifact(printer, artifact_format):
            return None, "no_format_compatible_printer"
        if (
            _compatibility_rank(printer, file_id, snapshot, plate_index) == 2
            and compatibility_policy == CompatibilityPolicy.SAFE
        ):
            return None, "no_material_compatible_printer"
        return (
            printer,
            feed_reason(printer)
            if _eligible(session, printer, snapshot)
            else "default_printer_unavailable",
        )

    eligible = [row for row in printers if _eligible(session, row, snapshot)]
    if not eligible:
        return None, "no_eligible_printer"
    eligible = [row for row in eligible if _accepts_artifact(row, artifact_format)]
    if not eligible:
        return None, "no_format_compatible_printer"
    if compatibility_policy == CompatibilityPolicy.SAFE:
        eligible = [
            row
            for row in eligible
            if _compatibility_rank(row, file_id, snapshot, plate_index) < 2
        ]
    if not eligible:
        return None, "no_material_compatible_printer"
    counts = snapshot.active_counts if snapshot is not None else _active_counts(session)
    oldest = datetime.min
    eligible.sort(
        key=lambda row: (
            _compatibility_rank(row, file_id, snapshot, plate_index),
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
    if payload.spool_selection_target is None:
        omit.add("spool_selection_target")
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
class StockAdmission:
    actor: spool_reservations.StockActor
    observation: spool_reservations.StockObservation
    file_id: int
    file_hash: str
    plate_index: int | None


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
        authority,
        await spool_reservations.observe(authority, selection_target),
        file_id,
        artifact_hash,
        plate,
    )


def admitted_plate(stock: StockAdmission, artifact: File) -> int | None:
    if stock.file_id != artifact.id or stock.file_hash != artifact.sha256:
        raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)
    return stock.plate_index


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


def enqueue_job(
    session: Session,
    payload: QueueJobCreate,
    current_user: User,
    *,
    request_id: UUID | None = None,
    stock: StockAdmission | None = None,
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
    if selection is not None:
        _require_live_artifact(session, current_user, artifact)
    plate_index = (
        admitted_plate(stock, artifact)
        if stock is not None
        else selected_plate(artifact, payload.plate_index)
    )
    print_spools.check_plan(session, int(artifact.id), plan, plate_index)
    snapshot = build_routing_snapshot(session, {int(artifact.id)})
    printer, blocked_reason = choose_printer(
        session,
        payload.strategy,
        payload.printer_id,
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
    )
    if blocked_reason == materials.CONFIRMATION_REQUIRED:
        raise FleetError(blocked_reason)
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
    try:
        feed_assignments.validate(
            session,
            printer,
            int(artifact.id),
            plate_index,
            payload.feed_assignment,
            payload.strategy,
        )
    except OperationError as exc:
        raise FleetError(exc.code) from exc
    queued = session.exec(
        select(PrintJob).where(
            PrintJob.state == PrintJobState.QUEUED,
            live(PrintJob),
        )
    ).all()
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
        queue_position=max((row.queue_position for row in queued), default=0) + 1,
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
    session.add(job)
    try:
        session.flush()
        print_spools.stage_plan(session, job, plan, selection_target=selection)
        if payload.feed_assignment:
            assert current_user.id is not None
            feed_assignments.replace(
                session, job, payload.feed_assignment, current_user.id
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


def create_batch(
    session: Session,
    payload: BatchCreate,
    current_user: User,
    *,
    commit: bool = True,
    request_id: UUID | None = None,
    stock: StockAdmission | None = None,
) -> tuple[PrintBatch, list[PrintJob]]:
    """Queue every copy or none. The first copy carries the request's identity."""
    key = fingerprint = None
    if request_id is not None:
        replayed = batch_replay(session, payload, current_user, request_id)
        if replayed is not None:
            return replayed
        key, fingerprint = _queue_request_identity(payload, current_user, request_id)
    if payload.quantity > settings.fleet_batch_max_quantity:
        raise FleetError("batch_quantity_exceeds_limit")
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
    artifact = session.get(
        File, payload.file_id, populate_existing=selection is not None
    )
    if artifact is None or artifact.deleted_at is not None:
        raise FleetError("file_not_found")
    assert artifact.id is not None
    if artifact.file_type != FileType.GCODE:
        raise FleetError("file_not_gcode")
    if selection is not None:
        _require_live_artifact(session, current_user, artifact)
    plate_index = (
        admitted_plate(stock, artifact)
        if stock is not None
        else selected_plate(artifact, payload.plate_index)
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
    queued = session.exec(
        select(PrintJob).where(
            PrintJob.state == PrintJobState.QUEUED,
            live(PrintJob),
        )
    ).all()
    position = max((row.queue_position for row in queued), default=0)
    jobs: list[PrintJob] = []
    confirmation = None
    for copy_index in range(1, payload.quantity + 1):
        printer, blocked = choose_printer(
            session,
            payload.strategy,
            payload.printer_id,
            snapshot=snapshot,
            file_id=int(artifact.id),
            plate_index=plate_index,
            target_group=payload.target_group,
            compatibility_policy=payload.compatibility_policy,
            check_manual_compatibility=selection is None,
        )
        if blocked == materials.CONFIRMATION_REQUIRED:
            session.rollback()
            raise FleetError(blocked)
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
        try:
            feed_assignments.validate(
                session,
                printer,
                int(artifact.id),
                plate_index,
                payload.feed_assignment,
                payload.strategy,
            )
        except OperationError as exc:
            raise FleetError(exc.code) from exc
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
    printer = _printer_or_error(session, job.printer_id)
    now = utcnow()
    if action == "release":
        job.operator_gate_state = OperatorGateState.RELEASED
    elif action == "hold":
        job.operator_gate_state = OperatorGateState.HELD
        printer.drain_mode = True
        printer.drain_reason = f"Operator hold after job {job.id}"
        printer.drain_updated_at = now
        printer.updated_by = current_user.id
        printer.updated_at = now
        session.add(printer)
    else:
        raise FleetError("operator_decision_invalid")
    job.operator_decided_by = current_user.id
    job.operator_decided_at = now
    job.updated_by = current_user.id
    job.updated_at = now
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


def list_queue(session: Session) -> list[PrintJob]:
    return list_queue_page(session)


def _visible_jobs(
    printer_ids: set[int], include_unassigned_queue: bool
) -> ColumnElement[bool]:
    assigned = col(PrintJob.printer_id).in_(printer_ids)
    if include_unassigned_queue:
        return or_(
            assigned,
            and_(
                col(PrintJob.printer_id).is_(None),
                col(PrintJob.state) == PrintJobState.QUEUED,
            ),
        )
    return assigned


def queue_order():
    """Fleet display order within the assigned queue and ordinary list."""
    return (
        case(
            (col(PrintJob.priority) == JobPriority.RUSH, 0),
            (col(PrintJob.priority) == JobPriority.NORMAL, 1),
            else_=2,
        ),
        col(PrintJob.queue_position),
        col(PrintJob.created_at),
        col(PrintJob.id),
    )


def list_queue_page(
    session: Session,
    *,
    history_limit: int = 20,
    history_offset: int = 0,
    visible_printer_ids: set[int] | None = None,
    include_unassigned_queue: bool = False,
) -> list[PrintJob]:
    if visible_printer_ids == set() and not include_unassigned_queue:
        return []
    visibility = (
        _visible_jobs(visible_printer_ids, include_unassigned_queue)
        if visible_printer_ids is not None
        else True
    )
    active = list(
        session.exec(
            select(PrintJob)
            .where(ACTIVE_PRINT_STATE_PREDICATE, live(PrintJob), visibility)
            .order_by(*queue_order())
        ).all()
    )
    terminal = list(
        session.exec(
            select(PrintJob)
            .where(
                PrintJob.state.notin_(_ACTIVE_STATES),  # type: ignore[union-attr]
                live(PrintJob),
                # Unassigned Jobs are visible only while queued, so the
                # terminal page can use its printer index without an OR.
                col(PrintJob.printer_id).in_(visible_printer_ids)
                if visible_printer_ids is not None
                else True,
            )
            .order_by(
                PrintJob.finished_at.desc(),  # type: ignore[union-attr]
                PrintJob.created_at.desc(),  # type: ignore[attr-defined]
                PrintJob.id.desc(),  # type: ignore[union-attr]
            )
            .offset(history_offset)
            .limit(history_limit)
        ).all()
    )
    return [*active, *terminal]


def _lock_queue_mutation(
    session: Session,
    job_id: int,
    *,
    include_lane: bool,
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


def update_queue_job(
    session: Session,
    job_id: int,
    payload: QueueJobUpdate,
    current_user: User,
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
        destination_priority=payload.priority,
    )
    if (
        payload.expected_updated_at and job.updated_at != payload.expected_updated_at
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
    if payload.strategy is not None or "printer_id" in payload.model_fields_set:
        strategy = payload.strategy or job.routing_strategy
        if strategy == RoutingStrategy.MANUAL and payload.printer_id is None:
            raise FleetError("printer_id_required")
        printer, blocked = choose_printer(
            session,
            strategy,
            payload.printer_id,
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
        )
        if blocked == materials.CONFIRMATION_REQUIRED:
            raise FleetError(blocked)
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
    if payload.queue_position is not None:
        queued = _locked_queue_lane(locked, job)
        index = min(payload.queue_position - 1, len(queued))
        queued.insert(index, job)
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
    ) and (feed_assignments.selections_for_jobs(session, {job_id}).get(job_id)):
        feed_assignments.replace(session, job, [], current_user.id)
        feed_assignments.set_hold(job, FeedHoldReason.REQUIRED)
    job.updated_by = current_user.id
    job.updated_at = utcnow()
    session.add(job)
    session.commit()
    session.refresh(job)
    return job


def _locked_queue_lane(rows: list[PrintJob], job: PrintJob) -> list[PrintJob]:
    return sorted(
        (
            row
            for row in rows
            if row.id != job.id
            and row.priority == job.priority
            and row.state == PrintJobState.QUEUED
            and row.deleted_at is None
        ),
        key=lambda row: (row.queue_position, row.created_at, row.id or 0),
    )


def delete_queue_job(session: Session, job_id: int, current_user: User) -> PrintJob:
    """Remove a not-yet-dispatched job without fabricating cancelled history."""
    job, locked = _lock_queue_mutation(session, job_id, include_lane=True)
    now = utcnow()
    if job.spool_selection_target is not None:
        spool_reservations.stage_no_start(session, job)
    job.state = PrintJobState.CANCELLED
    job.finished_at = now
    job.blocked_reason = None
    job.deleted_at = now
    job.deleted_by = current_user.id
    job.updated_by = current_user.id
    job.updated_at = now
    session.add(job)
    remaining = _locked_queue_lane(locked, job)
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
    """Close stale PrintStash history without sending a printer command."""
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
    if printer is not None and printer.status in _PRINTER_EXECUTING_STATES:
        raise FleetError("printer_still_active")

    bound_upload = (
        job.spool_selection_target is not None and job.state == PrintJobState.UPLOADING
    )
    if bound_upload and job.start_requested_at is not None:
        # An idle snapshot can precede publication of the admitted command.
        raise FleetError("queue_job_not_resolvable")
    dispatch_leases.lock_stock_settlement(session, [job])
    now = utcnow()
    reached_the_printer = job.state is not PrintJobState.UPLOADING
    job.state = (
        PrintJobState.CANCELLED if resolution == "cancelled" else PrintJobState.FAILED
    )
    job.error = "operator_marked_failed" if resolution == "failed" else None
    job.finished_at = now
    if reached_the_printer:
        dispatch_leases.hold_bed(job, printer)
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
        dispatch_leases.hold_bed(job, printer)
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


def retry_queue_job(session: Session, job_id: int, current_user: User) -> PrintJob:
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
    production_attempts.retire_for_retry(session, job)
    job.printer_id = printer.id if printer else None
    job.printer_name = printer.name if printer else None
    job.blocked_reason = blocked
    job.operator_gate_state = OperatorGateState.NOT_REQUIRED
    job.state = PrintJobState.QUEUED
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
    session.commit()
    session.refresh(job)
    return job


def update_routing(
    session: Session,
    printer_id: int,
    payload: PrinterRoutingUpdate,
    current_user: User,
) -> Printer:
    printer = session.get(Printer, printer_id)
    if printer is None or printer.deleted_at is not None:
        raise FleetError("printer_not_found")
    if payload.is_default is not None:
        if payload.is_default:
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
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise FleetError("default_printer_conflict") from exc
    session.refresh(printer)
    return printer


def _printer_or_error(session: Session, printer_id: int) -> Printer:
    printer = session.get(Printer, printer_id)
    if printer is None or printer.deleted_at is not None:
        raise FleetError("printer_not_found")
    return printer


def create_maintenance_window(
    session: Session,
    printer_id: int,
    payload: MaintenanceWindowCreate,
    current_user: User,
) -> PrinterMaintenanceWindow:
    row = add_maintenance_window(session, printer_id, payload, current_user)
    session.commit()
    session.refresh(row)
    return row


def add_maintenance_window(
    session: Session,
    printer_id: int,
    payload: MaintenanceWindowCreate,
    current_user: User,
) -> PrinterMaintenanceWindow:
    _printer_or_error(session, printer_id)
    row = PrinterMaintenanceWindow(
        printer_id=printer_id,
        starts_at=payload.starts_at,
        ends_at=payload.ends_at,
        reason=payload.reason,
        created_by=current_user.id,
        updated_by=current_user.id,
    )
    session.add(row)
    return row


def list_maintenance_windows(
    session: Session, printer_id: int
) -> list[PrinterMaintenanceWindow]:
    _printer_or_error(session, printer_id)
    return list(
        session.exec(
            select(PrinterMaintenanceWindow)
            .where(
                PrinterMaintenanceWindow.printer_id == printer_id,
                live(PrinterMaintenanceWindow),
            )
            .order_by(col(PrinterMaintenanceWindow.starts_at))
        ).all()
    )


def update_maintenance_window(
    session: Session,
    printer_id: int,
    window_id: int,
    payload: MaintenanceWindowUpdate,
    current_user: User,
) -> PrinterMaintenanceWindow:
    row = session.get(PrinterMaintenanceWindow, window_id)
    if row is None or row.printer_id != printer_id or row.deleted_at is not None:
        raise FleetError("maintenance_window_not_found")
    starts_at = payload.starts_at or ensure_utc(row.starts_at)
    ends_at = payload.ends_at or ensure_utc(row.ends_at)
    if ends_at <= starts_at:
        raise FleetError("maintenance_window_invalid")
    row.starts_at = starts_at
    row.ends_at = ends_at
    if "reason" in payload.model_fields_set:
        row.reason = payload.reason
    row.updated_by = current_user.id
    row.updated_at = utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def delete_maintenance_window(
    session: Session, printer_id: int, window_id: int, current_user: User
) -> None:
    row = session.get(PrinterMaintenanceWindow, window_id)
    if row is None or row.printer_id != printer_id or row.deleted_at is not None:
        raise FleetError("maintenance_window_not_found")
    row.deleted_at = utcnow()
    row.deleted_by = current_user.id
    row.updated_by = current_user.id
    row.updated_at = utcnow()
    session.add(row)
    session.commit()


def create_maintenance_log(
    session: Session,
    printer_id: int,
    payload: MaintenanceLogCreate,
    current_user: User,
) -> PrinterMaintenanceLog:
    _printer_or_error(session, printer_id)
    row = PrinterMaintenanceLog(
        printer_id=printer_id,
        performed_at=payload.performed_at or utcnow(),
        category=payload.category.strip(),
        note=payload.note.strip(),
        counter_value=payload.counter_value,
        counter_unit=payload.counter_unit,
        created_by=current_user.id,
        updated_by=current_user.id,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def list_maintenance_log(
    session: Session, printer_id: int
) -> list[PrinterMaintenanceLog]:
    _printer_or_error(session, printer_id)
    return list(
        session.exec(
            select(PrinterMaintenanceLog)
            .where(
                PrinterMaintenanceLog.printer_id == printer_id,
                live(PrinterMaintenanceLog),
            )
            .order_by(col(PrinterMaintenanceLog.performed_at).desc())
        ).all()
    )


def update_maintenance_log(
    session: Session,
    printer_id: int,
    log_id: int,
    payload: MaintenanceLogUpdate,
    current_user: User,
) -> PrinterMaintenanceLog:
    row = session.get(PrinterMaintenanceLog, log_id)
    if row is None or row.printer_id != printer_id or row.deleted_at is not None:
        raise FleetError("maintenance_log_not_found")
    for field in (
        "performed_at",
        "category",
        "note",
        "counter_value",
        "counter_unit",
    ):
        if field in payload.model_fields_set:
            value = getattr(payload, field)
            if isinstance(value, str):
                value = value.strip()
            setattr(row, field, value)
    row.updated_by = current_user.id
    row.updated_at = utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def delete_maintenance_log(
    session: Session, printer_id: int, log_id: int, current_user: User
) -> None:
    row = session.get(PrinterMaintenanceLog, log_id)
    if row is None or row.printer_id != printer_id or row.deleted_at is not None:
        raise FleetError("maintenance_log_not_found")
    row.deleted_at = utcnow()
    row.deleted_by = current_user.id
    row.updated_by = current_user.id
    row.updated_at = utcnow()
    session.add(row)
    session.commit()


def _observed_number(value: object) -> float | None:
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and isfinite(value)
    ):
        return float(value)
    return None


def _fleet_telemetry(
    status: PrinterStatus, snapshot: Mapping[str, Mapping[str, object]] | None
) -> FleetPrinterTelemetry | None:
    if (
        snapshot is None
        or status is PrinterStatus.OFFLINE
        or snapshot.get("webhooks", {}).get("state") == "shutdown"
    ):
        return None

    nozzle = _observed_number(snapshot.get("extruder", {}).get("temperature"))
    bed = _observed_number(snapshot.get("heater_bed", {}).get("temperature"))
    fan = _observed_number(snapshot.get("fan", {}).get("speed"))
    if fan is not None and not 0 <= fan <= 1:
        fan = None
    if nozzle is None and bed is None and fan is None:
        return None
    return FleetPrinterTelemetry(nozzle_c=nozzle, bed_c=bed, part_fan_speed=fan)


def fleet_summary(
    session: Session,
    printer_ids: set[int] | None = None,
    *,
    snapshots: Mapping[int, Mapping[str, Mapping[str, object]]] | None = None,
    include_unassigned_queue: bool = False,
) -> dict[str, object]:
    cached_snapshots = snapshots if snapshots is not None else {}
    printer_stmt = select(Printer).where(live(Printer))
    # Terminal history is nearly all of print_jobs, and of it the summary only
    # counts failures. Read the live working set instead: queued and running
    # jobs, and jobs awaiting an operator's release whatever state they
    # reached, each through its own partial index.
    job_stmt = select(PrintJob).where(
        live(PrintJob),
        or_(ACTIVE_PRINT_STATE_PREDICATE, PENDING_RELEASE_PREDICATE),
    )
    window_stmt = select(PrinterMaintenanceWindow).where(live(PrinterMaintenanceWindow))
    if printer_ids is not None:
        printer_stmt = printer_stmt.where(Printer.id.in_(printer_ids))  # type: ignore[union-attr]
        job_stmt = job_stmt.where(_visible_jobs(printer_ids, include_unassigned_queue))
        window_stmt = window_stmt.where(
            PrinterMaintenanceWindow.printer_id.in_(printer_ids)  # type: ignore[union-attr]
        )
    printers = list(session.exec(printer_stmt).all()) if printer_ids != set() else []
    reads_jobs = printer_ids != set() or include_unassigned_queue
    jobs = list(session.exec(job_stmt).all()) if reads_jobs else []
    # An unassigned job is visible only while queued, so a failure is visible
    # exactly when its printer is, and the count reads the live-failures index
    # alone.
    failed_jobs = (
        session.exec(
            select(func.count())
            .select_from(PrintJob)
            .where(
                FAILED_PRINT_STATE_PREDICATE,
                live(PrintJob),
                col(PrintJob.printer_id).in_(printer_ids)
                if printer_ids is not None
                else true(),
            )
        ).one()
        if reads_jobs
        else 0
    )
    jobs_by_printer: dict[int | None, list[PrintJob]] = {}
    for row in jobs:
        jobs_by_printer.setdefault(row.printer_id, []).append(row)
    now = utcnow()
    maintenance_printers = {
        row.printer_id
        for row in session.exec(
            window_stmt.where(
                PrinterMaintenanceWindow.starts_at <= now,
                PrinterMaintenanceWindow.ends_at > now,
            )
        ).all()
    }
    active_states = {
        PrintJobState.UPLOADING,
        PrintJobState.STARTED,
        PrintJobState.PRINTING,
        PrintJobState.PAUSED,
    }
    ids = {int(row.id) for row in printers if row.id is not None}
    slots = (
        list(
            session.exec(
                select(PrinterMaterialSlot).where(
                    PrinterMaterialSlot.printer_id.in_(ids)  # type: ignore[union-attr]
                )
            ).all()
        )
        if ids
        else []
    )
    tools = (
        list(
            session.exec(
                select(PrinterTool).where(
                    PrinterTool.printer_id.in_(ids)  # type: ignore[union-attr]
                )
            ).all()
        )
        if ids
        else []
    )
    power = energy_bindings.power_snapshots(session, ids)
    priority_rank = {JobPriority.RUSH: 0, JobPriority.NORMAL: 1, JobPriority.LOW: 2}
    board: list[dict[str, object]] = []
    for printer in printers:
        printer_id = int(printer.id or 0)
        snapshot = cached_snapshots.get(printer_id)
        stats = snapshot.get("print_stats", {}) if snapshot is not None else {}
        reported_filename = stats.get("filename")
        running_filename = (
            reported_filename
            if printer.status in {PrinterStatus.PRINTING, PrinterStatus.PAUSED}
            and stats.get("state") in ("printing", "paused", "running")
            and isinstance(reported_filename, str)
            and reported_filename.strip()
            else None
        )
        printer_jobs = jobs_by_printer.get(printer_id, [])
        current = max(
            (row for row in printer_jobs if row.state in active_states),
            key=lambda row: (
                row.remote_filename == running_filename,
                row.updated_at,
                row.id or 0,
            ),
            default=None,
        )
        live_progress = (
            _observed_number(snapshot.get("virtual_sdcard", {}).get("progress"))
            if snapshot and running_filename
            else None
        )
        if live_progress is not None and not 0 <= live_progress <= 1:
            live_progress = None
        minutes = (
            _observed_number(stats.get("remaining_minutes"))
            if running_filename
            else None
        )
        queued = sorted(
            (row for row in printer_jobs if row.state == PrintJobState.QUEUED),
            key=lambda row: (
                priority_rank.get(row.priority, 1),
                row.queue_position,
                row.created_at,
                row.id or 0,
            ),
        )
        next_job = queued[0] if queued else None
        effective_slots = effective_physical_slots(
            printer, (row for row in slots if row.printer_id == printer_id)
        )
        loaded_slots = [
            row for row in effective_slots if row.state == MaterialSlotState.LOADED
        ]
        printer_tools = [row for row in tools if row.printer_id == printer_id]
        provider_tool_keys = {
            row.tool_key
            for row in printer_tools
            if row.source != MaterialSource.MANUAL
            and printer.provider_material_sync_enabled
            and row.observed_at is not None
            and printer.status not in {PrinterStatus.UNKNOWN, PrinterStatus.OFFLINE}
        }
        effective_tools = [
            row
            for row in printer_tools
            if (
                row.source == MaterialSource.MANUAL
                and row.tool_key not in provider_tool_keys
            )
            or (
                row.source != MaterialSource.MANUAL
                and printer.provider_material_sync_enabled
                and row.observed_at is not None
                and printer.status not in {PrinterStatus.UNKNOWN, PrinterStatus.OFFLINE}
            )
        ]
        known_nozzle = next(
            (
                row.nozzle_diameter_mm
                for row in effective_tools
                if row.nozzle_diameter_mm is not None
            ),
            None,
        )
        board.append(
            {
                "printer_id": printer_id,
                "name": printer.name,
                "status": printer.status.value,
                "progress": live_progress
                if live_progress is not None
                else (
                    current.progress
                    if current
                    and (
                        not running_filename
                        or current.remote_filename == running_filename
                    )
                    else None
                ),
                "remaining_minutes": int(minutes)
                if minutes is not None and minutes >= 0 and minutes.is_integer()
                else None,
                "group": printer.group,
                "loaded_slots": [
                    " · ".join(
                        value
                        for value in (row.label, row.material_type, row.color_hex)
                        if value
                    )
                    for row in loaded_slots
                ],
                "loaded_material_slots": [
                    {
                        "slot_key": row.slot_key,
                        "label": row.label,
                        "material_type": row.material_type,
                        "material_brand": row.material_brand,
                        "spool_filament_id": row.spool_filament_id,
                        "color_hex": row.color_hex,
                        "spool_id": row.spool_id,
                        "spool_name": row.spool_name,
                        "remain_percent": _fill_percent(row.remain_percent),
                    }
                    for row in loaded_slots
                ],
                "telemetry": _fleet_telemetry(printer.status, snapshot),
                "power": _fleet_power(power.get(printer_id)),
                "nozzle_diameter_mm": known_nozzle,
                "current_job_id": current.id if current else None,
                "current_job_name": running_filename
                if running_filename is not None
                else (current.remote_filename if current else None),
                "current_priority": current.priority if current else None,
                "next_job_id": next_job.id if next_job else None,
                "next_job_name": next_job.remote_filename if next_job else None,
                "next_priority": next_job.priority if next_job else None,
                "drain_mode": printer.drain_mode,
                "maintenance": printer_id in maintenance_printers,
                "pending_operator_release": any(
                    row.operator_gate_state == OperatorGateState.PENDING
                    for row in printer_jobs
                ),
            }
        )
    return {
        "total_printers": len(printers),
        "queued_jobs": sum(row.state == PrintJobState.QUEUED for row in jobs),
        "active_jobs": sum(row.state in active_states for row in jobs),
        "draining_printers": sum(row.drain_mode for row in printers),
        "maintenance_printers": len(maintenance_printers),
        "attention_jobs": failed_jobs
        + sum(
            row.state == PrintJobState.QUEUED and row.blocked_reason is not None
            for row in jobs
        ),
        "printers": board,
    }
