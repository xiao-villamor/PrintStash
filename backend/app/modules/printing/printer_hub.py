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
from collections.abc import Mapping
from concurrent.futures import Future
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import partial
from typing import Any, Callable, Dict

from printstash_core.printers import ArtifactCaptureClient
from printstash_core.printers.material_stations import (
    STATION_STATUS_KEY,
    NoStation,
    StationReport,
    StationSlots,
    StationUnread,
)
from printstash_core.printers.moonraker_runs import RUN_FIELDS
from sqlmodel import select

from app.core.config import settings
from app.core.logging import get_logger
from app.core.time import ensure_utc, utcnow
from app.core.topology import shared_runtime, try_lease
from app.core.worker_context import finish_in_thread
from app.db.models import (
    JobKind,
    NotificationEventType,
    Printer,
    PrinterProvider,
    PrinterStatus,
)
from app.db.models.types import MONITORING_PROVIDERS
from app.db.scopes import live
from app.db.session import SessionFactory
from app.modules.notifications import notifications
from app.modules.printing import (
    dispatch_leases,
    finish_photos,
    history_sync,
    history_wait,
    prusalink_endings,
    spool_consumption,
)
from app.modules.printing.energy import idle
from app.modules.printing.energy.attribution import Interval
from app.modules.printing.external_artifacts import capture_external_artifact
from app.modules.printing.material_reports import (
    record_material_report,
    record_station_report,
)
from app.modules.printing.message_log import LoggedMessage, MessageLog, secrets_of
from app.modules.printing.printer_provider import (
    PrinterProviderClient,
    ProviderError,
    status_from_reply,
)
from app.modules.printing.printer_reports import (
    BAMBU_ID_FIELDS,
    LIVE_RUN_KEYS,
    MOONRAKER_MEASUREMENTS,
    NO_ACTIVE_JOB_STATES,
    PRINT_COUNTER_FIELDS,
    TERMINAL_REPORT_STATES,
    derive_printer_status,
    live_number,
    live_run_key,
    names_job_state,
    reset_moonraker_measurements,
    reset_prusalink_estimate,
)
from app.modules.printing.run_reconciliation import (
    ReconciledJob,
    RunMemory,
    SyncWrite,
    reconcile_run,
)
from app.modules.printing.spool_usage_windows import (
    SpoolUsageWatch,
    SpoolUsageWindow,
    UsageEvidence,
    unwatched_completion_evidence,
)
from app.runtime.maintenance import begin_mutating_operation, end_mutating_operation
from app.runtime.realtime import MessageSink, RealtimeBus

from . import observations
from .observations import LivePrintObservation

logger = get_logger(__name__)


_RUN_NAMES = (*BAMBU_ID_FIELDS, "external_display_name")
_STATUS_WRITE_INTERVAL_S = 30.0
_JOB_PROGRESS_WRITE_INTERVAL_S = 5.0
_JOB_SYNC_BREAKER_THRESHOLD = 3
_JOB_SYNC_BREAKER_MAX_DELAY_S = 300.0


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


def _merge_frame(
    snapshot: dict[str, dict[str, object]],
    status: Mapping[str, object],
    provider: PrinterProvider | None,
) -> dict[str, dict[str, object]]:
    """Merge a partial frame into the snapshot and return what it carried."""
    changes = {
        name: fields for name, fields in status.items() if isinstance(fields, dict)
    }
    if provider in MONITORING_PROVIDERS and "print_stats" in changes:
        for name, previous_fields in snapshot.items():
            if name != "toolhead" and not name.startswith("temperature_sensor "):
                continue
            missing = {
                field: None
                for field, value in previous_fields.items()
                if value is not None and field not in changes.get(name, {})
            }
            if missing:
                changes[name] = {**missing, **changes.get(name, {})}
    if provider is PrinterProvider.MOONRAKER and "print_stats" in changes:
        reset_moonraker_measurements(
            snapshot.setdefault("print_stats", {}), changes["print_stats"]
        )
    if provider is PrinterProvider.PRUSALINK and "print_stats" in changes:
        reset_prusalink_estimate(
            snapshot.setdefault("print_stats", {}), changes["print_stats"]
        )
    if provider is PrinterProvider.BAMBU_LAN and "print_stats" in changes:
        previous = snapshot.get("print_stats", {})
        incoming = changes["print_stats"]
        display_update = (
            previous.get("external_gcode_file")
            and not incoming.get("external_gcode_file")
            and incoming.get("filename") is not None
            and incoming["filename"] == incoming.get("external_display_name")
        )
        started = (
            incoming.get("state") in ("printing", "paused")
            and previous.get("state") in NO_ACTIVE_JOB_STATES | TERMINAL_REPORT_STATES
        )
        changed = any(
            key in incoming
            and previous.get(key) is not None
            and incoming[key] != previous[key]
            and not (key in BAMBU_ID_FIELDS and str(previous[key]) == "0")
            for key in LIVE_RUN_KEYS
            if key != "filename" or not display_update
        )
        if display_update and not (started or changed):
            changes["print_stats"] = {
                key: value for key, value in incoming.items() if key != "filename"
            }
        if started or changed:
            cleared = (
                *PRINT_COUNTER_FIELDS,
                "external_nozzle_diameter",
                "remaining_minutes",
                "run_first_seen_over",
                "run_first_layer",
                *(_RUN_NAMES if started else ()),
            )
            if "speed_factor" in snapshot.get("gcode_move", {}):
                changes["gcode_move"] = {
                    "speed_factor": None,
                    **changes.get("gcode_move", {}),
                }
            changes["print_stats"] = {
                **{field: None for field in cleared if field in previous},
                **incoming,
            }
            changes["virtual_sdcard"] = {
                "progress": None,
                **changes.get("virtual_sdcard", {}),
            }
    for name, fields in changes.items():
        snapshot.setdefault(name, {}).update(fields)
    return changes


def _reconciliation_facts(
    snap: Mapping[str, dict[str, object]],
    status: Mapping[str, object],
    client: PrinterProviderClient | None,
    provider: PrinterProvider | None,
) -> dict[str, object]:
    """Copy the merged print fields and add only what this process vouches for."""
    facts = dict(snap.get("print_stats", {}))
    for key in (
        "_moonraker_pending_start",
        "_moonraker_pending_invalidated",
        "_moonraker_pending_terminal",
        "_moonraker_resume_active",
        "_moonraker_rested_at",
        "_moonraker_began_by",
    ):
        facts.pop(key, None)
    facts["_file_size"] = snap.get("virtual_sdcard", {}).get("file_size")
    if (
        client is not None
        and isinstance(client, ArtifactCaptureClient)
        and settings.bambu_external_capture_max_mb > 0
    ):
        facts["_capture_available"] = True
    if isinstance(rfid := status.get("bambu_rfid"), dict):
        facts["_bambu_rfid"] = rfid
    if provider is PrinterProvider.ELEGOO_CENTAURI and facts.get("state") == "error":
        facts["_error_without_job"] = True
    return facts


def _add_provisional_start(
    facts: dict[str, object], window: SpoolUsageWindow, state: str, *, resumed: bool
) -> None:
    """Tell reconciliation which command this connection already tied to the run."""
    facts["_moonraker_rested_at"] = window.rested_at
    facts["_moonraker_began_by"] = window.began_by
    if resumed and not window.invalidated:
        facts["_moonraker_resume_active"] = True
    if window.pending_start is None:
        return
    facts["_moonraker_pending_start"] = window.pending_start
    facts["_moonraker_pending_invalidated"] = window.invalidated
    if (
        state in TERMINAL_REPORT_STATES
        and window.identity is not None
        and not window.invalidated
    ):
        facts["_moonraker_pending_terminal"] = True


def _completion_usage(
    facts: dict[str, object],
    window: SpoolUsageWindow | None,
    filename: str | None,
    reported_stats: dict[str, object],
) -> UsageEvidence:
    """What a completed print used, by its watched window or by its last report."""
    if window is None:
        return unwatched_completion_evidence(filename, reported_stats)
    usage = window.completion_evidence(reported_stats)
    if usage.observed is not None:
        facts["filament_used"] = usage.observed.used_mm
    return usage


def _start_is_recent(window: SpoolUsageWindow, received_at: datetime) -> bool:
    return window.pending_start is None or (
        ensure_utc(received_at) - ensure_utc(window.pending_start[1])
        <= dispatch_leases.START_OBSERVATION_MAX_AGE
    )


def _answered(status: PrinterStatus, error: str | None) -> bool:
    """Whether a status came from the printer, not from a failed attempt to reach it."""
    match status:
        case PrinterStatus.READY | PrinterStatus.PRINTING | PrinterStatus.PAUSED:
            return True
        case PrinterStatus.ERROR:
            return error is None
        case PrinterStatus.OFFLINE | PrinterStatus.UNKNOWN:
            return False


class PrinterHub:
    def __init__(
        self,
        bus: RealtimeBus,
        *,
        session_factory: SessionFactory,
        provider_builder: Callable[[Printer], PrinterProviderClient],
    ) -> None:
        if bus is None:
            raise TypeError("bus is required")
        if session_factory is None:
            raise TypeError("session_factory is required")
        if not callable(provider_builder):
            raise TypeError("provider_builder must be callable")
        self.bus = bus
        self._session_factory = session_factory
        self._provider_builder = provider_builder
        self.snapshots: dict[int, dict[str, dict[str, Any]]] = {}
        self.live_print_observations: dict[int, LivePrintObservation] = {}
        self._live_runs: dict[int, _LiveRun] = {}
        self._status_connections: dict[int, object] = {}
        self._station_reports: dict[int, tuple[object, StationReport]] = {}
        self._status_frame = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._refresh: Future[None] | None = None
        self._subscriptions: dict[int, tuple[int, str]] = {}
        self._usage = SpoolUsageWatch(self._session_factory, self._is_connected)
        self._runs = RunMemory()
        self._unsettled_idle: set[int] = set()
        self._last_seen_running: dict[int, datetime] = {}
        self._unsettled_gaps: dict[int, prusalink_endings.FirstReport] = {}
        self.tasks: Dict[int, asyncio.Task] = {}
        self.stop_events: Dict[int, asyncio.Event] = {}
        self._ending: dict[int, asyncio.Task] = {}
        self._lock = asyncio.Lock()
        self._reconciling = asyncio.Lock()
        self._last_status_write: Dict[int, tuple[PrinterStatus, str | None, float]] = {}
        self._job_sync_breakers: Dict[int, tuple[int, float]] = {}
        self._job_sync_db_locks: Dict[int, threading.Lock] = {}
        self._capture_tasks: Dict[tuple[int, int], asyncio.Task] = {}
        self._history_requested: set[int] = set()
        self._message_logs: dict[int, MessageLog] = {}

    @staticmethod
    def _channel(printer_id: int) -> str:
        return f"printer:{printer_id}"

    async def attach(self, printer_id: int, ws: MessageSink) -> None:
        await self.bus.subscribe(self._channel(printer_id), ws)
        latest = await asyncio.to_thread(self._initial_snapshot, printer_id)
        if latest is not None:
            snap, observed_at = latest
            age = max(0.0, (utcnow() - ensure_utc(observed_at)).total_seconds())
            try:
                await ws(
                    {
                        "type": "snapshot",
                        "printer_id": printer_id,
                        "data": snap,
                        "age_s": round(age, 1),
                    }
                )
            except Exception:  # noqa: BLE001 — best-effort initial send; drop on failure
                pass

    def last_pause_asked(self, printer_id: int) -> float | None:
        """When a person pressed the pause that no report has shown yet."""
        return self._runs.pauses_asked.get(printer_id)

    def restore_pause(self, printer_id: int, asked: float | None) -> None:
        """The newest press never left, so what was pressed before still counts."""
        if asked is None:
            self.forget_pause(printer_id)
        else:
            self._runs.pauses_asked[printer_id] = asked

    def pause_asked(self, printer_id: int) -> None:
        """A person pauses this print now, so the pause is no news to anybody."""
        self._runs.pauses_asked[printer_id] = time.monotonic()

    def forget_pause(self, printer_id: int) -> None:
        """That pause was refused or is over, so the next one is news again."""
        self._runs.pauses_asked.pop(printer_id, None)

    def messages(self, printer_id: int) -> list[LoggedMessage] | None:
        """What this process heard, or None when another one listens."""
        log = self._message_logs.get(printer_id)
        return None if log is None else log.entries()

    def _initial_snapshot(self, printer_id: int) -> tuple[dict, datetime] | None:
        connected = (
            printer_id in self._status_connections and printer_id in self.snapshots
        )
        with self._session_factory.scoped_session() as session:
            return observations.latest(session, printer_id, connected=connected)

    async def detach(self, printer_id: int, ws: MessageSink) -> None:
        await self.bus.unsubscribe(self._channel(printer_id), ws)

    async def _broadcast(self, printer_id: int, payload: dict[str, object]) -> None:
        await self.bus.publish(self._channel(printer_id), payload)

    async def add_printer(self, printer_id: int) -> None:
        await self._wait_for_end(printer_id)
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
            if task is not None and task.done():
                self._ended(printer_id, task)
            elif task is not None:
                self._ending[printer_id] = task
                task.add_done_callback(partial(self._ended, printer_id))
            self._subscriptions.pop(printer_id, None)
            self._status_connections.pop(printer_id, None)
            self._usage.forget(printer_id)
            self._station_reports.pop(printer_id, None)
            self.snapshots.pop(printer_id, None)
            self._clear_live_print(printer_id)
            self._last_status_write.pop(printer_id, None)
            self._job_sync_breakers.pop(printer_id, None)
            self._runs.last_writes.pop(printer_id, None)
            self._unsettled_idle.discard(printer_id)
            self._last_seen_running.pop(printer_id, None)
            self._unsettled_gaps.pop(printer_id, None)
            self._history_requested.discard(printer_id)
            self._message_logs.pop(printer_id, None)
            capture_tasks = [
                self._capture_tasks.pop(key)
                for key in list(self._capture_tasks)
                if key[0] == printer_id
            ]
        if stop:
            stop.set()
        if task:
            task.cancel()
        for capture_task in capture_tasks:
            capture_task.cancel()
        await self._wait_for_end(printer_id)
        if capture_tasks:
            await asyncio.gather(*capture_tasks, return_exceptions=True)

    def _ended(self, printer_id: int, task: asyncio.Task) -> None:
        self._ending.pop(printer_id, None)
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error(
                "printer hub: worker exit error for %s", printer_id, exc_info=error
            )

    async def _wait_for_end(self, printer_id: int) -> None:
        """Wait for the last write of a connection that somebody is closing."""
        if (ending := self._ending.get(printer_id)) is not None:
            await asyncio.wait({ending})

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

        async with self._reconciling:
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
        """Return when no connection is left and none is writing any more.

        They all end at once, because a stuck database holds each of them back.
        """
        self._loop = None
        if self._refresh is not None:
            self._refresh.cancel()
        async with self._reconciling:
            await asyncio.gather(
                *(self.remove_printer(pid) for pid in {*self.tasks, *self._ending})
            )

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
                log = self._message_logs.setdefault(printer_id, MessageLog())
                log.protect(secrets_of(printer))
                try:
                    client = self._provider_builder(printer)
                except ProviderError as exc:
                    log.problem(exc)
                    self._clear_live_print(printer_id)
                    self._runs.last_writes.pop(printer_id, None)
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
                for field in (*MOONRAKER_MEASUREMENTS, *RUN_FIELDS):
                    previous_stats.pop(field, None)
            hears_messages = log.listen_to(client)
            connection = object()
            self._status_connections[printer_id] = connection

            idle_session = idle.IdleSession(provider)

            async def on_status(
                status: Mapping[str, object],
                provider_client: PrinterProviderClient = client,
                evidence: idle.IdleSession = idle_session,
                source: object = connection,
                source_provider: PrinterProvider = provider,
                source_version: int = printer_version,
                source_epoch: str = printer_epoch,
                messages: MessageLog = log,
                logged: bool = hears_messages,
            ) -> None:
                if not logged:
                    messages.status(status)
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
                initial_status = status_from_reply(await client.query_status())
                if initial_status is None:
                    raise ProviderError(
                        "provider_invalid_response", code="provider_invalid_response"
                    )
                await self._wait_for_history(printer_id)
                if initial_status:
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
                log.problem(exc)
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
                if isinstance(exc, (ProviderError, OSError)):
                    logger.warning(
                        "printer worker[%s] subscribe lost: %s", printer_id, exc
                    )
                else:
                    logger.exception(
                        "printer worker[%s] subscribe crash: %s", printer_id, exc
                    )
                log.problem(exc)
                await self._provider_offline(printer_id, str(exc))
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(reconnect_delay * 2, 30.0)
            finally:
                if self._status_connections.get(printer_id) is connection:
                    self._status_connections.pop(printer_id)
                    self._usage.forget(printer_id)
                    if not keep_live_run:
                        self._clear_live_print(printer_id)
                        self._runs.last_writes.pop(printer_id, None)

    async def _wait_for_history(self, printer_id: int) -> None:
        """Keep the queue off the bed before the status can say ready.

        The read itself is requested once the live run is known, so that both
        do not record the same print.
        """
        if printer_id in self._history_requested or not begin_mutating_operation():
            return
        try:
            await finish_in_thread(
                history_wait.mark_unread, self._session_factory, printer_id
            )
        finally:
            end_mutating_operation()

    async def _request_history_after_connect(self, printer_id: int) -> None:
        """Ask for a history read once per connection.

        Runs the printer finished while it was unreachable, or while
        PrintStash was stopped, are only in its own history now.
        """
        if printer_id in self._history_requested or not begin_mutating_operation():
            return
        try:
            await finish_in_thread(
                history_sync.request_for, self._session_factory, printer_id
            )
            self._history_requested.add(printer_id)
        except Exception:
            logger.exception(
                "printer hub: history sync request failed for %s", printer_id
            )
        finally:
            end_mutating_operation()

    async def _provider_offline(self, printer_id: int, error: str) -> None:
        self._status_connections.pop(printer_id, None)
        self._usage.forget(printer_id)
        self._station_reports.pop(printer_id, None)
        self._history_requested.discard(printer_id)
        self.snapshots.pop(printer_id, None)
        self._clear_live_print(printer_id)
        self._runs.last_writes.pop(printer_id, None)
        self._unsettled_idle.discard(printer_id)
        await self._mark_status(printer_id, PrinterStatus.OFFLINE, error=error)
        if begin_mutating_operation():
            try:
                await finish_in_thread(self._forget_snapshot, printer_id)
            except Exception:
                logger.exception(
                    "printer hub: failed to forget the snapshot of %s", printer_id
                )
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

    async def _publish_snapshot(
        self,
        printer_id: int,
        snap: dict[str, dict[str, object]],
        changes: dict[str, dict[str, object]],
        received_at: datetime,
        printer_version: int | None,
        printer_epoch: str | None,
    ) -> None:
        if begin_mutating_operation():
            try:
                await finish_in_thread(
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

    def _read_prusalink_run(
        self,
        printer_id: int,
        state: str,
        facts: dict[str, object],
        received_at: datetime,
        is_first_report: bool,
        active: bool,
    ) -> str:
        """Add to ``facts`` what tells whose end this is, and return its state.

        A gap stays unsettled until a report about it is written. The end of a watched
        print opens one too, in case that write fails: the printer repeats the end.
        """
        snap = self.snapshots[printer_id]
        if prusalink_endings.has_error_without_job(snap):
            state = "error"
            facts["_error_without_job"] = True
        report = prusalink_endings.FirstReport(
            received_at, self._last_seen_running.get(printer_id)
        )
        if is_first_report:
            self._unsettled_gaps[printer_id] = report
        is_nameless = not snap.get("print_stats", {}).get("filename")
        if not is_nameless or state in NO_ACTIVE_JOB_STATES:
            self._unsettled_gaps.pop(printer_id, None)
        elif (gap := self._unsettled_gaps.get(printer_id)) is not None:
            facts["_first_report"] = gap
        if active:
            self._last_seen_running[printer_id] = received_at
        if is_nameless and state in prusalink_endings.ENDED_STATES:
            observed = self.live_print_observations.get(printer_id)
            if observed is None or observed.job_id is None:
                self._runs.last_writes.pop(printer_id, None)
            else:
                self._unsettled_gaps[printer_id] = report
        return state

    async def _handle_status(
        self,
        printer_id: int,
        status: Mapping[str, object],
        *,
        client: PrinterProviderClient | None = None,
        connection: object | None = None,
        provider: PrinterProvider | None = None,
        idle_session: idle.IdleSession | None = None,
        is_bootstrap: bool = False,
        printer_version: int | None = None,
        printer_epoch: str | None = None,
    ) -> None:
        if connection is not None and not self._is_connected(printer_id, connection):
            return
        self._status_frame += 1
        frame = self._status_frame
        received_at = utcnow()
        if idle_session is not None:
            idle_session.observe(status, time.monotonic(), received_at)
        snap = self.snapshots.setdefault(printer_id, {})
        previous_key = live_run_key(snap.get("print_stats", {}))
        is_first_report = "print_stats" not in snap
        changes = _merge_frame(snap, status, provider)
        print_stats = snap.get("print_stats", {})
        reported_stats = changes.get("print_stats", {})
        facts = _reconciliation_facts(snap, status, client, provider)
        print_stats.pop("external_artifact_path", None)
        ms_state, vault_status = derive_printer_status(snap, provider)
        if ms_state not in NO_ACTIVE_JOB_STATES:
            self._unsettled_idle.discard(printer_id)
        elif names_job_state(changes, snap):
            self._unsettled_idle.add(printer_id)
        progress = float(snap.get("virtual_sdcard", {}).get("progress") or 0.0)
        filename = print_stats.get("filename") or None
        active = (
            vault_status in (PrinterStatus.PRINTING, PrinterStatus.PAUSED)
            and snap.get("webhooks", {}).get("state") != "shutdown"
        )
        run_changed = previous_key != live_run_key(print_stats)
        run_state = ms_state
        if provider is PrinterProvider.PRUSALINK:
            run_state = self._read_prusalink_run(
                printer_id, ms_state, facts, received_at, is_first_report, active
            )
        prusa_result = (
            provider is PrinterProvider.PRUSALINK
            and run_state in prusalink_endings.ENDED_STATES
        )
        if not active or not filename or run_changed:
            self._clear_live_print(printer_id)
        live_run = (
            self._follow_live_run(
                printer_id, vault_status, changes, received_at, provider
            )
            if active and filename
            else None
        )

        await self._sync_materials(printer_id, status, provider, connection)

        window = None
        new_usage_start = False
        if (
            provider is PrinterProvider.MOONRAKER
            and connection is not None
            and reported_stats
            and (not is_bootstrap or ms_state in ("printing", "paused"))
        ):
            window, new_usage_start = self._usage.observe(
                printer_id, connection, ms_state, filename, reported_stats
            )
        mark_status = partial(
            self._mark_status, printer_id, vault_status, idle_session=idle_session
        )
        is_ready = vault_status is PrinterStatus.READY
        if not is_ready:
            await mark_status()
        if window is not None:
            _add_provisional_start(
                facts, window, ms_state, resumed=active and is_bootstrap
            )
        usage = UsageEvidence()
        if (
            provider is PrinterProvider.MOONRAKER
            and connection is not None
            and ms_state == "complete"
        ):
            usage = _completion_usage(facts, window, filename, reported_stats)
        reconcile = self._sync_active_job
        if run_changed and (prusa_result or provider in MONITORING_PROVIDERS):
            if active:
                self._runs.last_writes.pop(printer_id, None)
            else:
                reconcile = partial(reconcile, force_reconcile=True)
        elif usage.observed is not None or new_usage_start:
            reconcile = partial(reconcile, usage=usage, force_reconcile=new_usage_start)
        reconciled = (
            await reconcile(printer_id, run_state, filename, progress, facts)
            if ms_state not in NO_ACTIVE_JOB_STATES
            or printer_id in self._unsettled_idle
            else None
        )
        if is_ready:
            await mark_status()
        if (
            window is not None
            and window.pending_start is None
            and reconciled is not None
            and reconciled.pending_start is not None
        ):
            window.pending_start = reconciled.pending_start
        if reconciled is not None:
            if live_run is not None:
                self._attribute_live_print(
                    printer_id, reconciled.active_job_id, live_run, connection, frame
                )
            self._start_capture(printer_id, reconciled.capture, client)

        if connection is not None and not self._is_connected(printer_id, connection):
            return
        await self._publish_snapshot(
            printer_id, snap, changes, received_at, printer_version, printer_epoch
        )

        if (
            window is not None
            and reconciled is not None
            and self._usage.is_current(printer_id, window)
            and isinstance(client, spool_consumption.Inspector)
        ):
            if (
                new_usage_start
                and _start_is_recent(window, received_at)
                and reconciled.active_job_id is not None
                and printer_version is not None
                and printer_epoch is not None
            ):
                await self._usage.remember_start(
                    printer_id,
                    printer_version,
                    printer_epoch,
                    reconciled.active_job_id,
                    window,
                    client,
                )
            elif reconciled.consumption is not None:
                await self._usage.finish(
                    printer_id, window, reconciled.consumption, client
                )

    def _is_connected(self, printer_id: int, connection: object) -> bool:
        return self._status_connections.get(printer_id) is connection

    def _follow_live_run(
        self,
        printer_id: int,
        status: PrinterStatus,
        changes: dict[str, dict[str, object]],
        received_at: datetime,
        provider: PrinterProvider | None,
    ) -> _LiveRun | None:
        """Record the running print once a frame has named it on this connection."""
        previous = self.live_print_observations.get(printer_id)
        reported_stats = changes.get("print_stats", {})
        if previous is None and not any(
            reported_stats.get(key) for key in LIVE_RUN_KEYS
        ):
            return None
        live_run = self._live_runs.setdefault(printer_id, _LiveRun())
        if provider in {
            PrinterProvider.OCTOPRINT,
            PrinterProvider.FLASHFORGE,
            PrinterProvider.DUET,
            PrinterProvider.ULTIMAKER,
            PrinterProvider.RAISE3D,
        }:
            observed_run = live_run.observe_elapsed(
                reported_stats.get("print_duration"),
                previous.job_id if previous else None,
            )
            if observed_run is not live_run:
                live_run = self._live_runs[printer_id] = observed_run
                previous = None
        self._record_live_print(printer_id, status, previous, changes, received_at)
        return live_run

    def _attribute_live_print(
        self,
        printer_id: int,
        job_id: int | None,
        live_run: _LiveRun,
        connection: object | None,
        frame: int,
    ) -> None:
        """Name the live print's job unless the run moved on while it was matched."""
        if (
            job_id is not None
            and self._live_runs.get(printer_id) is live_run
            and job_id != live_run.excluded_job_id
            and (connection is None or self._is_connected(printer_id, connection))
            and frame > live_run.confirmed_frame
        ):
            observation = self.live_print_observations[printer_id]
            self.live_print_observations[printer_id] = replace(
                observation, job_id=job_id
            )
            live_run.confirmed_frame = frame

    def _start_capture(
        self,
        printer_id: int,
        capture: tuple[int, str] | None,
        client: PrinterProviderClient | None,
    ) -> None:
        if capture is None or not isinstance(client, ArtifactCaptureClient):
            return
        job_id, remote_path = capture
        key = (printer_id, job_id)
        if key in self._capture_tasks:
            return
        task = asyncio.create_task(
            capture_external_artifact(
                self._session_factory, printer_id, job_id, remote_path, client
            ),
            name=f"bambu-capture-{printer_id}-{job_id}",
        )
        self._capture_tasks[key] = task
        task.add_done_callback(lambda _task: self._capture_tasks.pop(key, None))

    async def _sync_materials(
        self,
        printer_id: int,
        status: Mapping[str, object],
        provider: PrinterProvider | None,
        connection: object | None,
    ) -> None:
        slots = status.get("material_slots")
        tools = status.get("material_tools")
        if (
            isinstance(slots, list) or isinstance(tools, list)
        ) and begin_mutating_operation():
            try:
                await finish_in_thread(
                    record_material_report,
                    self._session_factory,
                    printer_id,
                    slots if isinstance(slots, list) else [],
                    tools if isinstance(tools, list) else None,
                    provider=provider,
                )
            except Exception:
                logger.exception(
                    "printer hub: material-state sync failed for %s", printer_id
                )
            finally:
                end_mutating_operation()
        report = status.get(STATION_STATUS_KEY)
        if isinstance(report, (StationSlots, NoStation, StationUnread)):
            await self._sync_station(printer_id, report, provider, connection)

    def _clear_live_print(self, printer_id: int) -> None:
        self.live_print_observations.pop(printer_id, None)
        self._live_runs.pop(printer_id, None)

    def _record_live_print(
        self,
        printer_id: int,
        status: PrinterStatus,
        previous: LivePrintObservation | None,
        frame: dict[str, dict[str, object]],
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

    async def _sync_station(
        self,
        printer_id: int,
        report: StationReport,
        provider: PrinterProvider | None,
        connection: object | None,
    ) -> None:
        reported = self._station_reports.get(printer_id)
        if (
            connection is not None
            and reported is not None
            and reported[0] is connection
            and reported[1] == report
        ):
            return
        if not begin_mutating_operation():
            return
        try:
            await finish_in_thread(
                record_station_report,
                self._session_factory,
                printer_id,
                report,
                provider=provider,
            )
        except Exception:
            logger.exception(
                "printer hub: material-station sync failed for %s", printer_id
            )
        else:
            if connection is not None:
                self._station_reports[printer_id] = (connection, report)
        finally:
            end_mutating_operation()

    async def _mark_status(
        self,
        printer_id: int,
        status: PrinterStatus,
        *,
        error: str | None = None,
        idle_session: idle.IdleSession | None = None,
    ) -> None:
        """Write a status that is new or due; one that failed is due at once."""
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
                await finish_in_thread(
                    self._mark_status_db, printer_id, status, error, interval
                )
            except Exception:
                self._last_status_write.pop(printer_id, None)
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
            if _answered(status, error):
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
        print_stats: dict[str, object],
        *,
        usage: UsageEvidence = UsageEvidence(),
        force_reconcile: bool = False,
    ) -> ReconciledJob | None:
        """Reflect the normalized provider state onto the matching PrintJob row.

        If no matching PrintJob exists and the printer is actively printing
        or paused, a placeholder row with source="external" is created so
        externally-initiated jobs are captured in the vault history.
        """
        if (
            not filename
            and ms_state not in (*NO_ACTIVE_JOB_STATES, "complete", "cancelled")
            and not print_stats.get("_error_without_job")
        ):
            self._runs.last_writes.pop(printer_id, None)
            return None
        now = time.monotonic()
        breaker = self._job_sync_breakers.get(printer_id)
        if breaker is not None and now < breaker[1]:
            return None
        last = self._runs.last_writes.get(printer_id)
        if (
            not force_reconcile
            and last is not None
            and last.filename == (filename or "")
            and last.state == ms_state
            and now - last.written_at < _JOB_PROGRESS_WRITE_INTERVAL_S
            and not self._runs.just_printed_out(printer_id, print_stats)
            and not print_stats.get("external_artifact_path")
        ):
            return None
        if not begin_mutating_operation():
            return None
        self._unsettled_idle.discard(printer_id)
        try:
            writeback = self._sync_active_job_db
            if usage.observed is not None:
                writeback = partial(writeback, usage=usage)
            reconciled = await finish_in_thread(
                writeback, printer_id, ms_state, filename, progress, print_stats
            )
            self._job_sync_breakers.pop(printer_id, None)
            self._unsettled_gaps.pop(printer_id, None)
            self._runs.last_writes[printer_id] = SyncWrite(
                filename or "", ms_state, now, finish_photos.printed_out(print_stats)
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
            if ms_state in NO_ACTIVE_JOB_STATES:
                self._unsettled_idle.add(printer_id)
            logger.exception("printer hub: job sync failed for printer %s", printer_id)
            return None
        finally:
            end_mutating_operation()

    def _sync_active_job_db(
        self,
        printer_id: int,
        ms_state: str,
        filename: str | None,
        progress: float,
        print_stats: dict[str, object],
        *,
        usage: UsageEvidence = UsageEvidence(),
    ) -> ReconciledJob | None:
        lock = self._job_sync_db_locks.setdefault(printer_id, threading.Lock())
        with lock:
            return reconcile_run(
                self._session_factory,
                self._runs,
                printer_id,
                ms_state,
                filename,
                progress,
                print_stats,
                usage,
            )
