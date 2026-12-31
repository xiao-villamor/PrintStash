"""The Printers page summary: one card per printer and the fleet totals."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import datetime
from math import isfinite

from sqlalchemy import func, or_, text, true
from sqlalchemy.orm import aliased, class_mapper
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    JobPriority,
    MaterialSlotState,
    OperatorGateState,
    Printer,
    PrinterMaterialSlot,
    PrinterStatus,
    PrinterTool,
    PrintJob,
    PrintJobState,
    User,
)
from app.db.models.printing import (
    ACTIVE_PRINT_STATE_PREDICATE,
    FAILED_PRINT_STATE_PREDICATE,
    PENDING_RELEASE_PREDICATE,
)
from app.db.scopes import live
from app.modules.printing import job_names, start_schedule
from app.modules.printing.energy import bindings as energy_bindings
from app.modules.printing.failure_alerts.alerts import printers_with_alerts
from app.modules.printing.maintenance_windows import active_maintenance_ids
from app.modules.printing.materials import STATION_SOURCES
from app.modules.printing.printer_fit import (
    effective_physical_slots,
    effective_tools,
    reported_station_slots,
)
from app.modules.printing.printer_reports import bambu_identity
from app.modules.printing.queue_page import visible_jobs
from app.schemas.fleet import FleetPrinterTelemetry

type Snapshot = Mapping[str, Mapping[str, object]]

_RUNNING_STATES = frozenset(
    {
        PrintJobState.UPLOADING,
        PrintJobState.STARTED,
        PrintJobState.PRINTING,
        PrintJobState.PAUSED,
    }
)
_PRIORITY_RANK = {JobPriority.RUSH: 0, JobPriority.NORMAL: 1, JobPriority.LOW: 2}


def fleet_summary(
    session: Session,
    printer_ids: set[int] | None = None,
    *,
    snapshots: Mapping[int, Snapshot] | None = None,
    include_unassigned_queue: bool = False,
    reader: User | None = None,
) -> dict[str, object]:
    """Summarize the printers in *printer_ids*, or the whole fleet when None.

    Jobs are named as *reader* may see their files, or in full without one.
    """
    cached_snapshots = snapshots if snapshots is not None else {}
    reads_jobs = printer_ids != set() or include_unassigned_queue
    printers = _live_printers(session, printer_ids)
    jobs = (
        _live_work(session, printer_ids, include_unassigned_queue) if reads_jobs else []
    )
    failed_jobs = _failed_print_count(session, printer_ids) if reads_jobs else 0
    ids = {int(row.id) for row in printers if row.id is not None}
    now = utcnow()
    maintained = active_maintenance_ids(session, ids, now)
    slots = _material_slots(session, ids)
    tools = _tools(session, ids)
    power = energy_bindings.power_snapshots(session, ids)
    failing = printers_with_alerts(session, ids)
    jobs_by_printer: defaultdict[int | None, list[PrintJob]] = defaultdict(list)
    for job in jobs:
        jobs_by_printer[job.printer_id].append(job)

    current_jobs = {
        int(printer.id or 0): _running_job(
            _reported_filename(printer.status, cached_snapshots.get(printer.id or 0)),
            cached_snapshots.get(printer.id or 0),
            jobs_by_printer[printer.id],
        )
        for printer in printers
    }
    next_jobs = {
        printer_id: _next_job(jobs_by_printer[printer_id], now)
        for printer_id in current_jobs
    }
    shown = [job for job in (*current_jobs.values(), *next_jobs.values()) if job]
    files = job_names.job_files(session, reader, shown)

    board: list[dict[str, object]] = []
    for printer in printers:
        printer_id = int(printer.id or 0)
        snapshot = cached_snapshots.get(printer_id)
        printer_jobs = jobs_by_printer[printer_id]
        board.append(
            {
                "printer_id": printer_id,
                "name": printer.name,
                "status": printer.status.value,
                "group": printer.group,
                "drain_mode": printer.drain_mode,
                "maintenance": printer_id in maintained,
                "failure_suspected": printer_id in failing,
                "telemetry": _fleet_telemetry(printer.status, snapshot),
                "power": _fleet_power(power.get(printer_id)),
                "nozzle_diameter_mm": _known_nozzle(printer, tools[printer_id]),
                "pending_operator_release": any(
                    job.operator_gate_state == OperatorGateState.PENDING
                    for job in printer_jobs
                ),
                **_current_print(
                    printer.status, snapshot, current_jobs[printer_id], files
                ),
                **_next_print(next_jobs[printer_id], files, now),
                **_loaded_material(printer, slots[printer_id]),
            }
        )
    return {
        "total_printers": len(printers),
        "queued_jobs": sum(job.state == PrintJobState.QUEUED for job in jobs),
        "active_jobs": sum(job.state in _RUNNING_STATES for job in jobs),
        "draining_printers": sum(printer.drain_mode for printer in printers),
        "maintenance_printers": len(maintained),
        "attention_jobs": failed_jobs
        + sum(
            job.state == PrintJobState.QUEUED and job.blocked_reason is not None
            for job in jobs
        ),
        "printers": board,
    }


def _live_printers(session: Session, printer_ids: set[int] | None) -> list[Printer]:
    if printer_ids == set():
        return []
    query = select(Printer).where(live(Printer))
    if printer_ids is not None:
        query = query.where(col(Printer.id).in_(printer_ids))
    return list(session.exec(query).all())


def _live_work(
    session: Session, printer_ids: set[int] | None, include_unassigned_queue: bool
) -> list[PrintJob]:
    """Queued and running jobs, and those awaiting an operator's release.

    Terminal history is nearly all of ``print_jobs``, and of it the summary only
    counts failures. Pin each SQLite branch to its partial index because old
    estimates for an empty queue can turn the disjunction into a full scan.
    """
    if session.get_bind().dialect.name == "sqlite":
        active = ACTIVE_PRINT_STATE_PREDICATE.text
        pending = PENDING_RELEASE_PREDICATE.text
        working = text(
            f"SELECT * FROM print_jobs INDEXED BY ix_print_jobs_active_queue WHERE {active} "
            "UNION ALL "
            f"SELECT * FROM print_jobs INDEXED BY ix_print_jobs_pending_release "
            f"WHERE {pending} AND NOT ({active})"
        ).columns(*class_mapper(PrintJob).local_table.c)
        job = aliased(PrintJob, working.subquery())
        query = select(job).where(live(job))
    else:
        job = PrintJob
        query = select(job).where(
            live(job), or_(ACTIVE_PRINT_STATE_PREDICATE, PENDING_RELEASE_PREDICATE)
        )
    if printer_ids is not None:
        query = query.where(
            visible_jobs(printer_ids, include_unassigned_queue, job=job)
        )
    return list(session.exec(query).all())


def _failed_print_count(session: Session, printer_ids: set[int] | None) -> int:
    """Failed prints on the visible printers, from the live-failures index alone.

    An unassigned job is visible only while queued, so a failure is visible
    exactly when its printer is.
    """
    return session.exec(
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


def _material_slots(
    session: Session, ids: set[int]
) -> Mapping[int, list[PrinterMaterialSlot]]:
    slots: defaultdict[int, list[PrinterMaterialSlot]] = defaultdict(list)
    if ids:
        query = select(PrinterMaterialSlot).where(
            col(PrinterMaterialSlot.printer_id).in_(ids)
        )
        for row in session.exec(query).all():
            slots[row.printer_id].append(row)
    return slots


def _tools(session: Session, ids: set[int]) -> Mapping[int, list[PrinterTool]]:
    tools: defaultdict[int, list[PrinterTool]] = defaultdict(list)
    if ids:
        query = select(PrinterTool).where(col(PrinterTool.printer_id).in_(ids))
        for row in session.exec(query).all():
            tools[row.printer_id].append(row)
    return tools


def _reported_filename(status: PrinterStatus, snapshot: Snapshot | None) -> str | None:
    """The file a busy printer says it is printing."""
    if snapshot is None or status not in {PrinterStatus.PRINTING, PrinterStatus.PAUSED}:
        return None
    stats = snapshot.get("print_stats", {})
    filename = stats.get("filename")
    if (
        stats.get("state") in ("printing", "paused", "running")
        and isinstance(filename, str)
        and filename.strip()
    ):
        return filename
    return None


def _live_progress(snapshot: Snapshot) -> float | None:
    progress = _observed_number(snapshot.get("virtual_sdcard", {}).get("progress"))
    return progress if progress is not None and 0 <= progress <= 1 else None


def _remaining_minutes(snapshot: Snapshot) -> int | None:
    minutes = _observed_number(snapshot.get("print_stats", {}).get("remaining_minutes"))
    if minutes is None or minutes < 0 or not minutes.is_integer():
        return None
    return int(minutes)


def _is_reported(
    job: PrintJob, filename: str | None, snapshot: Snapshot | None
) -> bool:
    """Whether *job* is the print on show, by its file or by the IDs of its run."""
    if filename is None or snapshot is None:
        return False
    if job_names.delivers(job, filename):
        return True
    ours, theirs = bambu_identity(job), bambu_identity(snapshot["print_stats"])
    return any(
        name in ours and ours[name] == theirs.get(name)
        for name in ("external_subtask_id", "external_task_id")
    )


def _running_job(
    filename: str | None, snapshot: Snapshot | None, jobs: Iterable[PrintJob]
) -> PrintJob | None:
    """The job behind what the printer runs, the one it reports before others."""
    return max(
        (job for job in jobs if job.state in _RUNNING_STATES),
        key=lambda job: (
            _is_reported(job, filename, snapshot),
            job.updated_at,
            job.id or 0,
        ),
        default=None,
    )


def _current_print(
    status: PrinterStatus,
    snapshot: Snapshot | None,
    current: PrintJob | None,
    files: Mapping[int, job_names.JobFile],
) -> dict[str, object]:
    """What the printer runs now: its own report first, then the job it was sent."""
    filename = _reported_filename(status, snapshot)
    reporting = snapshot if filename is not None else None
    ours = current is not None and (
        filename is None or _is_reported(current, filename, snapshot)
    )
    progress = _live_progress(reporting) if reporting is not None else None
    if progress is None and current is not None and ours:
        progress = current.progress
    if current is not None and ours:
        name = job_names.display_name(current, files.get(current.file_id))
    elif filename is not None and snapshot is not None:
        name = job_names.running_name(filename, snapshot["print_stats"])
    else:
        name = None
    return {
        "progress": progress,
        "remaining_minutes": _remaining_minutes(reporting)
        if reporting is not None
        else None,
        "current_job_id": current.id if current is not None else None,
        "current_job_name": name,
        "current_priority": current.priority if current is not None else None,
    }


def _next_job(jobs: Iterable[PrintJob], now: datetime) -> PrintJob | None:
    """The queued job the printer takes next: due ones in the queue's own order."""
    return min(
        (job for job in jobs if job.state == PrintJobState.QUEUED),
        key=lambda job: (
            start_schedule.not_due_until(job, now) or datetime.min,
            _PRIORITY_RANK[job.priority],
            job.queue_position,
            job.created_at,
            job.id or 0,
        ),
        default=None,
    )


def _next_print(
    upcoming: PrintJob | None, files: Mapping[int, job_names.JobFile], now: datetime
) -> dict[str, object]:
    return {
        "next_job_id": upcoming.id if upcoming is not None else None,
        "next_job_name": job_names.display_name(upcoming, files.get(upcoming.file_id))
        if upcoming is not None
        else None,
        "next_priority": upcoming.priority if upcoming is not None else None,
        "next_start_at": start_schedule.not_due_until(upcoming, now)
        if upcoming is not None
        else None,
    }


def _loaded_material(
    printer: Printer, rows: Iterable[PrinterMaterialSlot]
) -> dict[str, object]:
    """The filament a person would find in the printer, as text and as fields.

    A station's slots are shown here and never matched, and its spool number
    belongs to an inventory PrintStash cannot identify.
    """
    rows = list(rows)
    loaded = [
        row
        for row in (
            *effective_physical_slots(printer, rows),
            *reported_station_slots(printer, rows),
        )
        if row.state == MaterialSlotState.LOADED
    ]
    return {
        "loaded_slots": [
            " · ".join(
                value
                for value in (row.label, row.material_type, row.color_hex)
                if value
            )
            for row in loaded
        ],
        "loaded_material_slots": [
            {
                "slot_key": row.slot_key,
                "label": row.label,
                "material_type": row.material_type,
                "material_brand": row.material_brand,
                "spool_filament_id": row.spool_filament_id,
                "color_hex": row.color_hex,
                "spool_id": None if row.source in STATION_SOURCES else row.spool_id,
                "spool_name": row.spool_name,
                "remain_percent": _fill_percent(row.remain_percent),
            }
            for row in loaded
        ],
    }


def _known_nozzle(printer: Printer, rows: Iterable[PrinterTool]) -> float | None:
    return next(
        (
            row.nozzle_diameter_mm
            for row in effective_tools(printer, rows)
            if row.nozzle_diameter_mm is not None
        ),
        None,
    )


def _fill_percent(value: float | None) -> float | None:
    """A real percentage, or None. AMS trays report -1 for an unknown fill level."""
    if value is None or not 0 <= value <= 100:
        return None
    return value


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


def _observed_number(value: object) -> float | None:
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and isfinite(value)
    ):
        return float(value)
    return None


def _fleet_telemetry(
    status: PrinterStatus, snapshot: Snapshot | None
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
