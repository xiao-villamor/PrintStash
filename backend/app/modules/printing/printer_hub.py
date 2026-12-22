"""Manage provider connections and reconcile each frame before publication.

A subscription holds a per-printer lease. Provider deltas merge locally for
the lifetime of that connection. HTTP and socket replays read committed
observations, independent of which process received the provider frame.
"""

from __future__ import annotations

import asyncio
import math
import tempfile
import threading
import time
from concurrent.futures import Future
from copy import deepcopy
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Callable, Dict
from urllib.parse import unquote, urlparse

from printstash_core.printers import ArtifactCaptureClient
from printstash_core.printers.qidi_box import qidi_box_material_slots
from sqlalchemy import update
from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.logging import get_logger
from app.core.time import ensure_utc, utcnow
from app.core.topology import shared_runtime, try_lease
from app.db.models import (
    DispatchResolution,
    FileType,
    JobKind,
    MaterialSlotState,
    MaterialSource,
    NotificationEventType,
    OperatorGateState,
    Printer,
    PrinterMaterialSlot,
    PrinterProvider,
    PrinterStatus,
    PrinterTool,
    PrintJob,
    PrintJobState,
)
from app.db.scopes import live
from app.db.session import SessionFactory, get_session_factory
from app.db.transactions import begin_write
from app.modules.administration.runtime_config import auto_mark_known_good_enabled
from app.modules.analytics.jobs import nudge_projection
from app.modules.ingestion import ingestion
from app.modules.notifications import notifications
from app.modules.printing import (
    dispatch_leases,
    failure_categories,
    feed_assignments,
    history_sync,
    print_results,
    production_attempts,
    production_costing,
    spool_consumption,
)
from app.modules.printing.energy import idle
from app.modules.printing.energy.attribution import Interval
from app.modules.printing.jobs import wake_dispatch_after_commit
from app.modules.printing.printer_provider import (
    PrinterProviderClient,
    ProviderError,
)
from app.modules.storage.hashing import sha256_file
from app.runtime.maintenance import (
    begin_mutating_operation,
    end_mutating_operation,
)
from app.runtime.realtime import InProcessBus, MessageSink, RealtimeBus

from . import observations
from .observations import LivePrintObservation
from .unattributed import ensure_unattributed_artifact

logger = get_logger(__name__)


_STATE_MAP: Dict[str, PrinterStatus] = {
    "standby": PrinterStatus.READY,
    "ready": PrinterStatus.READY,
    "printing": PrinterStatus.PRINTING,
    "paused": PrinterStatus.PAUSED,
    "complete": PrinterStatus.READY,
    "cancelled": PrinterStatus.READY,
    "error": PrinterStatus.ERROR,
    "shutdown": PrinterStatus.OFFLINE,
    "running": PrinterStatus.PRINTING,
    "idle": PrinterStatus.READY,
    "prepare": PrinterStatus.READY,
    "failed": PrinterStatus.ERROR,
}

_WEBHOOK_STATE_MAP: Dict[str, PrinterStatus] = {
    "ready": PrinterStatus.READY,
    "shutdown": PrinterStatus.OFFLINE,
    "error": PrinterStatus.ERROR,
}

_TERMINAL_EVENT: Dict[PrintJobState, NotificationEventType] = {
    PrintJobState.COMPLETED: NotificationEventType.PRINT_COMPLETED,
    PrintJobState.FAILED: NotificationEventType.PRINT_FAILED,
    PrintJobState.CANCELLED: NotificationEventType.PRINT_CANCELLED,
}

_NO_ACTIVE_JOB_STATES = frozenset({"idle", "ready", "standby"})
_OBSERVED_ACTIVE_JOB_STATES = (PrintJobState.PRINTING, PrintJobState.PAUSED)
_TERMINAL_REPORT_STATES = frozenset({"complete", "cancelled", "error", "failed"})


def _derive_printer_status(snapshot: Dict[str, Any]) -> tuple[str, PrinterStatus]:
    """Derive coarse printer status from snapshot data.

    Prefer `print_stats.state` because it reflects active print lifecycle.
    Fall back to `webhooks.state` for idle/ready/offline/error states when
    Moonraker does not populate print_stats.
    """
    print_state = str(snapshot.get("print_stats", {}).get("state") or "").lower()
    if print_state:
        return print_state, _STATE_MAP.get(print_state, PrinterStatus.UNKNOWN)

    webhook_state = str(snapshot.get("webhooks", {}).get("state") or "").lower()
    if webhook_state:
        return webhook_state, _WEBHOOK_STATE_MAP.get(
            webhook_state, PrinterStatus.UNKNOWN
        )

    return "", PrinterStatus.UNKNOWN


_STATUS_WRITE_INTERVAL_S = 30.0
_JOB_PROGRESS_WRITE_INTERVAL_S = 5.0
_JOB_SYNC_BREAKER_THRESHOLD = 3
_JOB_SYNC_BREAKER_MAX_DELAY_S = 300.0


def _reported_text(value: Any) -> str | None:
    return str(value) if value is not None and value != "" else None


def _reported_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None and value != "" else None
    except TypeError, ValueError:
        return None


def _reported_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None and value != "" else None
    except TypeError, ValueError:
        return None


_RUN_START_TOLERANCE = timedelta(seconds=2)


def _live_number(value: object, maximum: float) -> float | None:
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 <= value <= maximum
    ):
        return float(value)
    return None


@dataclass(frozen=True)
class _ReportedRun:
    """The run identity a provider-neutral report carries, when it has one.

    ``run_id`` is the provider's run ID (a PrusaLink job counter, a Centauri
    TaskId, a Moonraker history job); ``started_at`` is the run's start on
    the printer's clock (Moonraker, Bambu ``gcode_start_time``). Either may
    be missing. Neither is a key on its own: providers reuse or wrap IDs, so
    they only ever rule a candidate *out*.
    """

    run_id: str | None
    started_at: datetime | None

    @classmethod
    def from_print_stats(cls, print_stats: Dict[str, Any]) -> _ReportedRun:
        started = _reported_float(print_stats.get("run_started_at"))
        start_time = None
        if started is not None and math.isfinite(started) and started > 0:
            try:
                start_time = datetime.fromtimestamp(started, tz=UTC).replace(
                    tzinfo=None
                )
            except OverflowError, OSError, ValueError:
                pass
        return cls(
            run_id=_reported_text(print_stats.get("run_id")),
            started_at=start_time,
        )

    def contradicts(self, job: PrintJob) -> bool:
        """Whether ``job`` is provably a different run from this report."""
        if (
            self.run_id is not None
            and job.provider_job_id is not None
            and job.provider_job_id != self.run_id
        ):
            return True
        return (
            self.started_at is not None
            and job.provider_started_at is not None
            and abs(job.provider_started_at - self.started_at) > _RUN_START_TOLERANCE
        )

    def names(self, job: PrintJob) -> bool:
        """Whether ``job`` already carries this report's run ID."""
        return self.run_id is not None and job.provider_job_id == self.run_id


def _capture_job_measurements(
    session: Session,
    job: PrintJob,
    print_stats: Dict[str, Any],
    *,
    preserve_started_measurements: bool,
) -> bool:
    duration = _reported_float(print_stats.get("total_duration"))
    if duration is None:
        duration = _reported_float(print_stats.get("print_duration"))
    sample = print_stats.get("filament_used")
    used_mm = _reported_float(sample) if not isinstance(sample, bool) else None
    changed = False
    if duration is not None and math.isfinite(duration) and duration >= 0:
        seconds = int(duration)
        if preserve_started_measurements and job.actual_duration_s is not None:
            seconds = max(seconds, job.actual_duration_s)
        if seconds != job.actual_duration_s:
            job.actual_duration_s = seconds
            changed = True
    if used_mm is not None and math.isfinite(used_mm) and used_mm >= 0:
        if preserve_started_measurements and job.filament_used_mm is not None:
            used_mm = max(used_mm, job.filament_used_mm)
        if used_mm != job.filament_used_mm:
            job.filament_used_mm = used_mm
            basis = (
                print_results.filament_mass_basis(session, job) if used_mm > 0 else None
            )
            job.filament_used_g = (
                0.0
                if used_mm == 0
                else basis.grams(used_mm)
                if basis is not None
                else None
            )
            changed = True
    return changed


_MOONRAKER_MEASUREMENTS = ("filament_used", "total_duration", "print_duration")


def _reset_moonraker_measurements(
    previous: dict[str, Any], incoming: dict[str, Any]
) -> None:
    old_state = previous.get("state")
    new_state = incoming.get("state", old_state)
    started = new_state in ("printing", "paused") and old_state not in (
        "printing",
        "paused",
    )
    different_file = bool(incoming.get("filename")) and previous.get(
        "filename"
    ) not in (None, "", incoming["filename"])
    different_run = any(
        field in incoming
        and previous.get(field) is not None
        and incoming[field] != previous[field]
        for field in ("run_id", "run_started_at")
    )
    reset_elapsed = False
    if new_state in ("printing", "paused"):
        for field in ("total_duration", "print_duration"):
            before = _reported_float(previous.get(field))
            after = _reported_float(incoming.get(field))
            if before is not None and after is not None and 0 <= after < before:
                reset_elapsed = True
                break
    if started or different_file or different_run or reset_elapsed:
        for field in _MOONRAKER_MEASUREMENTS:
            previous.pop(field, None)
    if started or different_file:
        previous.pop("run_id", None)
        previous.pop("run_started_at", None)


def _requires_moonraker_admission(job: PrintJob) -> bool:
    return job.spool_selection_target is not None


def _can_match_moonraker_job(
    session: Session,
    job: PrintJob,
    ms_state: str,
    reported: _ReportedRun,
    now: datetime,
) -> bool:
    if _requires_moonraker_admission(job):
        if job.provider_job_id is not None and job.provider_started_at is not None:
            return reported.started_at in (None, job.provider_started_at)
        if (
            reported.run_id is None
            or reported.started_at is None
            or not dispatch_leases.start_matches_request(
                job, reported.started_at, before=now
            )
        ):
            return False
        if ms_state in _TERMINAL_REPORT_STATES:
            return job.start_confirmed_at is not None
        if ms_state not in (
            "printing",
            "paused",
        ) or not dispatch_leases.fresh_start_request(job, now):
            return False
        if job.state is PrintJobState.STARTED:
            return job.start_confirmed_at is not None
    if job.state is not PrintJobState.UPLOADING:
        return True
    return ms_state in ("printing", "paused") and dispatch_leases.has_start_intent(
        session, job, now
    )


def _awaiting_moonraker_identity(
    session: Session, job: PrintJob, reported: _ReportedRun, now: datetime
) -> bool:
    """Let a split status/history announcement attach before recording an external run."""
    return (
        _requires_moonraker_admission(job)
        and (job.provider_job_id is None or job.provider_started_at is None)
        and (reported.run_id is None or reported.started_at is None)
        and dispatch_leases.fresh_start_request(job, now)
        and (
            reported.started_at is None
            or dispatch_leases.start_matches_request(
                job, reported.started_at, before=now
            )
        )
        and (
            (
                job.state in (PrintJobState.STARTED, *_OBSERVED_ACTIVE_JOB_STATES)
                and job.start_confirmed_at is not None
            )
            or (
                job.state is PrintJobState.UPLOADING
                and dispatch_leases.has_start_intent(session, job, now)
            )
        )
    )


def _can_resume_moonraker_job(
    job: PrintJob, reported: _ReportedRun, now: datetime
) -> bool:
    """Recover previously observed activity without proving a fresh start."""
    requested = job.start_requested_at
    confirmed = job.start_confirmed_at
    return (
        _requires_moonraker_admission(job)
        and job.state in _OBSERVED_ACTIVE_JOB_STATES
        and job.provider_job_id is None
        and job.provider_started_at is None
        and requested is not None
        and confirmed is not None
        and ensure_utc(requested) <= ensure_utc(confirmed) <= ensure_utc(now)
        and (
            reported.started_at is None
            or dispatch_leases.start_matches_request(
                job, reported.started_at, before=now
            )
        )
    )


def _restore_disproved_moonraker_start(
    session: Session, job: PrintJob, requested_at: datetime
) -> bool:
    """Retire provisional progress without touching an exact run or a retry."""
    return (
        session.exec(
            update(PrintJob)
            .where(
                col(PrintJob.id) == job.id,
                col(PrintJob.start_requested_at) == requested_at,
                col(PrintJob.start_confirmed_at).is_not(None),
                col(PrintJob.finished_at).is_(None),
                col(PrintJob.provider_job_id).is_(None),
                col(PrintJob.provider_started_at).is_(None),
                col(PrintJob.state).in_(_OBSERVED_ACTIVE_JOB_STATES),
                live(PrintJob),
            )
            .values(
                state=PrintJobState.STARTED,
                started_at=PrintJob.start_confirmed_at,
                progress=0.0,
                updated_at=utcnow(),
            )
            .returning(col(PrintJob.id))
        ).scalar_one_or_none()
        is not None
    )


def _stage_disappeared_jobs(session: Session, printer_id: int) -> bool:
    interrupted = session.exec(
        select(PrintJob)
        .where(
            PrintJob.printer_id == printer_id,
            col(PrintJob.state).in_(_OBSERVED_ACTIVE_JOB_STATES),
            live(PrintJob),
        )
        .order_by(col(PrintJob.id))
        .with_for_update()
    ).all()
    if not interrupted:
        return False
    dispatch_leases.lock_stock_settlement(session, interrupted)
    now = utcnow()
    for job in interrupted:
        job.state = PrintJobState.FAILED
        job.error = "provider_job_disappeared"
        job.finished_at = now
        job.updated_at = now
        production_costing.finish_job_cost(job)
        production_attempts.record(
            session,
            job,
            observed=True,
            end_observed=False,
            terminal_usage=True,
        )
        session.add(job)
        assert job.id is not None
        dispatch_leases.release(session, job.id)
        notifications.enqueue_for_event(
            session,
            NotificationEventType.PRINT_FAILED,
            printer_id=printer_id,
            job=job,
        )
    return True


def _has_start_in_progress(session: Session, printer_id: int) -> bool:
    """Whether a newer job was handed to the printer but not yet seen running.

    An idle report can precede that job's first progress. A direct send reserves
    nothing after its start is acknowledged, so waking the queue on such a
    report could put a second print on the same printer.
    """
    return (
        session.exec(
            select(PrintJob.id)
            .where(
                PrintJob.printer_id == printer_id,
                col(PrintJob.state).in_(
                    (PrintJobState.UPLOADING, PrintJobState.STARTED)
                ),
                live(PrintJob),
            )
            .limit(1)
        ).first()
        is not None
    )


_BAMBU_ID_FIELDS = (
    "external_task_id",
    "external_subtask_id",
    "external_project_id",
)


_LIVE_RUN_KEYS = ("filename", "run_id", "run_started_at", *_BAMBU_ID_FIELDS)


def _live_run_key(stats: dict[str, Any]) -> tuple[object, ...]:
    return tuple(stats.get(key) for key in _LIVE_RUN_KEYS)


@dataclass
class _LiveRun:
    confirmed_frame: int = 0
    elapsed_seconds: int | float | None = None
    excluded_job_id: int | None = None

    def observe_elapsed(self, value: object, job_id: int | None) -> _LiveRun:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or value < 0
            or (isinstance(value, float) and not math.isfinite(value))
        ):
            return self
        if self.elapsed_seconds is not None and value < self.elapsed_seconds:
            return _LiveRun(
                elapsed_seconds=value,
                excluded_job_id=job_id if job_id is not None else self.excluded_job_id,
            )
        self.elapsed_seconds = value
        return self


@dataclass(frozen=True)
class _ReconciledJob:
    active_job_id: int | None
    capture: tuple[int, str] | None
    consumption: spool_consumption.Completion | None = None
    pending_start: tuple[int, datetime] | None = None


@dataclass
class _SpoolUsageWindow:
    connection: object
    state: str
    filename: str | None = None
    fresh_start: bool = False
    pending_start: tuple[int, datetime] | None = None
    reported_run_id: str | None = None
    reported_started_at: datetime | None = None
    identity: spool_consumption.RunIdentity | None = None
    start: spool_consumption.WatchedStart | None = None
    measured_mm: float | None = None
    duration_samples: dict[str, float] = dataclass_field(default_factory=dict)
    invalidated: bool = False


def _bambu_identity(values: Dict[str, Any] | PrintJob) -> dict[str, str]:
    """Return non-empty Bambu identity fields without erasing their types."""

    identity: dict[str, str] = {}
    for field in _BAMBU_ID_FIELDS:
        value = (
            values.get(field)
            if isinstance(values, dict)
            else getattr(values, field, None)
        )
        text = _reported_text(value)
        if text not in (None, "0"):
            identity[field] = text
    return identity


def _bambu_identity_matches(
    incoming: dict[str, str], candidate: dict[str, str]
) -> bool:
    """Match only same-typed identities and reject conflicting fields."""

    shared_fields = incoming.keys() & candidate.keys()
    return bool(shared_fields) and all(
        incoming[field] == candidate[field] for field in shared_fields
    )


def _identityless_filename_match_allowed(
    bambu_printer: bool, candidate: PrintJob
) -> bool:
    """Allow filename fallback without overriding an external Bambu identity.

    Callers use this only when the incoming report has no usable typed IDs.
    External rows with missing or zero IDs have the same filename-only evidence
    as provider-neutral reports; typed external rows still require identity.
    """
    if not bambu_printer:
        return True
    if candidate.state == PrintJobState.UPLOADING:
        return False
    return candidate.source == "vault" or not _bambu_identity(candidate)


def _bambu_project_task_transition(
    incoming: dict[str, str],
    candidate: PrintJob,
    filename: str,
    ms_state: str,
) -> bool:
    """Allow only an active project-only to task-only filename hand-off."""

    candidate_identity = _bambu_identity(candidate)
    if (
        candidate.source != "external"
        or candidate.remote_filename != filename
        or candidate.finished_at is not None
        or candidate.started_at is None
        or candidate.state not in (PrintJobState.PRINTING, PrintJobState.PAUSED)
        or ms_state not in ("printing", "paused")
        or set(candidate_identity) != {"external_project_id"}
        or set(incoming) != {"external_task_id"}
    ):
        return False
    return candidate_identity["external_project_id"] != incoming["external_task_id"]


class PrinterHub:
    def __init__(
        self,
        bus: RealtimeBus | None = None,
        *,
        session_factory: SessionFactory | None = None,
        provider_builder: Callable[[Printer], PrinterProviderClient] | None = None,
    ) -> None:
        self.snapshots: Dict[int, Dict[str, Any]] = {}
        self.live_print_observations: dict[int, LivePrintObservation] = {}
        self._live_runs: dict[int, _LiveRun] = {}
        self._status_connections: dict[int, object] = {}
        self._spool_usage_windows: dict[int, _SpoolUsageWindow] = {}
        self._qidi_box_reports: dict[int, tuple[object, list[dict[str, Any]]]] = {}
        self._status_frame = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._refresh: Future[None] | None = None
        self._subscriptions: dict[int, tuple[int, str]] = {}
        self.bus: RealtimeBus = bus if bus is not None else InProcessBus()
        self._session_factory = (
            session_factory if session_factory is not None else get_session_factory()
        )
        self._provider_builder = provider_builder
        self.tasks: Dict[int, asyncio.Task] = {}
        self.stop_events: Dict[int, asyncio.Event] = {}
        self._lock = asyncio.Lock()
        self._last_status_write: Dict[int, tuple[PrinterStatus, str | None, float]] = {}
        self._active_job_cache: Dict[int, tuple[str, int]] = {}
        self._job_sync_breakers: Dict[int, tuple[int, float]] = {}
        self._job_sync_db_locks: Dict[int, threading.Lock] = {}
        self._last_job_sync_write: Dict[int, tuple[str, str, float, float]] = {}
        self._capture_tasks: Dict[tuple[int, int], asyncio.Task] = {}
        self._history_requested: set[int] = set()

    @staticmethod
    def _channel(printer_id: int) -> str:
        return f"printer:{printer_id}"

    async def attach(self, printer_id: int, ws: MessageSink) -> None:
        await self.bus.subscribe(self._channel(printer_id), ws)
        snap = await asyncio.to_thread(self._initial_snapshot, printer_id)
        if snap is not None:
            try:
                await ws({"type": "snapshot", "printer_id": printer_id, "data": snap})
            except Exception:  # noqa: BLE001 — best-effort initial send; drop on failure
                pass

    def _initial_snapshot(self, printer_id: int) -> dict | None:
        with self._session_factory.scoped_session() as session:
            return observations.snapshots(session, {printer_id}).get(printer_id)

    async def detach(self, printer_id: int, ws: MessageSink) -> None:
        await self.bus.unsubscribe(self._channel(printer_id), ws)

    async def _broadcast(self, printer_id: int, payload: Dict[str, Any]) -> None:
        await self.bus.publish(self._channel(printer_id), payload)

    async def add_printer(self, printer_id: int) -> None:
        async with self._lock:
            if printer_id in self.tasks:
                return
            lease = try_lease(f"printer-{printer_id}") if shared_runtime() else None
            if shared_runtime() and lease is None:
                return
            stop = asyncio.Event()
            self.stop_events[printer_id] = stop
            task = asyncio.create_task(
                self._run_printer(printer_id, stop), name=f"printer-{printer_id}"
            )
            if lease is not None:
                task.add_done_callback(lambda _: lease.close())
            self.tasks[printer_id] = task

    async def remove_printer(self, printer_id: int) -> None:
        async with self._lock:
            stop = self.stop_events.pop(printer_id, None)
            task = self.tasks.pop(printer_id, None)
            self._subscriptions.pop(printer_id, None)
            self._status_connections.pop(printer_id, None)
            self._spool_usage_windows.pop(printer_id, None)
            self._qidi_box_reports.pop(printer_id, None)
            self.snapshots.pop(printer_id, None)
            self._clear_live_print(printer_id)
            self._last_status_write.pop(printer_id, None)
            self._job_sync_breakers.pop(printer_id, None)
            self._last_job_sync_write.pop(printer_id, None)
            self._history_requested.discard(printer_id)
            capture_tasks = [
                self._capture_tasks.pop(key)
                for key in list(self._capture_tasks)
                if key[0] == printer_id
            ]
        if stop:
            stop.set()
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("printer hub: worker exit error for %s", printer_id)
        for capture_task in capture_tasks:
            capture_task.cancel()
        if capture_tasks:
            await asyncio.gather(*capture_tasks, return_exceptions=True)

    async def restart_printer(self, printer_id: int) -> None:
        await self.remove_printer(printer_id)
        await self.add_printer(printer_id)

    def _configured(self) -> dict[int, tuple[int, str]]:
        with self._session_factory.session() as session:
            return {
                pid: (version, epoch)
                for pid, version, epoch in session.exec(
                    select(Printer.id, Printer.edit_version, Printer.edit_epoch).where(
                        live(Printer)
                    )
                )
                if pid is not None
            }

    async def start_all(self) -> None:
        self._loop = asyncio.get_running_loop()
        await self.reconcile()

    def refresh_subscriptions(self) -> None:
        """Heartbeat callback. Coalesce slow refreshes without blocking renewal."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        if self._refresh is not None and not self._refresh.done():
            return
        self._refresh = asyncio.run_coroutine_threadsafe(self.reconcile(), loop)
        self._refresh.add_done_callback(self._refreshed)

    @staticmethod
    def _refreshed(future: Future[None]) -> None:
        if not future.cancelled() and (error := future.exception()) is not None:
            logger.error("printer subscription refresh failed", exc_info=error)

    async def reconcile(self) -> None:
        """Reacquire abandoned subscriptions and retire changed credentials."""
        from app.runtime.maintenance import restore_in_progress

        if await asyncio.to_thread(restore_in_progress):
            return
        desired = await asyncio.to_thread(self._configured)
        for pid, task in list(self.tasks.items()):
            if (
                task.done()
                or pid not in desired
                or (
                    pid in self._subscriptions
                    and self._subscriptions[pid] != desired[pid]
                )
            ):
                await self.remove_printer(pid)
        for pid in desired:
            await self.add_printer(pid)

    async def stop_all(self) -> None:
        self._loop = None
        if self._refresh is not None:
            self._refresh.cancel()
        async with self._lock:
            ids = list(self.tasks.keys())
        for pid in ids:
            await self.remove_printer(pid)

    async def _run_printer(self, printer_id: int, stop: asyncio.Event) -> None:
        reconnect_delay = 1.0
        while not stop.is_set():
            with self._session_factory.session() as session:
                printer = session.get(Printer, printer_id)
                if printer is None or printer.deleted_at is not None:
                    logger.info("printer worker[%s] gone; exiting", printer_id)
                    return
                provider = printer.provider
                printer_version = printer.edit_version
                printer_epoch = printer.edit_epoch
                self._subscriptions[printer_id] = (printer_version, printer_epoch)
                try:
                    if self._provider_builder is None:
                        raise RuntimeError(
                            "PrinterHub requires a provider builder from the composition root"
                        )
                    client = self._provider_builder(printer)
                except ProviderError as exc:
                    self._clear_live_print(printer_id)
                    self._last_job_sync_write.pop(printer_id, None)
                    await self._mark_status(
                        printer_id,
                        PrinterStatus.ERROR,
                        error=f"{exc.code}: {exc.detail}",
                    )
                    await asyncio.sleep(reconnect_delay)
                    reconnect_delay = min(reconnect_delay * 2, 30.0)
                    continue

            if provider is PrinterProvider.MOONRAKER:
                previous_stats = self.snapshots.get(printer_id, {}).get(
                    "print_stats", {}
                )
                for field in (*_MOONRAKER_MEASUREMENTS, "run_id", "run_started_at"):
                    previous_stats.pop(field, None)
            connection = object()
            self._status_connections[printer_id] = connection

            idle_session = idle.IdleSession(provider)

            async def on_status(
                status: Dict[str, Any],
                provider_client: PrinterProviderClient = client,
                evidence: idle.IdleSession = idle_session,
                source: object = connection,
                source_provider: PrinterProvider = provider,
                source_version: int = printer_version,
                source_epoch: str = printer_epoch,
            ) -> None:
                await self._handle_status(
                    printer_id,
                    status,
                    client=provider_client,
                    idle_session=evidence,
                    connection=source,
                    provider=source_provider,
                    printer_version=source_version,
                    printer_epoch=source_epoch,
                )

            try:
                initial = await client.query_status()
                initial_status = initial.get("result", {}).get("status", {})
                if isinstance(initial_status, dict) and initial_status:
                    await self._handle_status(
                        printer_id,
                        initial_status,
                        is_bootstrap=True,
                        client=client,
                        connection=connection,
                        provider=provider,
                        printer_version=printer_version,
                        printer_epoch=printer_epoch,
                    )
                await self._request_history_after_connect(printer_id)
            except Exception as exc:  # noqa: BLE001 - provider-specific failures
                await self._provider_offline(printer_id, str(exc))
                logger.warning(
                    "printer worker[%s] initial status query failed: %s",
                    printer_id,
                    exc,
                )
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(reconnect_delay * 2, 30.0)
                continue

            keep_live_run = False
            try:
                try:
                    await client.subscribe_status(on_status, stop_event=stop)
                finally:
                    idle_session.close()
                reconnect_delay = 1.0
                keep_live_run = not stop.is_set() and provider in (
                    PrinterProvider.PRUSALINK,
                    PrinterProvider.OCTOPRINT,
                )
            except Exception as exc:  # noqa: BLE001 — last-ditch
                logger.exception(
                    "printer worker[%s] subscribe crash: %s", printer_id, exc
                )
                await self._provider_offline(printer_id, str(exc))
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(reconnect_delay * 2, 30.0)
            finally:
                if self._status_connections.get(printer_id) is connection:
                    self._status_connections.pop(printer_id)
                    self._spool_usage_windows.pop(printer_id, None)
                    if not keep_live_run:
                        self._clear_live_print(printer_id)
                        self._last_job_sync_write.pop(printer_id, None)

    async def _request_history_after_connect(self, printer_id: int) -> None:
        """Ask for a history read once per connection.

        Runs the printer finished while it was unreachable, or while
        PrintStash was stopped, are only in its own history now.
        """
        if printer_id in self._history_requested or not begin_mutating_operation():
            return
        try:
            await asyncio.to_thread(history_sync.request_for, printer_id)
            self._history_requested.add(printer_id)
        except Exception:
            logger.exception(
                "printer hub: history sync request failed for %s", printer_id
            )
        finally:
            end_mutating_operation()

    async def _provider_offline(self, printer_id: int, error: str) -> None:
        self._status_connections.pop(printer_id, None)
        self._spool_usage_windows.pop(printer_id, None)
        self._qidi_box_reports.pop(printer_id, None)
        self._history_requested.discard(printer_id)
        self.snapshots.pop(printer_id, None)
        self._clear_live_print(printer_id)
        self._last_job_sync_write.pop(printer_id, None)
        await self._mark_status(printer_id, PrinterStatus.OFFLINE, error=error)
        if begin_mutating_operation():
            try:
                await asyncio.to_thread(self._forget_snapshot, printer_id)
            finally:
                end_mutating_operation()
        await self._broadcast(printer_id, {"type": "offline", "printer_id": printer_id})

    def _forget_snapshot(self, printer_id: int) -> None:
        with self._session_factory.scoped_session() as session:
            observations.clear(session, printer_id)

    def _persist_snapshot(
        self, printer_id, snapshot, active, received, version, epoch
    ) -> None:
        with self._session_factory.scoped_session() as session:
            if version is None or epoch is None:
                printer = session.get(Printer, printer_id)
                if printer is None:
                    return
                version, epoch = printer.edit_version, printer.edit_epoch
            observations.record(
                session,
                printer_id,
                snapshot,
                active,
                received=received,
                version=version,
                epoch=epoch,
            )

    async def _handle_status(
        self,
        printer_id: int,
        status: Dict[str, Any],
        *,
        client: Any | None = None,
        connection: object | None = None,
        provider: PrinterProvider | None = None,
        idle_session: idle.IdleSession | None = None,
        is_bootstrap: bool = False,
        printer_version: int | None = None,
        printer_epoch: str | None = None,
    ) -> None:
        if (
            connection is not None
            and self._status_connections.get(printer_id) is not connection
        ):
            return
        self._status_frame += 1
        frame = self._status_frame
        received_at = utcnow()
        if idle_session is not None:
            idle_session.observe(status, time.monotonic(), received_at)
        snap = self.snapshots.setdefault(printer_id, {})
        previous_key = _live_run_key(snap.get("print_stats", {}))
        changes = {
            name: fields for name, fields in status.items() if isinstance(fields, dict)
        }
        if provider is PrinterProvider.MOONRAKER and "print_stats" in changes:
            _reset_moonraker_measurements(
                snap.setdefault("print_stats", {}), changes["print_stats"]
            )
        for obj_name, fields in changes.items():
            existing = snap.setdefault(obj_name, {})
            existing.update(fields)

        print_stats = snap.get("print_stats", {})
        sync_print_stats = dict(print_stats)
        for key in (
            "_moonraker_pending_start",
            "_moonraker_pending_terminal",
            "_moonraker_resume_active",
        ):
            sync_print_stats.pop(key, None)
        if (
            client is not None
            and isinstance(client, ArtifactCaptureClient)
            and settings.bambu_external_capture_max_mb > 0
        ):
            sync_print_stats["_capture_available"] = True
        if isinstance(rfid := status.get("bambu_rfid"), dict):
            sync_print_stats["_bambu_rfid"] = rfid
        ms_state, vault_status = _derive_printer_status(snap)
        progress = float(snap.get("virtual_sdcard", {}).get("progress") or 0.0)
        filename = print_stats.get("filename") or None
        active = (
            vault_status in (PrinterStatus.PRINTING, PrinterStatus.PAUSED)
            and snap.get("webhooks", {}).get("state") != "shutdown"
        )
        if not active or not filename or previous_key != _live_run_key(print_stats):
            self._clear_live_print(printer_id)
        previous = self.live_print_observations.get(printer_id)
        reported_stats = changes.get("print_stats", {})
        fresh_identity = any(reported_stats.get(key) for key in _LIVE_RUN_KEYS)
        live_run = None
        if active and filename and (previous is not None or fresh_identity):
            live_run = self._live_runs.setdefault(printer_id, _LiveRun())
            if provider is PrinterProvider.OCTOPRINT:
                observed_run = live_run.observe_elapsed(
                    reported_stats.get("print_duration"),
                    previous.job_id if previous else None,
                )
                if observed_run is not live_run:
                    live_run = self._live_runs[printer_id] = observed_run
                    previous = None
            self._record_live_print(
                printer_id, vault_status, previous, changes, received_at
            )

        material_slots = status.get("material_slots")
        material_tools = status.get("material_tools")
        if isinstance(material_slots, list) or isinstance(material_tools, list):
            if begin_mutating_operation():
                try:
                    await asyncio.to_thread(
                        self._sync_material_state_db,
                        printer_id,
                        material_slots if isinstance(material_slots, list) else [],
                        material_tools if isinstance(material_tools, list) else None,
                        provider=provider,
                    )
                except Exception:
                    logger.exception(
                        "printer hub: material-state sync failed for %s", printer_id
                    )
                finally:
                    end_mutating_operation()
        if provider is PrinterProvider.MOONRAKER and (
            "multi_color_controller" in changes or "save_variables" in changes
        ):
            await self._sync_qidi_box(printer_id, snap, connection)

        window = None
        new_usage_start = False
        if (
            provider is PrinterProvider.MOONRAKER
            and connection is not None
            and reported_stats
            and (not is_bootstrap or ms_state in ("printing", "paused"))
        ):
            window, new_usage_start = self._observe_spool_usage(
                printer_id, connection, ms_state, filename, reported_stats
            )
        await self._mark_status(
            printer_id, vault_status, error=None, idle_session=idle_session
        )
        measured = None
        observed = None
        if window is not None:
            if active and is_bootstrap and not window.invalidated:
                sync_print_stats["_moonraker_resume_active"] = True
            if window.pending_start is not None:
                sync_print_stats["_moonraker_pending_start"] = window.pending_start
                if (
                    ms_state in _TERMINAL_REPORT_STATES
                    and window.identity is not None
                    and not window.invalidated
                ):
                    sync_print_stats["_moonraker_pending_terminal"] = True
        if window is not None and ms_state == "complete":
            sample = reported_stats.get("filament_used")
            terminal = _ReportedRun.from_print_stats(reported_stats)
            exact_terminal_zero = (
                window.identity is not None
                and type(sample) in (float, int)
                and sample == 0
                and terminal.run_id == window.identity.run_id
                and terminal.started_at == window.identity.started_at
            )
            if window.identity is not None and exact_terminal_zero:
                observed = spool_consumption.ObservedRunMeasurement(window.identity, 0)
            elif (
                not window.invalidated
                and window.identity is not None
                and window.measured_mm is not None
                and (window.measured_mm > 0 or "filament_used" in reported_stats)
            ):
                observed = spool_consumption.ObservedRunMeasurement(
                    window.identity, window.measured_mm
                )
            if observed is not None:
                if not window.invalidated and window.start is not None:
                    measured = spool_consumption.MeasuredRun(
                        window.start, observed.used_mm
                    )
                sync_print_stats["filament_used"] = observed.used_mm
        elif (
            provider is PrinterProvider.MOONRAKER
            and connection is not None
            and ms_state == "complete"
        ):
            report = _ReportedRun.from_print_stats(reported_stats)
            sample = reported_stats.get("filament_used")
            if (
                filename
                and report.run_id is not None
                and report.started_at is not None
                and type(sample) in (int, float)
                and math.isfinite(sample)
                and sample >= 0
            ):
                identity = spool_consumption.RunIdentity(
                    filename, report.run_id, report.started_at
                )
                observed = spool_consumption.ObservedRunMeasurement(
                    identity, float(sample)
                )
        reconcile = self._sync_active_job
        if measured is not None or new_usage_start:
            reconcile = partial(
                reconcile, usage_start=measured, force_reconcile=new_usage_start
            )
        if observed is not None:
            reconcile = partial(reconcile, observed=observed)
        reconciled = await reconcile(
            printer_id, ms_state, filename, progress, sync_print_stats
        )
        if (
            window is not None
            and window.pending_start is None
            and reconciled is not None
            and reconciled.pending_start is not None
        ):
            window.pending_start = reconciled.pending_start
        if (
            reconciled is not None
            and reconciled.active_job_id is not None
            and live_run is not None
            and self._live_runs.get(printer_id) is live_run
            and reconciled.active_job_id != live_run.excluded_job_id
            and (
                connection is None
                or self._status_connections.get(printer_id) is connection
            )
            and frame > live_run.confirmed_frame
        ):
            observation = self.live_print_observations[printer_id]
            self.live_print_observations[printer_id] = replace(
                observation, job_id=reconciled.active_job_id
            )
            live_run.confirmed_frame = frame
        capture = reconciled.capture if reconciled is not None else None
        if (
            capture is not None
            and client is not None
            and isinstance(client, ArtifactCaptureClient)
        ):
            job_id, remote_path = capture
            key = (printer_id, job_id)
            if key not in self._capture_tasks:
                task = asyncio.create_task(
                    self._capture_external_artifact(
                        printer_id, job_id, remote_path, client
                    ),
                    name=f"bambu-capture-{printer_id}-{job_id}",
                )
                self._capture_tasks[key] = task
                task.add_done_callback(
                    lambda _task, capture_key=key: self._capture_tasks.pop(
                        capture_key, None
                    )
                )

        if (
            connection is not None
            and self._status_connections.get(printer_id) is not connection
        ):
            return
        if begin_mutating_operation():
            try:
                await asyncio.to_thread(
                    self._persist_snapshot,
                    printer_id,
                    deepcopy(snap),
                    self.live_print_observations.get(printer_id),
                    received_at,
                    printer_version,
                    printer_epoch,
                )
            finally:
                end_mutating_operation()

        await self._broadcast(
            printer_id,
            {"type": "update", "printer_id": printer_id, "data": changes},
        )

        if (
            window is not None
            and reconciled is not None
            and self._spool_window_current(printer_id, window)
            and isinstance(client, spool_consumption.Inspector)
        ):
            if (
                new_usage_start
                and (
                    window.pending_start is None
                    or ensure_utc(received_at) - ensure_utc(window.pending_start[1])
                    <= dispatch_leases.START_OBSERVATION_MAX_AGE
                )
                and reconciled.active_job_id is not None
                and printer_version is not None
                and printer_epoch is not None
            ):
                await self._remember_spool_usage(
                    printer_id,
                    printer_version,
                    printer_epoch,
                    reconciled.active_job_id,
                    window,
                    client,
                )
            elif reconciled.consumption is not None:
                await self._finish_spool_usage(
                    printer_id, window, reconciled.consumption, client
                )

    def _observe_spool_usage(
        self,
        printer_id: int,
        connection: object,
        state: str,
        filename: str | None,
        fields: dict[str, Any],
    ) -> tuple[_SpoolUsageWindow, bool]:
        window = self._spool_usage_windows.get(printer_id)
        active = state in ("printing", "paused")
        if window is None or window.connection is not connection:
            window = _SpoolUsageWindow(
                connection, state, filename if active or state == "complete" else None
            )
            self._spool_usage_windows[printer_id] = window
        elif state == "printing" and window.state in (
            *_NO_ACTIVE_JOB_STATES,
            *_TERMINAL_REPORT_STATES,
        ):
            window = _SpoolUsageWindow(connection, state, filename, fresh_start=True)
            self._spool_usage_windows[printer_id] = window
        elif (not active and state not in _TERMINAL_REPORT_STATES) or (
            window.filename is not None and filename != window.filename
        ):
            window = _SpoolUsageWindow(connection, state)
            self._spool_usage_windows[printer_id] = window
            return window, False

        window.state = state
        if window.filename is None or window.invalidated:
            return window, False
        report = _ReportedRun.from_print_stats(fields)
        if (
            fields.get("run_id") is not None
            and (not isinstance(fields["run_id"], str) or report.run_id is None)
        ) or (
            fields.get("run_started_at") is not None
            and (
                type(fields["run_started_at"]) not in (int, float)
                or report.started_at is None
            )
        ):
            window.invalidated = True
            return window, False
        new_start = False
        if window.identity is None:
            for field, attr, value in (
                ("run_id", "reported_run_id", report.run_id),
                ("run_started_at", "reported_started_at", report.started_at),
            ):
                if field in fields:
                    previous = getattr(window, attr)
                    if previous is not None and previous != value:
                        window.invalidated = True
                        return window, False
                    setattr(window, attr, value)
            if (
                window.reported_run_id is not None
                and window.reported_started_at is not None
            ):
                window.identity = spool_consumption.RunIdentity(
                    window.filename, window.reported_run_id, window.reported_started_at
                )
                new_start = active and window.fresh_start
        elif ("run_id" in fields and report.run_id != window.identity.run_id) or (
            "run_started_at" in fields
            and report.started_at != window.identity.started_at
        ):
            window.invalidated = True
        if window.identity is not None and not window.invalidated:
            self._capture_usage_sample(window, fields)
        return window, new_start and not window.invalidated

    @staticmethod
    def _capture_usage_sample(
        window: _SpoolUsageWindow, fields: dict[str, Any]
    ) -> None:
        if "filament_used" in fields:
            sample = fields["filament_used"]
            measured = _reported_float(sample) if type(sample) in (int, float) else None
            if (
                measured is None
                or not math.isfinite(measured)
                or measured < 0
                or (window.measured_mm is not None and measured < window.measured_mm)
            ):
                window.invalidated = True
            else:
                window.measured_mm = measured
        for duration_field in ("total_duration", "print_duration"):
            if duration_field not in fields:
                continue
            duration = fields[duration_field]
            elapsed = (
                _reported_float(duration) if type(duration) in (int, float) else None
            )
            previous = window.duration_samples.get(duration_field)
            if (
                elapsed is None
                or not math.isfinite(elapsed)
                or elapsed < 0
                or (previous is not None and elapsed < previous)
            ):
                window.invalidated = True
            else:
                window.duration_samples[duration_field] = elapsed

    def _spool_window_current(self, printer_id: int, window: _SpoolUsageWindow) -> bool:
        return (
            self._status_connections.get(printer_id) is window.connection
            and self._spool_usage_windows.get(printer_id) is window
            and not window.invalidated
        )

    async def _remember_spool_usage(
        self,
        printer_id: int,
        printer_version: int,
        printer_epoch: str,
        job_id: int,
        window: _SpoolUsageWindow,
        client: spool_consumption.Inspector,
    ) -> None:
        identity = window.identity
        if identity is None or window.state not in ("printing", "paused"):
            return
        try:
            target = await asyncio.to_thread(
                spool_consumption.start_settings,
                self._session_factory,
                printer_id,
                printer_version,
                printer_epoch,
                job_id,
                identity,
            )
            if target is None or not self._spool_window_current(printer_id, window):
                return
            observation = await spool_consumption.inspect(client)
            if not self._spool_window_current(
                printer_id, window
            ) or window.state not in ("printing", "paused"):
                return
            settings_version, spool_id = target
            start = spool_consumption.WatchedStart(
                identity, settings_version, spool_id, observation
            )
            if not begin_mutating_operation():
                return
            try:
                remembered = await asyncio.to_thread(
                    spool_consumption.remember_start,
                    self._session_factory,
                    printer_id,
                    job_id,
                    start,
                )
            finally:
                end_mutating_operation()
            if remembered and self._spool_window_current(printer_id, window):
                window.start = start
        except Exception:
            logger.warning(
                "Spoolman start observation could not be recorded for printer %s",
                printer_id,
            )

    async def _finish_spool_usage(
        self,
        printer_id: int,
        window: _SpoolUsageWindow,
        completion: spool_consumption.Completion,
        client: spool_consumption.Inspector,
    ) -> None:
        try:
            observation = await spool_consumption.inspect(client)
            if (
                not self._spool_window_current(printer_id, window)
                or not begin_mutating_operation()
            ):
                return
            try:
                await spool_consumption.dispatch_once(
                    self._session_factory,
                    completion,
                    observation,
                    lambda: self._spool_window_current(printer_id, window),
                )
            finally:
                end_mutating_operation()
        except Exception:
            logger.warning(
                "Spoolman completion observation could not be recorded for receipt %s",
                completion.receipt_id,
            )

    def _clear_live_print(self, printer_id: int) -> None:
        self.live_print_observations.pop(printer_id, None)
        self._live_runs.pop(printer_id, None)

    def _record_live_print(
        self,
        printer_id: int,
        status: PrinterStatus,
        previous: LivePrintObservation | None,
        frame: dict[str, dict[str, Any]],
        received_at: datetime,
    ) -> None:
        progress_fields = frame.get("virtual_sdcard", {})
        print_fields = frame.get("print_stats", {})
        progress = previous.progress if previous else None
        eta = (
            previous.estimated_finish_at
            if previous and previous.status == status
            else None
        )
        if "progress" in progress_fields:
            progress = _live_number(progress_fields["progress"], 1)
        if status is PrinterStatus.PRINTING and "remaining_minutes" in print_fields:
            max_delta = datetime.max.replace(tzinfo=received_at.tzinfo) - received_at
            minutes = _live_number(
                print_fields["remaining_minutes"], max_delta // timedelta(minutes=1)
            )
            eta = (
                received_at + timedelta(minutes=minutes)
                if minutes is not None and minutes.is_integer()
                else None
            )
        if (
            previous is not None
            and previous.status is status
            and "progress" not in progress_fields
            and "remaining_minutes" not in print_fields
        ):
            return
        self.live_print_observations[printer_id] = LivePrintObservation(
            status=status,
            job_id=previous.job_id if previous else None,
            observed_at=received_at,
            progress=progress,
            estimated_finish_at=eta,
        )

    async def _sync_qidi_box(
        self, printer_id: int, snap: dict[str, Any], connection: object | None
    ) -> None:
        slots = qidi_box_material_slots(snap)
        if slots is None:
            return
        reported = self._qidi_box_reports.get(printer_id)
        if (
            connection is not None
            and reported is not None
            and reported[0] is connection
            and reported[1] == slots
        ):
            return
        if not begin_mutating_operation():
            return
        try:
            applied = await asyncio.to_thread(
                self._sync_material_state_db,
                printer_id,
                list(slots),
                provider=PrinterProvider.MOONRAKER,
                source=MaterialSource.QIDI_BOX,
            )
        except Exception:
            logger.exception(
                "printer hub: QIDI Box state sync failed for %s", printer_id
            )
        else:
            if applied and connection is not None:
                self._qidi_box_reports[printer_id] = (connection, slots)
        finally:
            end_mutating_operation()

    def _sync_material_state_db(
        self,
        printer_id: int,
        slots: list[object],
        tools: list[object] | None = None,
        *,
        provider: PrinterProvider | None = None,
        source: MaterialSource | None = None,
    ) -> bool:
        """Record one provider report, or return False when it does not apply."""
        with self._session_factory.session() as session:
            printer = spool_consumption.lock_printer(session, printer_id)
            if (
                printer is None
                or printer.deleted_at is not None
                or not printer.provider_material_sync_enabled
                or (provider is not None and printer.provider != provider)
            ):
                return False
            if source is None:
                source = (
                    MaterialSource.BAMBU_AMS
                    if printer.provider == PrinterProvider.BAMBU_LAN
                    else MaterialSource.MOONRAKER_SPOOLMAN
                )
            existing = {
                row.slot_key: row
                for row in session.exec(
                    select(PrinterMaterialSlot).where(
                        PrinterMaterialSlot.printer_id == printer_id,
                        PrinterMaterialSlot.source == source,
                    )
                ).all()
            }
            now = utcnow()
            facts_changed = False
            seen: set[str] = set()
            for item in slots:
                if not isinstance(item, dict):
                    continue
                if source in (
                    MaterialSource.MOONRAKER_SPOOLMAN,
                    MaterialSource.QIDI_BOX,
                ):
                    number = item.get("external_spool_id")
                    item = {
                        "slot_key": item.get("slot_key"),
                        "label": item.get("label"),
                        "tool_key": item.get("tool_key"),
                        "state": item.get("state")
                        if source == MaterialSource.QIDI_BOX
                        else None,
                        "spool_id": number
                        if type(number) is int and number > 0
                        else None,
                    }
                slot_key = str(item.get("slot_key") or "").strip()
                if not slot_key:
                    continue
                seen.add(slot_key)
                previous = existing.get(slot_key)
                row = previous or PrinterMaterialSlot(
                    printer_id=printer_id,
                    slot_key=slot_key,
                    label=str(item.get("label") or slot_key),
                    source=source,
                )
                raw_state = str(item.get("state") or "unknown").lower()
                row.label = str(item.get("label") or slot_key)
                row.tool_key = str(item["tool_key"]) if item.get("tool_key") else None
                row.state = (
                    MaterialSlotState(raw_state)
                    if raw_state in {state.value for state in MaterialSlotState}
                    else MaterialSlotState.UNKNOWN
                )
                row.material_type = (
                    str(item["material_type"]).strip()
                    if item.get("material_type")
                    else None
                )
                row.material_brand = (
                    str(item["material_brand"]).strip()
                    if item.get("material_brand")
                    else None
                )
                color = str(item.get("color_hex") or "").strip().upper().lstrip("#")
                row.color_hex = (
                    f"#{color[:6]}"
                    if len(color) >= 6
                    and all(char in "0123456789ABCDEF" for char in color[:6])
                    else None
                )
                row.tray_uuid = _reported_text(item.get("tray_uuid"))
                row.tray_info_idx = _reported_text(item.get("tray_info_idx"))
                remain = item.get("remain_percent")
                row.remain_percent = remain if type(remain) in (float, int) else None
                row.spool_id = (
                    item.get("spool_id")
                    if isinstance(item.get("spool_id"), int)
                    else None
                )
                row.spool_name = (
                    str(item["spool_name"]) if item.get("spool_name") else None
                )
                row.spool_filament_id = (
                    item.get("spool_filament_id")
                    if isinstance(item.get("spool_filament_id"), int)
                    else None
                )
                if (
                    previous is None
                    or row.observed_at is None
                    or session.is_modified(row, include_collections=False)
                ):
                    facts_changed = True
                row.observed_at = now
                row.updated_at = now
                session.add(row)
            for slot_key, row in existing.items():
                if slot_key not in seen:
                    facts_changed = True
                    session.delete(row)
            if tools is not None:
                existing_tools = {
                    row.tool_key: row
                    for row in session.exec(
                        select(PrinterTool).where(
                            PrinterTool.printer_id == printer_id,
                            PrinterTool.source == source,
                        )
                    ).all()
                }
                seen_tools: set[str] = set()
                for item in tools:
                    if not isinstance(item, dict):
                        continue
                    tool_key = str(item.get("tool_key") or "").strip()
                    if not tool_key:
                        continue
                    seen_tools.add(tool_key)
                    previous_tool = existing_tools.get(tool_key)
                    tool = previous_tool or PrinterTool(
                        printer_id=printer_id,
                        tool_key=tool_key,
                        label=str(item.get("label") or tool_key),
                        source=source,
                    )
                    raw_nozzle = item.get("nozzle_diameter_mm")
                    tool.label = str(item.get("label") or tool_key)
                    tool.nozzle_diameter_mm = (
                        float(raw_nozzle)
                        if isinstance(raw_nozzle, (int, float))
                        and not isinstance(raw_nozzle, bool)
                        and raw_nozzle > 0
                        else None
                    )
                    if (
                        previous_tool is None
                        or tool.observed_at is None
                        or session.is_modified(tool, include_collections=False)
                    ):
                        facts_changed = True
                    tool.observed_at = now
                    tool.updated_at = now
                    session.add(tool)
                for tool_key, tool in existing_tools.items():
                    if tool_key not in seen_tools:
                        facts_changed = True
                        session.delete(tool)
            if facts_changed:
                printer.updated_at = now
            session.commit()
            return True

    async def _mark_status(
        self,
        printer_id: int,
        status: PrinterStatus,
        *,
        error: str | None,
        idle_session: idle.IdleSession | None = None,
    ) -> None:
        now = time.monotonic()
        last = self._last_status_write.get(printer_id)
        if (
            last is not None
            and last[0] == status
            and last[1] == error
            and now - last[2] < _STATUS_WRITE_INTERVAL_S
        ):
            return
        if not begin_mutating_operation():
            return
        self._last_status_write[printer_id] = (status, error, now)
        try:
            interval = (
                idle_session.take_interval(now)
                if idle_session is not None and status == PrinterStatus.READY
                else None
            )
            try:
                await asyncio.to_thread(
                    self._mark_status_db, printer_id, status, error, interval
                )
            except Exception:
                logger.exception(
                    "printer hub: failed to mark status for %s", printer_id
                )
        finally:
            end_mutating_operation()

    def _mark_status_db(
        self,
        printer_id: int,
        status: PrinterStatus,
        error: str | None,
        interval: Interval | None = None,
    ) -> None:
        with self._session_factory.session() as session:
            p = spool_consumption.lock_printer(session, printer_id)
            if p is None or p.deleted_at is not None:
                return
            prev_status = p.status
            now = utcnow()
            if prev_status != status or p.last_error != error:
                p.updated_at = now
            p.status = status
            p.last_seen_at = now
            p.last_error = error
            session.add(p)
            if status == PrinterStatus.OFFLINE and prev_status not in (
                PrinterStatus.OFFLINE,
                PrinterStatus.UNKNOWN,
            ):
                notifications.enqueue_for_event(
                    session,
                    NotificationEventType.PRINTER_OFFLINE,
                    printer_id=printer_id,
                )
            if status == PrinterStatus.READY and prev_status != PrinterStatus.READY:
                from app.modules.work.submission import nudge_after_commit

                nudge_after_commit(session, JobKind.PRINTING_DISPATCH)
            if (
                interval is not None
                and prev_status == status == PrinterStatus.READY
                and p.deleted_at is None
            ):
                idle.record(session, printer_id, interval)
            session.commit()

    async def _sync_active_job(
        self,
        printer_id: int,
        ms_state: str,
        filename: str | None,
        progress: float,
        print_stats: Dict[str, Any],
        *,
        usage_start: spool_consumption.MeasuredRun | None = None,
        observed: spool_consumption.ObservedRunMeasurement | None = None,
        force_reconcile: bool = False,
    ) -> _ReconciledJob | None:
        """Reflect the normalized provider state onto the matching PrintJob row.

        If no matching PrintJob exists and the printer is actively printing
        or paused, a placeholder row with source="external" is created so
        externally-initiated jobs are captured in the vault history.
        """
        if not filename and ms_state not in (
            *_NO_ACTIVE_JOB_STATES,
            "complete",
            "cancelled",
        ):
            self._last_job_sync_write.pop(printer_id, None)
            return None
        now = time.monotonic()
        breaker = self._job_sync_breakers.get(printer_id)
        if breaker is not None and now < breaker[1]:
            return None
        last = self._last_job_sync_write.get(printer_id)
        if (
            not force_reconcile
            and last is not None
            and last[0] == (filename or "")
            and last[1] == ms_state
            and now - last[3] < _JOB_PROGRESS_WRITE_INTERVAL_S
            and not print_stats.get("external_artifact_path")
        ):
            return None
        if not begin_mutating_operation():
            return None
        try:
            writeback = self._sync_active_job_db
            if usage_start is not None:
                writeback = partial(writeback, usage_start=usage_start)
            if observed is not None:
                writeback = partial(writeback, observed=observed)
            reconciled = await asyncio.to_thread(
                writeback, printer_id, ms_state, filename, progress, print_stats
            )
            self._job_sync_breakers.pop(printer_id, None)
            self._last_job_sync_write[printer_id] = (
                filename or "",
                ms_state,
                progress,
                now,
            )
            return reconciled
        except Exception:
            failures = (breaker[0] if breaker is not None else 0) + 1
            delay = 0.0
            if failures >= _JOB_SYNC_BREAKER_THRESHOLD:
                delay = min(
                    30.0 * (2 ** (failures - _JOB_SYNC_BREAKER_THRESHOLD)),
                    _JOB_SYNC_BREAKER_MAX_DELAY_S,
                )
            self._job_sync_breakers[printer_id] = (failures, now + delay)
            logger.exception("printer hub: job sync failed for printer %s", printer_id)
            return None
        finally:
            end_mutating_operation()

    def _observed_terminal_job(
        self,
        session: Session,
        printer_id: int,
        ms_state: str,
        print_stats: Dict[str, Any],
    ) -> PrintJob | None:
        previous = self._last_job_sync_write.get(printer_id)
        cached = self._active_job_cache.get(printer_id)
        if (
            ms_state not in ("complete", "cancelled")
            or previous is None
            or previous[1] not in ("printing", "paused")
            or cached is None
            or previous[0] != cached[0]
            or _bambu_identity(print_stats)
        ):
            return None
        return session.exec(
            select(PrintJob).where(
                PrintJob.id == cached[1],
                PrintJob.printer_id == printer_id,
                PrintJob.state.in_(_OBSERVED_ACTIVE_JOB_STATES),  # type: ignore[union-attr]
                PrintJob.finished_at.is_(None),  # type: ignore[union-attr]
                PrintJob.dedupe_absorbed_at.is_(None),  # type: ignore[union-attr]
                live(PrintJob),
            )
        ).first()

    def _sync_active_job_db(
        self,
        printer_id: int,
        ms_state: str,
        filename: str | None,
        progress: float,
        print_stats: Dict[str, Any],
        *,
        usage_start: spool_consumption.MeasuredRun | None = None,
        observed: spool_consumption.ObservedRunMeasurement | None = None,
    ) -> _ReconciledJob | None:
        lock = self._job_sync_db_locks.setdefault(printer_id, threading.Lock())
        with lock:
            return self._sync_active_job_db_locked(
                printer_id,
                ms_state,
                filename,
                progress,
                print_stats,
                usage_start=usage_start,
                observed=observed,
            )

    def _sync_active_job_db_locked(
        self,
        printer_id: int,
        ms_state: str,
        filename: str | None,
        progress: float,
        print_stats: Dict[str, Any],
        *,
        usage_start: spool_consumption.MeasuredRun | None = None,
        observed: spool_consumption.ObservedRunMeasurement | None = None,
    ) -> _ReconciledJob | None:
        with self._session_factory.session() as session:
            begin_write(session, immediate=True)
            production_attempts.lock_printer(session, printer_id)
            if ms_state in _NO_ACTIVE_JOB_STATES:
                if _stage_disappeared_jobs(session, printer_id):
                    if not _has_start_in_progress(session, printer_id):
                        wake_dispatch_after_commit(session)
                    session.commit()
                self._active_job_cache.pop(printer_id, None)
                return None
            job = None
            if not filename:
                job = self._observed_terminal_job(
                    session, printer_id, ms_state, print_stats
                )
                if job is None:
                    return None
                filename = job.remote_filename
                if ms_state == "cancelled":
                    progress = job.progress
            printer = session.get(Printer, printer_id)
            moonraker_printer = (
                printer is not None and printer.provider is PrinterProvider.MOONRAKER
            )
            bambu_printer = (
                printer is not None and printer.provider == PrinterProvider.BAMBU_LAN
            )
            provider_job_id = next(
                (
                    text
                    for value in (
                        print_stats.get("external_task_id"),
                        print_stats.get("external_subtask_id"),
                        print_stats.get("external_project_id"),
                    )
                    if (text := _reported_text(value)) not in (None, "0")
                ),
                None,
            )
            cached = self._active_job_cache.get(printer_id)
            incoming_identity = _bambu_identity(print_stats)
            reported_run = _ReportedRun.from_print_stats(print_stats)
            run = (
                _ReportedRun(None, reported_run.started_at)
                if incoming_identity
                else reported_run
            )
            observed_at = utcnow()
            pending_report = print_stats.get("_moonraker_pending_start")
            pending_start = None
            restored_pending = False
            if (
                moonraker_printer
                and pending_report is not None
                and run.started_at is not None
            ):
                pending = session.get(PrintJob, pending_report[0])
                if (
                    pending is not None
                    and pending.printer_id == printer_id
                    and pending.remote_filename == filename
                    and pending.start_requested_at == pending_report[1]
                    and not dispatch_leases.start_matches_request(
                        pending, run.started_at, before=observed_at
                    )
                ):
                    restored_pending = _restore_disproved_moonraker_start(
                        session, pending, pending_report[1]
                    )
            if job is None and cached is not None:
                cached_job = production_attempts.lock_job(session, cached[1])
                if (
                    cached_job is not None
                    and cached_job.dedupe_absorbed_at is None
                    and cached_job.printer_id == printer_id
                    and cached_job.finished_at is None
                    and cached_job.state is not PrintJobState.QUEUED
                    and cached_job.hold_reason is None
                    and (
                        not moonraker_printer
                        or _can_match_moonraker_job(
                            session, cached_job, ms_state, run, observed_at
                        )
                    )
                    and (
                        (
                            not incoming_identity
                            and cached_job.remote_filename == filename
                            and _identityless_filename_match_allowed(
                                bambu_printer, cached_job
                            )
                            and not run.contradicts(cached_job)
                        )
                        or (
                            incoming_identity
                            and (
                                _bambu_identity_matches(
                                    incoming_identity, _bambu_identity(cached_job)
                                )
                                or _bambu_project_task_transition(
                                    incoming_identity, cached_job, filename, ms_state
                                )
                            )
                        )
                    )
                ):
                    job = cached_job

            if job is None:
                rows = session.exec(
                    select(PrintJob)
                    .where(
                        PrintJob.printer_id == printer_id,
                        col(PrintJob.state) != PrintJobState.QUEUED,
                        col(PrintJob.hold_reason).is_(None),
                        live(PrintJob),
                    )
                    .order_by(PrintJob.created_at.desc())  # type: ignore[attr-defined]
                ).all()
                for candidate in rows:
                    candidate_identity = _bambu_identity(candidate)
                    if _bambu_identity_matches(incoming_identity, candidate_identity):
                        job = candidate
                        break
                subtask = incoming_identity.get("external_subtask_id")
                if job is None and bambu_printer and subtask:
                    job = next(
                        (
                            row
                            for row in rows
                            if row.source == "vault"
                            and row.plate_index is not None
                            and row.provider_job_id == subtask
                            and row.finished_at is None
                            and not _bambu_identity(row)
                            and row.state
                            in (PrintJobState.UPLOADING, PrintJobState.STARTED)
                        ),
                        None,
                    )
                if (
                    job is None
                    and bambu_printer
                    and subtask
                    and ms_state in ("printing", "paused", "complete")
                ):
                    now = ensure_utc(utcnow())
                    job = next(
                        (
                            row
                            for row in rows
                            if row.provider_job_id == subtask
                            and row.state == PrintJobState.FAILED
                            and row.error == dispatch_leases.OUTCOME_UNKNOWN
                            and timedelta(0)
                            <= now
                            - ensure_utc(row.dispatch_claimed_at or row.created_at)
                            <= dispatch_leases.DISPATCH_LEASE_MAX_AGE
                            and dispatch_leases.settle_unknown(
                                session, row, DispatchResolution.REBOUND
                            )
                        ),
                        None,
                    )
                if job is None:
                    for candidate in rows:
                        if _bambu_project_task_transition(
                            incoming_identity, candidate, filename, ms_state
                        ):
                            job = candidate
                            break
                if (
                    job is None
                    and bambu_printer
                    and incoming_identity
                    and ms_state in ("printing", "paused")
                ):
                    remote_path = print_stats.get("external_gcode_file")
                    now = ensure_utc(utcnow())
                    starting = [
                        row
                        for row in rows
                        if row.source == "vault"
                        and row.plate_index is None
                        and row.state == PrintJobState.STARTED
                        and row.started_at is not None
                        and row.finished_at is None
                        and not _bambu_identity(row)
                        and row.provider_job_id is None
                        and remote_path == f"/cache/{row.remote_filename}"
                        and timedelta(0)
                        <= now - ensure_utc(row.started_at)
                        <= timedelta(seconds=60)
                    ]
                    if len(starting) == 1:
                        job = starting[0]
                if job is None and run.run_id is not None:
                    job = next(
                        (
                            candidate
                            for candidate in rows
                            if (
                                candidate.remote_filename == filename
                                or (
                                    run.started_at is not None
                                    and candidate.provider_started_at is not None
                                )
                            )
                            and candidate.dedupe_absorbed_at is None
                            and run.names(candidate)
                            and not run.contradicts(candidate)
                            and (
                                not moonraker_printer
                                or _can_match_moonraker_job(
                                    session, candidate, ms_state, run, observed_at
                                )
                            )
                        ),
                        None,
                    )
                candidates: list[PrintJob] = []
                if job is None and not incoming_identity:
                    candidates = [
                        candidate
                        for candidate in rows
                        if candidate.remote_filename == filename
                        and candidate.finished_at is None
                        and candidate.dedupe_absorbed_at is None
                        and candidate.state
                        in (
                            PrintJobState.UPLOADING,
                            PrintJobState.STARTED,
                            *_OBSERVED_ACTIVE_JOB_STATES,
                        )
                        and _identityless_filename_match_allowed(
                            bambu_printer, candidate
                        )
                        and not run.contradicts(candidate)
                        and (
                            not moonraker_printer
                            or _can_match_moonraker_job(
                                session, candidate, ms_state, run, observed_at
                            )
                        )
                    ]
                    if moonraker_printer:
                        active_candidates = [
                            candidate
                            for candidate in candidates
                            if candidate.state in _OBSERVED_ACTIVE_JOB_STATES
                        ]
                        exact_terminal_commands = [
                            candidate
                            for candidate in candidates
                            if ms_state in _TERMINAL_REPORT_STATES
                            and _requires_moonraker_admission(candidate)
                            and candidate.provider_job_id is None
                            and candidate.provider_started_at is None
                        ]
                        matching = (
                            exact_terminal_commands or active_candidates or candidates
                        )
                        if len(matching) == 1:
                            job = matching[0]
                    else:
                        job = next(iter(candidates), None)
                if job is None and moonraker_printer and pending_report is not None:
                    job = next(
                        (
                            candidate
                            for candidate in rows
                            if (candidate.id, candidate.start_requested_at)
                            == pending_report
                            and candidate.remote_filename == filename
                            and candidate.state
                            in (
                                PrintJobState.UPLOADING,
                                PrintJobState.STARTED,
                                *_OBSERVED_ACTIVE_JOB_STATES,
                            )
                            and candidate.finished_at is None
                            and candidate.provider_job_id is None
                            and candidate.provider_started_at is None
                            and candidate.dedupe_absorbed_at is None
                            and not run.contradicts(candidate)
                            and (
                                run.started_at is None
                                or dispatch_leases.start_matches_request(
                                    candidate, run.started_at, before=observed_at
                                )
                            )
                        ),
                        None,
                    )
                    if job is not None:
                        pending_start = pending_report
                if (
                    job is None
                    and pending_report is None
                    and moonraker_printer
                    and ms_state in ("printing", "paused")
                ):
                    awaiting = [
                        candidate
                        for candidate in rows
                        if candidate.remote_filename == filename
                        and candidate.finished_at is None
                        and candidate.dedupe_absorbed_at is None
                        and (
                            _awaiting_moonraker_identity(
                                session, candidate, run, observed_at
                            )
                            or (
                                print_stats.get("_moonraker_resume_active") is True
                                and not candidates
                                and _can_resume_moonraker_job(
                                    candidate, run, observed_at
                                )
                            )
                        )
                    ]
                    if len(awaiting) == 1:
                        [job] = awaiting
                        assert job.id is not None
                        assert job.start_requested_at is not None
                        pending_start = (job.id, job.start_requested_at)
                    elif awaiting:
                        return None
                if (
                    job is not None
                    and pending_start is not None
                    and job.state is PrintJobState.UPLOADING
                    and not (
                        print_stats.get("_moonraker_pending_terminal") is True
                        and run.run_id is not None
                        and run.started_at is not None
                        and dispatch_leases.has_start_intent(session, job, observed_at)
                    )
                ):
                    return _ReconciledJob(None, None, pending_start=pending_start)
                if (
                    job is None
                    and not incoming_identity
                    and ms_state
                    in (
                        "complete",
                        "cancelled",
                        "error",
                        "failed",
                    )
                ):
                    latest = next(
                        (
                            candidate
                            for candidate in rows
                            if candidate.remote_filename == filename
                            and candidate.finished_at is not None
                            and candidate.dedupe_absorbed_at is None
                            and _identityless_filename_match_allowed(
                                bambu_printer, candidate
                            )
                        ),
                        None,
                    )
                    if latest is not None and not run.contradicts(latest):
                        job = latest

            if (
                run.started_at is not None
                or job is None
                or job.state not in production_attempts.ACTIVE
            ) and production_attempts.replays_retired_run(
                session,
                printer_id,
                filename,
                provider_job_id or run.run_id,
                run.started_at,
                terminal=ms_state not in ("printing", "paused"),
            ):
                return None

            if job is not None:
                assert job.id is not None
                job = production_attempts.lock_job(session, job.id)
                if (
                    job is None
                    or job.printer_id != printer_id
                    or job.state is PrintJobState.QUEUED
                ):
                    return None
            if job is not None and job.finished_at is not None:
                if ms_state not in ("printing", "paused") or (
                    run.started_at is not None
                    and job.provider_started_at is not None
                    and not run.contradicts(job)
                ):
                    if restored_pending:
                        session.commit()
                    return None
                job = None
                self._active_job_cache.pop(printer_id, None)

            if job is None:
                if ms_state in (
                    "printing",
                    "paused",
                    "complete",
                    "cancelled",
                    "error",
                ):
                    sentinel_file_id, sentinel_model_id = ensure_unattributed_artifact(
                        session
                    )
                    job = PrintJob(
                        printer_id=printer_id,
                        file_id=sentinel_file_id,
                        model_id=sentinel_model_id,
                        remote_filename=filename,
                        source="external",
                        provider_job_id=provider_job_id or run.run_id,
                        provider_started_at=run.started_at,
                        artifact_evidence="metadata_only",
                    )
                    session.add(job)
                    session.flush()
                    logger.info(
                        "captured external print job %s on printer %s (state=%s)",
                        filename,
                        printer_id,
                        ms_state,
                    )
                else:
                    return None

            assert job.id is not None
            self._active_job_cache[printer_id] = (filename, job.id)

            new_state: PrintJobState
            if ms_state == "printing":
                new_state = PrintJobState.PRINTING
            elif ms_state == "paused":
                new_state = PrintJobState.PAUSED
            elif ms_state == "complete":
                new_state = PrintJobState.COMPLETED
            elif ms_state == "cancelled":
                new_state = PrintJobState.CANCELLED
            elif ms_state == "error":
                new_state = PrintJobState.FAILED
            elif ms_state == "failed":
                new_state = PrintJobState.FAILED
            else:
                new_state = job.state

            if new_state in (
                PrintJobState.COMPLETED,
                PrintJobState.CANCELLED,
                PrintJobState.FAILED,
            ):
                dispatch_leases.lock_stock_settlement(session, [job])
            changed = False
            reported_fields = {
                "external_display_name": _reported_text(
                    print_stats.get("external_display_name")
                ),
                "external_task_id": _reported_text(print_stats.get("external_task_id")),
                "external_subtask_id": _reported_text(
                    print_stats.get("external_subtask_id")
                ),
                "external_project_id": _reported_text(
                    print_stats.get("external_project_id")
                ),
                "external_profile_id": _reported_text(
                    print_stats.get("external_profile_id")
                ),
                "external_gcode_file": _reported_text(
                    print_stats.get("external_gcode_file")
                ),
                "external_plate_index": _reported_int(
                    print_stats.get("external_plate_index")
                ),
                "external_current_layer": _reported_int(
                    print_stats.get("external_current_layer")
                ),
                "external_total_layers": _reported_int(
                    print_stats.get("external_total_layers")
                ),
                "external_nozzle_diameter": _reported_float(
                    print_stats.get("external_nozzle_diameter")
                ),
            }
            for field_name, value in reported_fields.items():
                if value is None:
                    continue
                current = getattr(job, field_name)
                if field_name in _BAMBU_ID_FIELDS:
                    current_text = _reported_text(current)
                    if current_text not in (None, "0") and current_text != value:
                        continue
                if current != value:
                    setattr(job, field_name, value)
                    changed = True
            if provider_job_id and job.provider_job_id != provider_job_id:
                job.provider_job_id = provider_job_id
                changed = True
            if pending_start is None or (
                run.run_id is not None and run.started_at is not None
            ):
                if run.run_id is not None and job.provider_job_id is None:
                    job.provider_job_id = run.run_id
                    changed = True
                if run.started_at is not None and job.provider_started_at is None:
                    job.provider_started_at = run.started_at
                    changed = True
            capture_path = _reported_text(
                print_stats.get("external_artifact_path")
                or print_stats.get("external_gcode_file")
            )
            capture: tuple[int, str] | None = None
            if (
                job.source == "external"
                and capture_path
                and print_stats.get("_capture_available") is True
                and job.artifact_evidence in ("metadata_only", "capture_failed")
                and (
                    job.artifact_evidence != "capture_failed"
                    or print_stats.get("external_artifact_path")
                )
            ):
                job.artifact_evidence = "capture_pending"
                job.artifact_capture_error = None
                job.artifact_capture_error_code = None
                job.artifact_capture_error_message = None
                changed = True
                assert job.id is not None
                capture = (job.id, capture_path)
            if new_state != job.state:
                if new_state == PrintJobState.FAILED:
                    category = failure_categories.from_provider(
                        printer.provider if printer is not None else None, print_stats
                    )
                    failure_categories.set_failure_category(session, job.id, category)
                elif job.state == PrintJobState.FAILED:
                    failure_categories.clear_failure_category(session, job.id)
                job.state = new_state
                changed = True
            if (
                job.production_rates is not None
                and new_state in (PrintJobState.FAILED, PrintJobState.CANCELLED)
                and not 0 < progress < 1
            ):
                progress = job.progress
            if abs(progress - job.progress) > 1e-3:
                job.progress = progress
                changed = True
            if (
                new_state in (PrintJobState.PRINTING, PrintJobState.PAUSED)
                and job.started_at is None
            ):
                job.started_at = utcnow()
                changed = True
            just_finished = False
            if (
                new_state
                in (
                    PrintJobState.COMPLETED,
                    PrintJobState.CANCELLED,
                    PrintJobState.FAILED,
                )
                and job.finished_at is None
            ):
                job.finished_at = utcnow()
                changed = True
                just_finished = True
                if (
                    new_state is PrintJobState.FAILED
                    and job.dispatch_claimed_at is not None
                ):
                    job.retryable = True
            if just_finished or (
                job.production_rates is not None
                and (pending_start is None or job.provider_started_at is not None)
            ):
                changed |= _capture_job_measurements(
                    session,
                    job,
                    print_stats,
                    preserve_started_measurements=job.production_rates is not None,
                )
            staged_consumption = None
            if just_finished:
                dispatch_leases.release(session, job.id)
                if new_state == PrintJobState.COMPLETED and printer is not None:
                    staged_consumption = spool_consumption.stage_completion(
                        session, job, printer, usage_start, observed=observed
                    )
                production_costing.finish_job_cost(job)
                if (
                    job.id is not None
                    and job.plate_index is not None
                    and isinstance(rfid := print_stats.get("_bambu_rfid"), dict)
                ):
                    feed_assignments.record_usage(session, job.id, rfid)
                if new_state == PrintJobState.COMPLETED:
                    (
                        job.filament_g_effective,
                        job.cost,
                    ) = print_results.resolve_completion_cost(session, job)
                    printer = session.get(Printer, printer_id)
                    if (
                        job.source == "vault"
                        and printer is not None
                        and printer.operator_release_required
                    ):
                        job.operator_gate_state = OperatorGateState.PENDING
            if changed and not just_finished and job.state != PrintJobState.UPLOADING:
                dispatch_leases.release(session, job.id)
            if changed:
                job.updated_at = utcnow()
                if new_state == PrintJobState.FAILED:
                    job.error = _reported_text(print_stats.get("message"))
                session.add(job)
                production_attempts.record(
                    session,
                    job,
                    observed=True,
                    end_observed=just_finished,
                    terminal_usage=just_finished,
                    receipt_id=(
                        staged_consumption.receipt_id if staged_consumption else None
                    ),
                )
                if just_finished and printer is not None:
                    history_sync.request(session, printer)
                if just_finished:
                    event_type = _TERMINAL_EVENT.get(new_state)
                    if event_type is not None:
                        notifications.enqueue_for_event(
                            session,
                            event_type,
                            printer_id=printer_id,
                            job=job,
                        )
                if (
                    just_finished
                    and new_state != PrintJobState.COMPLETED
                    and printer is not None
                    and printer.provider is PrinterProvider.MOONRAKER
                ):
                    assert job.id is not None
                    spool_consumption.discard_start(session, job.id)
                session.commit()
                if just_finished:
                    nudge_projection()
            elif restored_pending:
                session.commit()

            if (
                just_finished
                and new_state == PrintJobState.COMPLETED
                and job.source == "vault"
                and auto_mark_known_good_enabled(session)
            ):
                print_results.mark_known_good_if_eligible(session, job.file_id)

            live_job_id = (
                job.id
                if new_state in (PrintJobState.PRINTING, PrintJobState.PAUSED)
                else None
            )
            return _ReconciledJob(
                active_job_id=live_job_id,
                capture=capture,
                consumption=staged_consumption.dispatch if staged_consumption else None,
                pending_start=pending_start,
            )

    async def _capture_external_artifact(
        self, printer_id: int, job_id: int, remote_path: str, client: Any
    ) -> None:
        """Best-effort Bambu cache recovery, outside the MQTT callback thread."""

        max_mb = settings.bambu_external_capture_max_mb
        if max_mb <= 0:
            await asyncio.to_thread(
                self._mark_capture_failed,
                job_id,
                "external_artifact_capture_disabled",
                "External artifact capture is disabled by configuration.",
            )
            return
        try:
            from app.modules.storage.capacity import CapacityManager, CapacityResource
            from app.modules.storage.capacity_estimates import vault_allocation

            maximum = max_mb * 1024 * 1024
            resources = [
                CapacityResource.for_path(
                    settings.staging_dir,
                    maximum,
                    role="printer capture staging",
                ),
                vault_allocation(maximum, role="printer capture publication"),
            ]
            with CapacityManager(self._session_factory).hold(
                f"printer-capture:{job_id}", resources
            ):
                with tempfile.TemporaryDirectory(
                    prefix="printstash-bambu-", dir=settings.staging_dir
                ) as tmp:
                    leaf = (
                        Path(unquote(urlparse(remote_path).path)).name or "external.3mf"
                    )
                    staged = Path(tmp) / leaf
                    await client.download_artifact(
                        remote_path, staged, max_bytes=maximum
                    )
                    await asyncio.to_thread(
                        self._persist_external_artifact, job_id, staged, leaf
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - metadata-only is a valid outcome
            detail = getattr(exc, "action_code", None) or getattr(
                exc, "code", "artifact_capture_failed"
            )
            message = str(exc) or detail
            logger.info(
                "external artifact capture unavailable for printer=%s job=%s: %s",
                printer_id,
                job_id,
                detail,
            )
            await asyncio.to_thread(self._mark_capture_failed, job_id, detail, message)

    def _persist_external_artifact(
        self, job_id: int, staged: Path, filename: str
    ) -> None:
        lowered = filename.lower()
        file_type = FileType.THREE_MF if lowered.endswith(".3mf") else FileType.GCODE
        blob_hash = sha256_file(staged)
        with self._session_factory.session() as session:
            job = session.get(PrintJob, job_id)
            if job is None or job.source != "external":
                return
            display = (
                job.external_display_name or Path(filename).stem or "External print"
            )
            model, _created = ingestion.resolve_or_create_model(
                session,
                dedup_hash=blob_hash,
                model_name=display,
            )
            file_row = ingestion.persist_artifact(
                session,
                ingestion.ArtifactCommand(
                    model=model,
                    staged_path=staged,
                    original_filename=filename,
                    file_type=file_type,
                    blob_hash=blob_hash,
                    ingestion_key=f"bambu-job-{job_id}",
                ),
                session_factory=self._session_factory,
            )
            begin_write(session, immediate=True)
            job = production_attempts.lock_job(session, job_id)
            if job is None:
                return
            assert file_row.id is not None
            job.file_id = file_row.id
            job.model_id = file_row.model_id
            job.artifact_evidence = (
                "project_archived"
                if file_type == FileType.THREE_MF
                else "gcode_archived"
            )
            job.artifact_capture_error = None
            job.artifact_capture_error_code = None
            job.artifact_capture_error_message = None
            job.updated_at = utcnow()
            session.add(job)
            production_attempts.record(session, job)
            session.commit()

    def _mark_capture_failed(
        self, job_id: int, error: str, message: str | None = None
    ) -> None:
        with self._session_factory.session() as session:
            job = session.get(PrintJob, job_id)
            if job is None or job.artifact_evidence not in (
                "capture_pending",
                "capture_failed",
            ):
                return
            job.artifact_evidence = "capture_failed"
            job.artifact_capture_error = error[:1024]
            job.artifact_capture_error_code = error[:128]
            job.artifact_capture_error_message = (message or error)[:1024]
            job.updated_at = utcnow()
            session.add(job)
            session.commit()
