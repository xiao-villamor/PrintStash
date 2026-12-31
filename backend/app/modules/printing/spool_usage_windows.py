"""Watch one connection long enough to know what a print really used.

Charging a spool needs proof that this connection saw the run start, that the
run kept one identity and that its counters never went back. A window holds
that evidence for the run a printer reports now. Any contradiction invalidates
it, and an invalidated window never authorizes a charge.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.core.logging import get_logger
from app.core.time import utcnow
from app.core.worker_context import finish_in_thread
from app.db.session import SessionFactory
from app.modules.printing import spool_consumption
from app.modules.printing.printer_reports import (
    NO_ACTIVE_JOB_STATES,
    TERMINAL_REPORT_STATES,
    ReportedRun,
    reported_duration,
    reported_float,
)
from app.runtime.maintenance import begin_mutating_operation, end_mutating_operation

logger = get_logger("app.modules.printing.printer_hub")


@dataclass(frozen=True)
class UsageEvidence:
    """Filament measured for a completed run, and whether its start was watched."""

    measured: spool_consumption.MeasuredRun | None = None
    observed: spool_consumption.ObservedRunMeasurement | None = None


@dataclass
class SpoolUsageWindow:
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
    duration_samples: dict[str, float] = field(default_factory=dict)
    invalidated: bool = False
    rested_at: datetime | None = None
    began_by: datetime | None = None

    def accept(self, fields: dict[str, object], *, active: bool) -> bool:
        """Take one frame of the run and say whether it proves a watched start."""
        if self.filename is None or self.invalidated:
            return False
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
            self.invalidated = True
            return False
        new_start = False
        if self.identity is None:
            for name, attr, value in (
                ("run_id", "reported_run_id", report.run_id),
                ("run_started_at", "reported_started_at", report.started_at),
            ):
                if name in fields:
                    previous = getattr(self, attr)
                    if previous is not None and previous != value:
                        self.invalidated = True
                        return False
                    setattr(self, attr, value)
            if (
                self.reported_run_id is not None
                and self.reported_started_at is not None
            ):
                self.identity = spool_consumption.RunIdentity(
                    self.filename, self.reported_run_id, self.reported_started_at
                )
                new_start = active and self.fresh_start
        elif ("run_id" in fields and report.run_id != self.identity.run_id) or (
            "run_started_at" in fields and report.started_at != self.identity.started_at
        ):
            self.invalidated = True
        if self.identity is not None and not self.invalidated:
            self._sample(fields)
        return new_start and not self.invalidated

    def _sample(self, fields: dict[str, object]) -> None:
        if "filament_used" in fields:
            sample = fields["filament_used"]
            measured = reported_float(sample) if type(sample) in (int, float) else None
            if (
                measured is None
                or not math.isfinite(measured)
                or measured < 0
                or (self.measured_mm is not None and measured < self.measured_mm)
            ):
                self.invalidated = True
            else:
                self.measured_mm = measured
        for duration_field in ("total_duration", "print_duration"):
            if duration_field not in fields:
                continue
            duration = fields[duration_field]
            elapsed = (
                reported_float(duration) if type(duration) in (int, float) else None
            )
            previous = self.duration_samples.get(duration_field)
            if (
                elapsed is None
                or not math.isfinite(elapsed)
                or elapsed < 0
                or (previous is not None and elapsed < previous)
            ):
                self.invalidated = True
            else:
                self.duration_samples[duration_field] = elapsed

    def completion_evidence(self, fields: dict[str, object]) -> UsageEvidence:
        """What the completion report and the samples before it establish."""
        if self.identity is None:
            return UsageEvidence()
        sample = fields.get("filament_used")
        terminal = ReportedRun.from_print_stats(fields)
        if (
            type(sample) in (float, int)
            and sample == 0
            and terminal.run_id == self.identity.run_id
            and terminal.started_at == self.identity.started_at
        ):
            observed = spool_consumption.ObservedRunMeasurement(self.identity, 0)
        elif (
            not self.invalidated
            and self.measured_mm is not None
            and (self.measured_mm > 0 or "filament_used" in fields)
        ):
            observed = spool_consumption.ObservedRunMeasurement(
                self.identity, self.measured_mm
            )
        else:
            return UsageEvidence()
        measured = (
            spool_consumption.MeasuredRun(self.start, observed.used_mm)
            if not self.invalidated and self.start is not None
            else None
        )
        return UsageEvidence(measured, observed)


def unwatched_completion_evidence(
    filename: str | None, fields: dict[str, object]
) -> UsageEvidence:
    """What a completion says by itself when no window followed its run."""
    report = ReportedRun.from_print_stats(fields)
    sample = fields.get("filament_used")
    if (
        filename
        and report.run_id is not None
        and report.started_at is not None
        and (type(sample) is int or type(sample) is float)
        and math.isfinite(sample)
        and sample >= 0
    ):
        identity = spool_consumption.RunIdentity(
            filename, report.run_id, report.started_at
        )
        return UsageEvidence(
            observed=spool_consumption.ObservedRunMeasurement(identity, float(sample))
        )
    return UsageEvidence()


class SpoolUsageWatch:
    """The current window of each printer, valid only while its connection lives."""

    def __init__(
        self,
        session_factory: SessionFactory,
        is_connected: Callable[[int, object], bool],
    ) -> None:
        self._session_factory = session_factory
        self._is_connected = is_connected
        self._windows: dict[int, SpoolUsageWindow] = {}

    def forget(self, printer_id: int) -> None:
        self._windows.pop(printer_id, None)

    def is_current(self, printer_id: int, window: SpoolUsageWindow) -> bool:
        return (
            self._is_connected(printer_id, window.connection)
            and self._windows.get(printer_id) is window
            and not window.invalidated
        )

    def observe(
        self,
        printer_id: int,
        connection: object,
        state: str,
        filename: str | None,
        fields: dict[str, object],
    ) -> tuple[SpoolUsageWindow, bool]:
        previous = self._windows.get(printer_id)
        window, new_start = self._observe(
            printer_id, connection, state, filename, fields
        )
        if "state" in fields and state in (
            *NO_ACTIVE_JOB_STATES,
            *TERMINAL_REPORT_STATES,
        ):
            window.rested_at = utcnow()
        elif previous is not None and previous.connection is connection:
            window.rested_at = previous.rested_at
        elapsed = reported_duration(fields.get("total_duration"))
        if state in ("printing", "paused") and elapsed is not None:
            began = utcnow() - timedelta(seconds=elapsed)
            window.began_by = min(window.began_by or began, began)
        return window, new_start

    def _observe(
        self,
        printer_id: int,
        connection: object,
        state: str,
        filename: str | None,
        fields: dict[str, object],
    ) -> tuple[SpoolUsageWindow, bool]:
        window = self._windows.get(printer_id)
        active = state in ("printing", "paused")
        if window is None or window.connection is not connection:
            window = SpoolUsageWindow(
                connection, state, filename if active or state == "complete" else None
            )
            self._windows[printer_id] = window
        elif state == "printing" and window.state in (
            *NO_ACTIVE_JOB_STATES,
            *TERMINAL_REPORT_STATES,
        ):
            window = SpoolUsageWindow(connection, state, filename, fresh_start=True)
            self._windows[printer_id] = window
        elif (not active and state not in TERMINAL_REPORT_STATES) or (
            window.filename is not None and filename != window.filename
        ):
            window = SpoolUsageWindow(connection, state)
            self._windows[printer_id] = window
            return window, False

        window.state = state
        return window, window.accept(fields, active=active)

    async def remember_start(
        self,
        printer_id: int,
        printer_version: int,
        printer_epoch: str,
        job_id: int,
        window: SpoolUsageWindow,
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
            if target is None or not self.is_current(printer_id, window):
                return
            observation = await spool_consumption.inspect(client)
            if not self.is_current(printer_id, window) or window.state not in (
                "printing",
                "paused",
            ):
                return
            settings_version, spool_id = target
            start = spool_consumption.WatchedStart(
                identity, settings_version, spool_id, observation
            )
            if not begin_mutating_operation():
                return
            try:
                remembered = await finish_in_thread(
                    spool_consumption.remember_start,
                    self._session_factory,
                    printer_id,
                    job_id,
                    start,
                )
            finally:
                end_mutating_operation()
            if remembered and self.is_current(printer_id, window):
                window.start = start
        except Exception:
            logger.warning(
                "Spoolman start observation could not be recorded for printer %s",
                printer_id,
            )

    async def finish(
        self,
        printer_id: int,
        window: SpoolUsageWindow,
        completion: spool_consumption.Completion,
        client: spool_consumption.Inspector,
    ) -> None:
        try:
            observation = await spool_consumption.inspect(client)
            if (
                not self.is_current(printer_id, window)
                or not begin_mutating_operation()
            ):
                return
            try:
                await spool_consumption.dispatch_once(
                    self._session_factory,
                    completion,
                    observation,
                    lambda: self.is_current(printer_id, window),
                )
            finally:
                end_mutating_operation()
        except Exception:
            logger.warning(
                "Spoolman completion observation could not be recorded for receipt %s",
                completion.receipt_id,
            )
