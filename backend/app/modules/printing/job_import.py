"""Import finished print runs from a printer's own record (Moonraker).

Kept separate from ``print_results`` (which owns post-completion side effects
for jobs already tracked in the vault). This module owns turning a printer's
history feed into one ``PrintJob`` per run: a new row, or an existing
unattributed live capture of that run attached to the matched revision.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, List

from sqlalchemy import or_
from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import (
    SENTINEL_MODEL_HASH,
    File,
    FileType,
    Metadata,
    Model,
    Printer,
    PrintJob,
    PrintJobState,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.administration import runtime_config
from app.modules.administration.audit import insert_audited_rows
from app.modules.administration.runtime_config import auto_mark_known_good_enabled
from app.modules.printing import filament as filament_svc
from app.modules.printing import print_results, print_spools
from app.modules.printing.costing import cost_profiles
from app.modules.printing.moonraker import MoonrakerClient, MoonrakerError
from app.modules.printing.print_spools import ReportedSpool, SpoolSnapshot
from app.modules.printing.spoolman import SpoolmanClient, SpoolmanError
from app.schemas.models import ImportedPrintJobRead

logger = get_logger(__name__)

# Moonraker's terminal history statuses. ``in_progress`` is not an outcome
# yet: the run is imported once a later report carries its result.
_STATE_MAP = {
    "completed": PrintJobState.COMPLETED,
    "cancelled": PrintJobState.CANCELLED,
    "error": PrintJobState.FAILED,
    "klippy_shutdown": PrintJobState.FAILED,
    "klippy_disconnect": PrintJobState.FAILED,
    "server_exit": PrintJobState.FAILED,
    "interrupted": PrintJobState.FAILED,
}
_TERMINAL_STATES = frozenset(
    {PrintJobState.COMPLETED, PrintJobState.CANCELLED, PrintJobState.FAILED}
)

# A printer runs one job at a time. A run PrintStash measured live (dispatch
# or live tracking, on its own clock) is the recorded attempt whose time span
# contains the run's midpoint. The tolerance absorbs printer/server clock
# skew and observation delay; it stays well below a print's length so a
# reprint started right after a run is not taken for it.
CLOCK_TOLERANCE = timedelta(seconds=15)
# An earlier import stored the printer's own start time, so it must match.
_SAME_INSTANT = timedelta(seconds=1)


# Moonraker's history auxiliary field for the spools a run used. Its
# ``spoolman`` component registers it; any provider may report the same field.
_SPOOL_IDS_FIELD = "spool_ids"
_SPOOLMAN_PROVIDER = "spoolman"
_MAX_PROVIDER_LENGTH = 64


def reported_spool_ids(entry: dict[str, Any]) -> dict[str, tuple[int, ...]]:
    """The spool IDs each provider tracked during one Moonraker history run.

    Moonraker stores them as ``auxiliary_data`` entries named ``spool_ids``,
    with a flat list of IDs in the order the active spool changed and no
    tool. The entry is untrusted printer data and only enriches history, so a
    malformed field is skipped rather than failing the run's import: only
    positive integers are kept, once each, in their reported order, up to
    the plan bound.
    """
    auxiliary = entry.get("auxiliary_data")
    if not isinstance(auxiliary, list):
        return {}
    reports: dict[str, list[int]] = {}
    for field in auxiliary:
        if not isinstance(field, dict) or field.get("name") != _SPOOL_IDS_FIELD:
            continue
        provider, value = field.get("provider"), field.get("value")
        if not isinstance(provider, str) or not isinstance(value, list):
            continue
        provider = provider.strip()
        if not provider or len(provider) > _MAX_PROVIDER_LENGTH:
            continue
        ids = reports.setdefault(provider, [])
        for item in value:
            # ``bool`` is an ``int`` subclass and never a spool ID.
            if type(item) is int and item > 0 and item not in ids:
                ids.append(item)
        del ids[print_spools.MAX_SPOOLS :]
    return {provider: tuple(ids) for provider, ids in reports.items() if ids}


def _spoolman_connection() -> tuple[str, str | None] | None:
    with get_session_factory().session() as session:
        if not runtime_config.spoolman_enabled(session):
            return None
        config = runtime_config.spoolman_config(session)
    base_url = config.get("base_url")
    return (str(base_url), config.get("api_key")) if base_url else None


async def _spoolman_snapshots(spool_ids: set[int]) -> dict[int, SpoolSnapshot]:
    """Inventory labels for reported Spoolman IDs, when Spoolman can say.

    Labels only make history readable. Spoolman being off or unreachable
    leaves the IDs unlabelled; it never blocks the import.
    """
    if not spool_ids:
        return {}
    connection = await asyncio.to_thread(_spoolman_connection)
    if connection is None:
        return {}
    try:
        inventory = await SpoolmanClient(*connection).list_spools(
            include_archived=True
        )
    except SpoolmanError as exc:
        logger.warning("Spoolman labels unavailable for imported runs: %s", exc)
        return {}
    snapshots: dict[int, SpoolSnapshot] = {}
    for raw in inventory:
        spool_id = raw.get("id")
        if type(spool_id) is not int or spool_id not in spool_ids:
            continue
        filament = raw.get("filament")
        filament = filament if isinstance(filament, dict) else {}
        name = filament.get("name") or raw.get("name")
        filament_id = filament.get("id")
        snapshots[spool_id] = SpoolSnapshot(
            spool_id,
            name if isinstance(name, str) else None,
            filament_id if type(filament_id) is int and filament_id > 0 else None,
        )
    return snapshots


def _reported_spools(
    entry: dict[str, Any], spoolman: dict[int, SpoolSnapshot]
) -> tuple[ReportedSpool, ...]:
    """A run's report, labelled from Spoolman for Spoolman's own IDs only.

    Another provider's IDs live in its own inventory; matching them against
    Spoolman's would name an unrelated spool.
    """
    return tuple(
        ReportedSpool(
            provider,
            spoolman.get(spool_id, SpoolSnapshot(spool_id, None, None))
            if provider == _SPOOLMAN_PROVIDER
            else SpoolSnapshot(spool_id, None, None),
        )
        for provider, ids in reported_spool_ids(entry).items()
        for spool_id in ids
    )


def _ts(t: float | None) -> datetime | None:
    if t is None:
        return None
    return datetime.fromtimestamp(t, tz=timezone.utc).replace(tzinfo=None)


@dataclass(frozen=True)
class _Run:
    """One terminal run from the printer's history that matches a revision."""

    index: int
    entry: dict[str, Any]
    name: str
    file_id: int
    state: PrintJobState
    started_at: datetime
    finished_at: datetime | None

    @property
    def midpoint(self) -> datetime:
        end = self.finished_at or self.started_at
        return self.started_at + (end - self.started_at) / 2


def _measured_match(run: _Run, job: PrintJob) -> float | None:
    """Distance between a run and an attempt PrintStash timed, if they match."""
    if job.source == "printer_history":
        if job.started_at is None:
            return None
        distance = abs(job.started_at - run.started_at)
        return distance.total_seconds() if distance <= _SAME_INSTANT else None
    start = job.started_at or job.finished_at
    if start is None:
        return None
    end = job.finished_at
    if end is None and job.state in _TERMINAL_STATES:
        end = start
    # An attempt still open has no end yet: the printer finished it unseen.
    if start - CLOCK_TOLERANCE <= run.midpoint and (
        end is None or run.midpoint <= end + CLOCK_TOLERANCE
    ):
        return abs((start - run.started_at).total_seconds())
    return None


def _pair_recorded_attempts(
    runs: list[_Run], recorded: list[PrintJob], model_id: int
) -> dict[int, PrintJob]:
    """Pair each run with at most one recorded attempt of the same file.

    Pairing is one-to-one so a single attempt never stands for several runs.
    Measured attempts on any Model pair by time, nearest start first. A
    manual log on this Model carries a user's account rather than a
    measurement: it stands for one remaining run, the one nearest its time,
    or the oldest when it has none.
    """
    by_name: dict[str, list[PrintJob]] = {}
    for job in recorded:
        by_name.setdefault(job.remote_filename.lower(), []).append(job)

    candidates = [
        (distance, run.index, job)
        for run in runs
        for job in by_name.get(run.name, ())
        if job.source != "manual"
        and (distance := _measured_match(run, job)) is not None
    ]
    pairs: dict[int, PrintJob] = {}
    claimed: set[int | None] = set()
    for _distance, index, job in sorted(candidates, key=lambda c: c[:2]):
        if index not in pairs and job.id not in claimed:
            pairs[index] = job
            claimed.add(job.id)

    accounts = sorted(
        (
            job
            for job in recorded
            if job.model_id == model_id
            and job.id not in claimed
            and (job.source == "manual" or not (job.started_at or job.finished_at))
        ),
        key=lambda job: job.id or 0,
    )
    for job in accounts:
        when = job.started_at or job.finished_at
        remaining = [
            run
            for run in runs
            if run.index not in pairs and run.name == job.remote_filename.lower()
        ]
        if not remaining:
            continue
        run = min(
            remaining,
            key=lambda run: (
                abs(run.started_at - when)
                if when is not None
                else run.started_at - datetime.min
            ),
        )
        pairs[run.index] = job
    return pairs


async def import_print_jobs_from_printer(
    *,
    model_id: int,
    printer_id: int,
    moonraker_url: str,
    moonraker_api_key: str | None,
) -> List[ImportedPrintJobRead]:
    """Fetch a printer's print history and import entries matching this model's G-code files.

    Each reported run becomes one attempt, so reprints of one file are kept
    apart. Filenames compare case-insensitively because Moonraker can report
    different casing than was uploaded. A run is identified by its time on
    the printer, not by Moonraker's job ID, which restarts after a history
    reset.
    """
    client = MoonrakerClient(moonraker_url, moonraker_api_key)
    try:
        history = await client.get_print_history(limit=100)
    except MoonrakerError as exc:
        raise MoonrakerError(str(exc)) from exc
    spoolman = await _spoolman_snapshots(
        {
            spool_id
            for entry in history
            for spool_id in reported_spool_ids(entry).get(_SPOOLMAN_PROVIDER, ())
        }
    )

    return await asyncio.to_thread(
        _import_history,
        history,
        model_id=model_id,
        printer_id=printer_id,
        spoolman=spoolman,
    )


def _import_history(
    history: list[dict[str, Any]],
    *,
    model_id: int,
    printer_id: int,
    spoolman: dict[int, SpoolSnapshot],
) -> List[ImportedPrintJobRead]:
    """Persist fetched history in a worker-owned synchronous session."""
    with get_session_factory().scoped_session() as session:
        return _import_history_with_session(
            session,
            history,
            model_id=model_id,
            printer_id=printer_id,
            spoolman=spoolman,
        )


def _import_history_with_session(
    session: Session,
    history: list[dict[str, Any]],
    *,
    model_id: int,
    printer_id: int,
    spoolman: dict[int, SpoolSnapshot],
) -> List[ImportedPrintJobRead]:
    # Serialize imports for this printer before reading its recorded
    # attempts: the writer lock on SQLite, the printer row on PostgreSQL.
    begin_write(session, immediate=True)
    session.exec(
        select(col(Printer.id)).where(Printer.id == printer_id).with_for_update()
    ).one()
    gcode_files = session.exec(
        select(col(File.id), col(File.original_filename))
        .where(File.model_id == model_id)
        .where(live(File))
        .where(File.file_type == FileType.GCODE)
        .order_by(File.version.asc())  # type: ignore[attr-defined]
    ).all()
    filenames = {name.lower(): file_id for file_id, name in gcode_files}

    runs: list[_Run] = []
    seen_starts: set[datetime] = set()
    repeated: list[int] = []
    for index, entry in enumerate(history):
        name = entry.get("filename", "").lower()
        file_id = filenames.get(name)
        state = _STATE_MAP.get(entry.get("status", ""))
        if file_id is None or state is None:
            continue
        start_ts = entry.get("start_time")
        if not isinstance(start_ts, (int, float)):
            raise MoonrakerError(
                f"Moonraker history entry for {entry.get('filename')!r} has no start_time"
            )
        started_at = _ts(start_ts)
        assert started_at is not None
        # One printer cannot start two runs at once: a second entry with the
        # same start repeats a run already in this report.
        if started_at in seen_starts:
            repeated.append(index)
            continue
        seen_starts.add(started_at)
        runs.append(
            _Run(
                index=index,
                entry=entry,
                name=name,
                file_id=file_id,
                state=state,
                started_at=started_at,
                finished_at=_ts(entry.get("end_time")),
            )
        )

    sentinel_model_id = session.exec(
        select(col(Model.id)).where(Model.hash == SENTINEL_MODEL_HASH)
    ).one_or_none()
    # Filenames compare in Python: SQLite's lower() folds ASCII only. An
    # attempt that finished before the oldest reported run cannot be one.
    oldest = min((run.started_at for run in runs), default=None)
    recorded = (
        [
            job
            for job in session.exec(
                select(PrintJob)
                .where(PrintJob.printer_id == printer_id)
                .where(
                    or_(
                        col(PrintJob.finished_at).is_(None),
                        col(PrintJob.finished_at) >= oldest - CLOCK_TOLERANCE,
                    )
                )
                .where(live(PrintJob))
            )
            if job.remote_filename.lower() in filenames
        ]
        if oldest is not None
        else []
    )
    pairs = _pair_recorded_attempts(runs, recorded, model_id)

    matched_ids = {run.file_id for run in runs}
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

    results: dict[int, ImportedPrintJobRead] = {}
    newly_completed_file_ids: set[int] = set()
    new_jobs = []
    # Printer reports for attempts that already exist, and for new attempts
    # by their start (their IDs are known once inserted).
    recorded_reports: dict[int, tuple[ReportedSpool, ...]] = {}
    new_reports: dict[datetime, tuple[ReportedSpool, ...]] = {}
    profiles = None
    for run in runs:
        entry = run.entry
        md = metadata.get(run.file_id)
        recorded_job = pairs.get(run.index)
        report = _reported_spools(entry, spoolman)
        if recorded_job is not None and report:
            # The same physical run: its report belongs to the attempt that
            # recorded it, whichever Model that attempt is on.
            assert recorded_job.id is not None
            recorded_reports[recorded_job.id] = report
        elif report:
            new_reports[run.started_at] = report
        if recorded_job is not None and recorded_job.model_id != sentinel_model_id:
            results[run.index] = ImportedPrintJobRead(
                filename=entry.get("filename", ""),
                status=entry.get("status", ""),
                start_time=entry.get("start_time"),
                matched_file_id=run.file_id,
                imported=False,
            )
            continue

        if recorded_job is not None:
            # Live tracking already recorded this run without knowing its
            # revision. Attach that attempt instead of counting the run twice.
            job = recorded_job
            job.file_id = run.file_id
            job.model_id = model_id
            job.updated_at = utcnow()
            session.add(job)
        else:
            used_mm = entry.get("filament_used")
            duration = entry.get("print_duration")
            job = PrintJob(
                printer_id=printer_id,
                file_id=run.file_id,
                model_id=model_id,
                remote_filename=entry.get("filename", ""),
                state=run.state,
                source="printer_history",
                started_at=run.started_at,
                finished_at=run.finished_at,
                actual_duration_s=int(duration) if duration else None,
                filament_used_mm=float(used_mm) if used_mm else None,
                filament_used_g=filament_svc.mm_to_grams(
                    used_mm, md.material_type if md else None
                )
                if used_mm
                else None,
            )
            new_jobs.append(job)
        if job.state == PrintJobState.COMPLETED:
            if profiles is None:
                profiles = cost_profiles(session)
            job.filament_g_effective, job.cost = print_results.completion_cost(
                job, md, profiles
            )
            newly_completed_file_ids.add(run.file_id)

        results[run.index] = ImportedPrintJobRead(
            filename=entry.get("filename", ""),
            status=entry.get("status", ""),
            print_duration=entry.get("print_duration"),
            start_time=entry.get("start_time"),
            end_time=entry.get("end_time"),
            matched_file_id=run.file_id,
            imported=True,
        )
    for index in repeated:
        entry = history[index]
        results[index] = ImportedPrintJobRead(
            filename=entry.get("filename", ""),
            status=entry.get("status", ""),
            start_time=entry.get("start_time"),
            matched_file_id=filenames[entry.get("filename", "").lower()],
            imported=False,
        )

    # Runs in one report have distinct starts (repeats are dropped above).
    inserted = insert_audited_rows(session, new_jobs, PrintJob.started_at)
    print_spools.stage_reports(
        session,
        {
            **recorded_reports,
            **{inserted[start]: report for start, report in new_reports.items()},
        },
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

    return [results[index] for index in sorted(results)]
