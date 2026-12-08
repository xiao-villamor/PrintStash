"""Import completed print history from a printer's own record (Moonraker).

Kept separate from ``print_results`` (which owns post-completion side effects
for jobs already tracked in the vault) — this module owns turning a printer's
history feed into new ``PrintJob`` rows.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, List

from sqlmodel import Session, col, select

from app.core.time import ensure_utc
from app.db.models import (
    File,
    FileType,
    Metadata,
    Printer,
    PrintJob,
    PrintJobState,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.administration.audit import insert_audited_rows
from app.modules.administration.runtime_config import auto_mark_known_good_enabled
from app.modules.printing import filament as filament_svc
from app.modules.printing import print_results
from app.modules.printing.costing import cost_profiles
from app.modules.printing.moonraker import MoonrakerClient, MoonrakerError
from app.schemas.models import ImportedPrintJobRead

_STATE_MAP = {
    "completed": PrintJobState.COMPLETED,
    "cancelled": PrintJobState.CANCELLED,
    "error": PrintJobState.FAILED,
    "klippy_shutdown": PrintJobState.FAILED,
    "klippy_disconnect": PrintJobState.FAILED,
    "interrupted": PrintJobState.FAILED,
}


def _ts(t: float | None) -> datetime | None:
    return (
        datetime.fromtimestamp(t, tz=timezone.utc).replace(tzinfo=None)
        if t is not None
        else None
    )


async def import_print_jobs_from_printer(
    *,
    model_id: int,
    printer_id: int,
    moonraker_url: str,
    moonraker_api_key: str | None,
) -> List[ImportedPrintJobRead]:
    """Fetch a printer's print history and import entries matching this model's G-code files.

    Moonraker identifies runs separately from files. The reported start
    time distinguishes runs if a reset reuses a job ID.
    """
    client = MoonrakerClient(moonraker_url, moonraker_api_key)
    try:
        history = await client.get_print_history(limit=100)
    except MoonrakerError as exc:
        raise MoonrakerError(str(exc)) from exc

    return await asyncio.to_thread(
        _import_history,
        history,
        model_id=model_id,
        printer_id=printer_id,
    )


def _import_history(
    history: list[dict[str, Any]], *, model_id: int, printer_id: int
) -> List[ImportedPrintJobRead]:
    """Persist fetched history in a worker-owned synchronous session."""
    with get_session_factory().scoped_session() as session:
        return _import_history_with_session(
            session, history, model_id=model_id, printer_id=printer_id
        )


def _import_history_with_session(
    session: Session,
    history: list[dict[str, Any]],
    *,
    model_id: int,
    printer_id: int,
) -> List[ImportedPrintJobRead]:
    # Serialize concurrent imports for this printer before reading the
    # already imported attempts (row lock on PostgreSQL, writer on SQLite).
    begin_write(session, immediate=True)
    printer = session.exec(
        select(col(Printer.id))
        .where(Printer.id == printer_id, live(Printer))
        .with_for_update()
    ).one_or_none()
    if printer is None:
        return []
    gcode_files = session.exec(
        select(col(File.id), col(File.original_filename))
        .where(File.model_id == model_id)
        .where(live(File))
        .where(File.file_type == FileType.GCODE)
        .order_by(File.version.asc())  # type: ignore[attr-defined]
    ).all()
    filenames = {name.lower(): file_id for file_id, name in gcode_files}

    existing_runs: set[tuple[str, datetime | None]] = set()
    existing_starts: set[tuple[str, datetime]] = set()
    legacy_starts: set[tuple[str, datetime]] = set()
    existing_names: set[str] = set()
    for filename, remote_id, started_at in session.exec(
        select(PrintJob.remote_filename, PrintJob.provider_job_id, PrintJob.started_at)
        .where(PrintJob.printer_id == printer_id)
        .where(PrintJob.model_id == model_id)
        .where(live(PrintJob))
    ):
        name = filename.lower()
        existing_names.add(name)
        if started_at is not None:
            started_at = ensure_utc(started_at).replace(tzinfo=None)
            existing_starts.add((name, started_at))
        if remote_id is not None:
            existing_runs.add((remote_id, started_at))
        elif started_at is not None:
            legacy_starts.add((name, started_at))

    results: List[ImportedPrintJobRead] = []
    newly_completed_file_ids: set[int] = set()
    new_jobs = []
    profiles = None
    requested = {entry.get("filename", "").lower() for entry in history}
    matched_ids = {filenames[name] for name in requested if name in filenames}
    metadata = (
        {
            row.file_id: row
            for row in session.exec(
                select(Metadata).where(col(Metadata.file_id).in_(matched_ids))
            )
        }
        if matched_ids
        else {}
    )
    for entry in history:
        raw_status = entry.get("status", "")
        state = _STATE_MAP.get(raw_status)
        if state is None:
            continue
        fname = entry.get("filename", "")
        name = fname.lower()
        file_id = filenames.get(name)
        start_ts = entry.get("start_time")
        started_at = _ts(start_ts)
        remote_id = entry.get("job_id")
        remote_id = remote_id if isinstance(remote_id, str) and remote_id else None
        if remote_id is not None:
            already_imported = (remote_id, started_at) in existing_runs or (
                started_at is not None and (name, started_at) in legacy_starts
            )
        elif started_at is not None:
            already_imported = (name, started_at) in existing_starts
        else:
            already_imported = name in existing_names

        if file_id is not None and not already_imported:
            end_ts = entry.get("end_time")
            duration = entry.get("print_duration")
            used_mm = entry.get("filament_used")
            md = metadata.get(file_id)
            material = md.material_type if md else None
            job = PrintJob(
                printer_id=printer_id,
                file_id=file_id,
                model_id=model_id,
                remote_filename=fname,
                provider_job_id=remote_id,
                state=state,
                source="printer_history",
                started_at=started_at,
                finished_at=_ts(end_ts),
                actual_duration_s=int(duration) if duration else None,
                filament_used_mm=float(used_mm) if used_mm else None,
                filament_used_g=filament_svc.mm_to_grams(used_mm, material)
                if used_mm
                else None,
            )
            if state == PrintJobState.COMPLETED:
                if profiles is None:
                    profiles = cost_profiles(session)
                job.filament_g_effective, job.cost = print_results.completion_cost(
                    job, md, profiles
                )
                newly_completed_file_ids.add(file_id)

            new_jobs.append(job)
            existing_names.add(name)
            if started_at is not None:
                existing_starts.add((name, started_at))
            if remote_id is not None:
                existing_runs.add((remote_id, started_at))
            elif started_at is not None:
                legacy_starts.add((name, started_at))

            results.append(
                ImportedPrintJobRead(
                    filename=fname,
                    status=raw_status,
                    print_duration=entry.get("print_duration"),
                    start_time=start_ts,
                    end_time=end_ts,
                    matched_file_id=file_id,
                    imported=True,
                )
            )
        elif file_id is not None and already_imported:
            results.append(
                ImportedPrintJobRead(
                    filename=fname,
                    status=entry.get("status", ""),
                    matched_file_id=file_id,
                    imported=False,
                )
            )

    insert_audited_rows(
        session,
        new_jobs,
        PrintJob.remote_filename,
        PrintJob.provider_job_id,
        PrintJob.started_at,
    )
    session.commit()

    if newly_completed_file_ids and auto_mark_known_good_enabled(session):
        begin_write(session, immediate=True)
        files = session.exec(
            select(File)
            .where(col(File.id).in_(newly_completed_file_ids))
            .with_for_update()
        ).all()
        for file in files:
            print_results.promote_if_eligible(file)
        session.commit()

    return results
