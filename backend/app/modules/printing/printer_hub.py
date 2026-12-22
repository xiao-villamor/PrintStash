"""Manage provider connections and reconcile each frame before publication.

A subscription holds a per-printer lease. Provider deltas merge locally for
the lifetime of that connection. HTTP and socket replays read committed
observations, independent of which process received the provider frame.
"""

from __future__ import annotations

import asyncio
import math
import threading
import time
from concurrent.futures import Future
from copy import deepcopy
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from datetime import datetime, timedelta
from functools import partial
from typing import Any, Callable, Dict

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
    JobKind,
    MaterialSource,
    NotificationEventType,
    OperatorGateState,
    Printer,
    PrinterProvider,
    PrinterStatus,
    PrintJob,
    PrintJobState,
)
from app.db.scopes import live
from app.db.session import SessionFactory, get_session_factory
from app.db.transactions import begin_write
from app.modules.administration.runtime_config import auto_mark_known_good_enabled
from app.modules.analytics.jobs import nudge_projection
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
from app.modules.printing.external_artifacts import capture_external_artifact
from app.modules.printing.jobs import wake_dispatch_after_commit
from app.modules.printing.material_reports import record_material_report
from app.modules.printing.printer_provider import (
    PrinterProviderClient,
    ProviderError,
)
from app.modules.printing.printer_reports import (
    BAMBU_ID_FIELDS,
    LIVE_RUN_KEYS,
    MOONRAKER_MEASUREMENTS,
    NO_ACTIVE_JOB_STATES,
    TERMINAL_REPORT_STATES,
    ReportedRun,
    bambu_identity,
    derive_printer_status,
    live_number,
    live_run_key,
    reported_float,
    reported_int,
    reported_text,
    reset_moonraker_measurements,
)
from app.runtime.maintenance import (
    begin_mutating_operation,
    end_mutating_operation,
)
from app.runtime.realtime import InProcessBus, MessageSink, RealtimeBus

from . import observations
from .observations import LivePrintObservation
from .unattributed import ensure_unattributed_artifact

logger = get_logger(__name__)


_TERMINAL_EVENT: Dict[PrintJobState, NotificationEventType] = {
    PrintJobState.COMPLETED: NotificationEventType.PRINT_COMPLETED,
    PrintJobState.FAILED: NotificationEventType.PRINT_FAILED,
    PrintJobState.CANCELLED: NotificationEventType.PRINT_CANCELLED,
}

_OBSERVED_ACTIVE_JOB_STATES = (PrintJobState.PRINTING, PrintJobState.PAUSED)


_STATUS_WRITE_INTERVAL_S = 30.0
_JOB_PROGRESS_WRITE_INTERVAL_S = 5.0
_JOB_SYNC_BREAKER_THRESHOLD = 3
_JOB_SYNC_BREAKER_MAX_DELAY_S = 300.0


def _capture_job_measurements(
    session: Session,
    job: PrintJob,
    print_stats: Dict[str, Any],
    *,
    preserve_started_measurements: bool,
) -> bool:
    duration = reported_float(print_stats.get("total_duration"))
    if duration is None:
        duration = reported_float(print_stats.get("print_duration"))
    sample = print_stats.get("filament_used")
    used_mm = reported_float(sample) if not isinstance(sample, bool) else None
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


def _requires_moonraker_admission(job: PrintJob) -> bool:
    return job.spool_selection_target is not None


def _can_match_moonraker_job(
    session: Session,
    job: PrintJob,
    ms_state: str,
    reported: ReportedRun,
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
        if ms_state in TERMINAL_REPORT_STATES:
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
    session: Session, job: PrintJob, reported: ReportedRun, now: datetime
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
    job: PrintJob, reported: ReportedRun, now: datetime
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
    return candidate.source == "vault" or not bambu_identity(candidate)


def _bambu_project_task_transition(
    incoming: dict[str, str],
    candidate: PrintJob,
    filename: str,
    ms_state: str,
) -> bool:
    """Allow only an active project-only to task-only filename hand-off."""

    candidate_identity = bambu_identity(candidate)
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
                for field in (*MOONRAKER_MEASUREMENTS, "run_id", "run_started_at"):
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
        previous_key = live_run_key(snap.get("print_stats", {}))
        changes = {
            name: fields for name, fields in status.items() if isinstance(fields, dict)
        }
        if provider is PrinterProvider.MOONRAKER and "print_stats" in changes:
            reset_moonraker_measurements(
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
        ms_state, vault_status = derive_printer_status(snap)
        progress = float(snap.get("virtual_sdcard", {}).get("progress") or 0.0)
        filename = print_stats.get("filename") or None
        active = (
            vault_status in (PrinterStatus.PRINTING, PrinterStatus.PAUSED)
            and snap.get("webhooks", {}).get("state") != "shutdown"
        )
        if not active or not filename or previous_key != live_run_key(print_stats):
            self._clear_live_print(printer_id)
        previous = self.live_print_observations.get(printer_id)
        reported_stats = changes.get("print_stats", {})
        fresh_identity = any(reported_stats.get(key) for key in LIVE_RUN_KEYS)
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
                        record_material_report,
                        self._session_factory,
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
                    ms_state in TERMINAL_REPORT_STATES
                    and window.identity is not None
                    and not window.invalidated
                ):
                    sync_print_stats["_moonraker_pending_terminal"] = True
        if window is not None and ms_state == "complete":
            sample = reported_stats.get("filament_used")
            terminal = ReportedRun.from_print_stats(reported_stats)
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
            report = ReportedRun.from_print_stats(reported_stats)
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
                    capture_external_artifact(
                        self._session_factory, printer_id, job_id, remote_path, client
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
            *NO_ACTIVE_JOB_STATES,
            *TERMINAL_REPORT_STATES,
        ):
            window = _SpoolUsageWindow(connection, state, filename, fresh_start=True)
            self._spool_usage_windows[printer_id] = window
        elif (not active and state not in TERMINAL_REPORT_STATES) or (
            window.filename is not None and filename != window.filename
        ):
            window = _SpoolUsageWindow(connection, state)
            self._spool_usage_windows[printer_id] = window
            return window, False

        window.state = state
        if window.filename is None or window.invalidated:
            return window, False
        report = ReportedRun.from_print_stats(fields)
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
            measured = reported_float(sample) if type(sample) in (int, float) else None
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
                reported_float(duration) if type(duration) in (int, float) else None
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
            progress = live_number(progress_fields["progress"], 1)
        if status is PrinterStatus.PRINTING and "remaining_minutes" in print_fields:
            max_delta = datetime.max.replace(tzinfo=received_at.tzinfo) - received_at
            minutes = live_number(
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
                record_material_report,
                self._session_factory,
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
            *NO_ACTIVE_JOB_STATES,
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
            or bambu_identity(print_stats)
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
            if ms_state in NO_ACTIVE_JOB_STATES:
                if _stage_disappeared_jobs(session, printer_id):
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
                    if (text := reported_text(value)) not in (None, "0")
                ),
                None,
            )
            cached = self._active_job_cache.get(printer_id)
            incoming_identity = bambu_identity(print_stats)
            reported_run = ReportedRun.from_print_stats(print_stats)
            run = (
                ReportedRun(None, reported_run.started_at)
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
                                    incoming_identity, bambu_identity(cached_job)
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
                    candidate_identity = bambu_identity(candidate)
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
                            and not bambu_identity(row)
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
                        and not bambu_identity(row)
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
                            if ms_state in TERMINAL_REPORT_STATES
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
                "external_display_name": reported_text(
                    print_stats.get("external_display_name")
                ),
                "external_task_id": reported_text(print_stats.get("external_task_id")),
                "external_subtask_id": reported_text(
                    print_stats.get("external_subtask_id")
                ),
                "external_project_id": reported_text(
                    print_stats.get("external_project_id")
                ),
                "external_profile_id": reported_text(
                    print_stats.get("external_profile_id")
                ),
                "external_gcode_file": reported_text(
                    print_stats.get("external_gcode_file")
                ),
                "external_plate_index": reported_int(
                    print_stats.get("external_plate_index")
                ),
                "external_current_layer": reported_int(
                    print_stats.get("external_current_layer")
                ),
                "external_total_layers": reported_int(
                    print_stats.get("external_total_layers")
                ),
                "external_nozzle_diameter": reported_float(
                    print_stats.get("external_nozzle_diameter")
                ),
            }
            for field_name, value in reported_fields.items():
                if value is None:
                    continue
                current = getattr(job, field_name)
                if field_name in BAMBU_ID_FIELDS:
                    current_text = reported_text(current)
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
            capture_path = reported_text(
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
                    job.error = reported_text(print_stats.get("message"))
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
