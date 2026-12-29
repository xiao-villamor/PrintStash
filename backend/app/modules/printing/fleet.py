from __future__ import annotations

import asyncio
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from dataclasses import field as dataclass_field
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
    start_schedule,
)
from app.modules.printing.failure_categories import clear_failure_category
from app.modules.printing.feed_fit import Feed, FeedFit, Need, fit_requirements
from app.modules.printing.native_dispatch import effective_capabilities
from app.modules.printing.plate_reading import PlateReading
from app.modules.printing.printer_files import build_traceable_remote_filename
from app.modules.printing.printer_provider import (
    CapabilityLookup,
    can_schedule_printer,
    capabilities_for_provider,
    routing_capabilities,
)
from app.modules.printing.production_costing import finish_job_cost
from app.schemas.fleet import (
    BatchCreate,
    MaintenanceLogCreate,
    MaintenanceLogUpdate,
    MaintenanceWindowCreate,
    MaintenanceWindowUpdate,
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
    session: Session,
    file_ids: set[int] | None = None,
    *,
    refused: Collection[int] = (),
) -> RoutingSnapshot:
    """Read the fleet for routing.

    ``refused`` names printers that just refused a start, before their recorded
    status says why. They receive nothing, like one being dispatched to.
    """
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
        for printer, lease_job in printer_rows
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
        for file_id, nozzle in session.exec(
            select(Metadata.file_id, Metadata.nozzle_diameter_mm).where(
                col(Metadata.file_id).in_(file_ids)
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
        active_maintenance_ids=maintenance_ids,
        active_counts=counts,
        dispatching_printer_ids=dispatching_ids.union(refused),
        pending_release_ids=frozenset(pending_release_ids),
        slots_by_printer={key: tuple(value) for key, value in slots_by_printer.items()},
        tools_by_printer={key: tuple(value) for key, value in tools_by_printer.items()},
        requirements_by_file={
            key: tuple(value) for key, value in requirements_by_file.items()
        },
        nozzle_by_file=nozzle_by_file,
        artifact_formats_by_file=artifact_formats_by_file,
    )


def active_maintenance_ids(
    session: Session, printer_ids: Collection[int], now: datetime
) -> frozenset[int]:
    if not printer_ids:
        return frozenset()
    query = (
        select(PrinterMaintenanceWindow.printer_id)
        .distinct()
        .where(
            col(PrinterMaintenanceWindow.printer_id).in_(printer_ids),
            live(PrinterMaintenanceWindow),
            PrinterMaintenanceWindow.starts_at <= now,
            PrinterMaintenanceWindow.ends_at > now,
        )
    )
    return frozenset(session.exec(query))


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


def effective_tools(printer: Printer, rows: Iterable[PrinterTool]) -> list[PrinterTool]:
    """The tools to believe: a current provider report replaces the manual entry."""
    provider_current = (
        printer.provider_material_sync_enabled
        and printer.status not in {PrinterStatus.UNKNOWN, PrinterStatus.OFFLINE}
    )
    known = [
        row
        for row in rows
        if row.source == MaterialSource.MANUAL
        or (provider_current and row.observed_at is not None)
    ]
    provider_keys = {
        row.tool_key for row in known if row.source != MaterialSource.MANUAL
    }
    return [
        row
        for row in known
        if row.source != MaterialSource.MANUAL or row.tool_key not in provider_keys
    ]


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
        nozzles = [
            row.nozzle_diameter_mm
            for row in effective_tools(printer, tool_rows)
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
    capabilities: CapabilityLookup = capabilities_for_provider,
) -> tuple[Printer | None, str | None]:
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
        if not accepts(printer):
            raise FleetError("artifact_format_not_supported")
        available = ready(printer)
        if available and (reason := feed_reason(printer)):
            return printer, reason
        if (
            check_manual_compatibility
            and compatibility_policy == CompatibilityPolicy.SAFE
            and _compatibility_rank(printer, file_id, snapshot, plate_index) == 2
        ):
            return printer, materials.CONFIRMATION_REQUIRED
        if available:
            return printer, None
        return printer, (
            start_schedule.BED_NOT_RELEASED
            if _waits_only_for_its_bed(printer, snapshot)
            else "printer_unavailable"
        )
    if strategy == RoutingStrategy.DEFAULT:
        printer = next((row for row in printers if row.is_default), None)
        if printer is None:
            return None, "default_printer_missing"
        if not accepts(printer):
            return None, "no_format_compatible_printer"
        if (
            _compatibility_rank(printer, file_id, snapshot, plate_index) == 2
            and compatibility_policy == CompatibilityPolicy.SAFE
        ):
            return None, "no_material_compatible_printer"
        if ready(printer):
            return printer, feed_reason(printer)
        return printer, (
            start_schedule.BED_NOT_RELEASED
            if _waits_only_for_its_bed(printer, snapshot)
            else "default_printer_unavailable"
        )

    eligible = [row for row in printers if ready(row)]
    if not eligible:
        return None, (
            start_schedule.BED_NOT_RELEASED
            if any(
                accepts(row) and _waits_only_for_its_bed(row, snapshot)
                for row in printers
                if support[row.provider] is not None
            )
            else "no_eligible_printer"
        )
    eligible = [row for row in eligible if accepts(row)]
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


def _plate_to_queue(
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


def _start_target(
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
    plate_index = _plate_to_queue(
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
    start = start_schedule.plan(
        session,
        payload.start,
        _start_target(payload, plate_index),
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
    plate_index = _plate_to_queue(
        session, current_user, artifact, payload, stock or plate
    )
    start = start_schedule.plan(
        session,
        payload.start,
        _start_target(payload, plate_index),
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
    start_schedule.apply(job, None)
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
            .order_by(
                col(PrinterMaintenanceWindow.starts_at),
                col(PrinterMaintenanceWindow.id),
            )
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
            .order_by(
                col(PrinterMaintenanceLog.performed_at).desc(),
                col(PrinterMaintenanceLog.id).desc(),
            )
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
