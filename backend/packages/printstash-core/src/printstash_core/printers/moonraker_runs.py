"""Moonraker's job history, translated to provider-neutral runs.

Moonraker records one history job per run (``server.history``). Its
``job_id`` is a SQLite rowid printed as hex and is reused after the newest
entries are deleted, so it identifies a run only together with the run's
start time and file.

Klipper's ``print_stats`` carries no job ID. :class:`RunTracker` pairs the
live status with the history job Moonraker announces in
``notify_history_changed`` and reports the ID only when both describe the
same run: a reprint of the same file must never inherit the previous run's ID
while Moonraker has not yet announced the new one.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import isfinite
from typing import Any

from .history import (
    MAX_RUN_SPOOLS,
    MAX_SPOOL_PROVIDER_LENGTH,
    ProviderRun,
    RunEnergyField,
    RunOutcome,
    RunSpools,
    SliceFacts,
)
from .models import telemetry_counter

# Moonraker's terminal history statuses. ``in_progress`` is not an outcome.
_OUTCOMES = {
    "completed": RunOutcome.COMPLETED,
    "cancelled": RunOutcome.CANCELLED,
    "error": RunOutcome.FAILED,
    "klippy_shutdown": RunOutcome.FAILED,
    "klippy_disconnect": RunOutcome.FAILED,
    "server_exit": RunOutcome.FAILED,
    "interrupted": RunOutcome.FAILED,
}
IN_PROGRESS = "in_progress"
RUN_FIELDS = ("run_id", "run_started_at", "file_seconds", "file_filament_mm")
_ENDED_BY_MOONRAKER = frozenset({"interrupted", "server_exit"})
_ACTIVE_PRINT_STATES = frozenset({"printing", "paused"})
_SHOWN_ENDINGS = {"completed": "complete", "cancelled": "cancelled", "error": "error"}
_FINISHED_PRINT_STATES = frozenset({"complete", "cancelled", "error"})
_CLOCK_CHANGE = timedelta(minutes=1)
_ENERGY_UNITS = {"kwh": 1.0, "wh": 0.001}
# The auxiliary field Moonraker's ``spoolman`` component registers for the
# spools a run used; any other provider may report the same field.
_SPOOL_IDS_FIELD = "spool_ids"


def _run_spools(auxiliary: object) -> tuple[RunSpools, ...]:
    """The spools each provider tracked during one history job.

    Moonraker stores them as ``auxiliary_data`` fields named ``spool_ids``: a
    flat list of IDs in the order the active spool changed. They only enrich
    the run, so a malformed field is skipped rather than failing it: only
    positive integers are kept, once each, in reported order, up to the bound.
    """
    if not isinstance(auxiliary, list):
        return ()
    reports: dict[str, list[int]] = {}
    for item in auxiliary:
        if not isinstance(item, Mapping) or item.get("name") != _SPOOL_IDS_FIELD:
            continue
        provider, value = item.get("provider"), item.get("value")
        if not isinstance(provider, str) or not isinstance(value, list):
            continue
        provider = provider.strip()
        if not provider or len(provider) > MAX_SPOOL_PROVIDER_LENGTH:
            continue
        ids = reports.setdefault(provider, [])
        for spool_id in value:
            if type(spool_id) is int and spool_id > 0 and spool_id not in ids:
                ids.append(spool_id)
        del ids[MAX_RUN_SPOOLS:]
    return tuple(
        RunSpools(provider, tuple(ids)) for provider, ids in reports.items() if ids
    )


class HistoryEntryError(ValueError):
    """A history job lacks a fact every run must have."""


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if isfinite(value) and value >= 0 else None


def _measured(value: object, *, ended: bool) -> float | None:
    """A finished job's measurement. Moonraker stores zeros until the job ends."""
    number = _number(value)
    return None if number == 0 and not ended else number


def _instant(value: object) -> datetime | None:
    seconds = _number(value)
    return None if seconds is None else datetime.fromtimestamp(seconds, tz=UTC)


def history_start(job: Mapping[str, Any]) -> float | None:
    """When a history job started, in epoch seconds on the printer's clock."""
    return _number(job.get("start_time"))


def may_still_print(job: Mapping[str, Any]) -> bool:
    """Whether Moonraker stopped, and not the print, when this history job ended."""
    return job.get("status") in _ENDED_BY_MOONRAKER


def _energy_fields(auxiliary: object, *, ended: bool) -> tuple[RunEnergyField, ...]:
    """Wh describes a dimension, not whether the host subtracted its baseline."""
    if not isinstance(auxiliary, list):
        return ()
    result = []
    for item in auxiliary:
        if not isinstance(item, Mapping):
            continue
        provider, name, unit = item.get("provider"), item.get("name"), item.get("units")
        if (
            not isinstance(provider, str)
            or not provider.startswith("sensor ")
            or len(provider) > 255
        ):
            continue
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name) > 255
            or not isinstance(unit, str)
        ):
            continue
        unit = unit.strip()
        factor = _ENERGY_UNITS.get(unit.lower())
        value = _measured(item.get("value"), ended=ended)
        if factor is None or value is None:
            continue
        strategy = item.get("strategy")
        if strategy not in (None, "delta", "accumulate"):
            continue
        if strategy is None and name.lower() not in (
            "energy",
            "job_energy",
            "energy_used",
        ):
            continue
        result.append(
            RunEnergyField(provider, name, unit, value * factor, strategy is not None)
        )
        if len(result) > 32:
            return ()
    return tuple(result)


def _corrected_start(
    job: Mapping[str, Any], started_at: datetime, finished_at: datetime | None
) -> datetime | None:
    """When a run began, if the printer's clock was changed before it ended.

    Klipper measures ``total_duration``, pauses included, without the clock. A
    run whose times are further apart than that, or in the wrong order, was
    dated by two clocks. One whose times are closer proves nothing: firmware
    that resumes a print after a power cut restores the time from before it.
    """
    elapsed = _number(job.get("total_duration"))
    if finished_at is None or not elapsed or not _number(job.get("print_duration")):
        return None
    lasted = timedelta(seconds=elapsed)
    dated = finished_at - started_at
    if timedelta(0) <= dated <= lasted + _CLOCK_CHANGE:
        return None
    return finished_at - lasted


def _file_size(metadata: object) -> int | None:
    """Moonraker keeps the metadata a file had when its job began."""
    if not isinstance(metadata, Mapping):
        return None
    return telemetry_counter(metadata.get("size")) or None


def _slice_facts(metadata: object) -> SliceFacts:
    if not isinstance(metadata, Mapping):
        return SliceFacts()
    seconds = _number(metadata.get("estimated_time"))
    return SliceFacts(
        seconds=round(seconds) if seconds else None,
        filament_mm=_number(metadata.get("filament_total")) or None,
    )


def run_from_history_job(job: Mapping[str, Any]) -> ProviderRun | None:
    """One finished run, or None for a run still in progress or unknown.

    Raises :class:`HistoryEntryError` for a finished job without a filename
    or start time: those facts cannot be guessed.
    """
    status = str(job.get("status") or "")
    outcome = _OUTCOMES.get(status)
    if outcome is None:
        return None
    filename = job.get("filename")
    started_at = _instant(job.get("start_time"))
    if not isinstance(filename, str) or not filename.strip():
        raise HistoryEntryError("Moonraker history job has no filename")
    if started_at is None:
        raise HistoryEntryError(
            f"Moonraker history job for {filename!r} has no start_time"
        )
    finished_at = _instant(job.get("end_time") or None)
    corrected_start = _corrected_start(job, started_at, finished_at)
    if finished_at is not None and finished_at < (corrected_start or started_at):
        finished_at = None
    ended = finished_at is not None
    job_id = job.get("job_id")
    fields = _energy_fields(job.get("auxiliary_data"), ended=ended)
    return ProviderRun(
        filename=filename,
        started_at=started_at,
        outcome=outcome,
        status=status,
        run_id=str(job_id) if job_id not in (None, "") else None,
        finished_at=finished_at,
        print_duration_s=_measured(job.get("print_duration"), ended=ended),
        total_duration_s=_measured(job.get("total_duration"), ended=ended),
        filament_used_mm=_measured(job.get("filament_used"), ended=ended),
        energy_kwh=fields[0].energy_kwh if len(fields) == 1 else None,
        energy_fields=fields,
        spools=_run_spools(job.get("auxiliary_data")),
        cut_short=may_still_print(job),
        corrected_start=corrected_start,
        file_size=_file_size(job.get("metadata")),
        sliced=_slice_facts(job.get("metadata")),
    )


@dataclass(frozen=True)
class AnnouncedRun:
    run_id: str
    filename: str
    started_at: float | None
    in_progress: bool
    sliced: SliceFacts = SliceFacts()

    def is_run(self, other: AnnouncedRun | None) -> bool:
        return other is not None and (self.run_id, self.started_at) == (
            other.run_id,
            other.started_at,
        )

    def ending_in(self, job: Mapping[str, Any]) -> str | None:
        """The state ``print_stats`` shows for the end this history job records."""
        if (str(job.get("job_id")), _number(job.get("start_time"))) != (
            self.run_id,
            self.started_at,
        ):
            return None
        return _SHOWN_ENDINGS.get(str(job.get("status")))


class IdleTracker:
    """Repeats an unchanged standby now and then, which Klipper never does.

    Klipper reports only changes, so any later report of the same subscription
    says that the printer is as idle as it was. What else decides whether it rests
    is repeated with it, so nothing that contradicts it is lost.
    """

    _STATES = ("print_stats", "webhooks", "idle_timeout")

    def __init__(self) -> None:
        self._states: dict[str, object] = {}
        self._told_at = 0.0

    def confirm(
        self, status: Mapping[str, Any], now: float, *, every: float
    ) -> Mapping[str, Any]:
        for name in self._STATES:
            fields = status.get(name)
            if isinstance(fields, Mapping) and "state" in fields:
                self._states[name] = fields["state"]
                self._told_at = now
        if self._states.get("print_stats") != "standby" or now - self._told_at < every:
            return status
        self._told_at = now
        confirmed = {
            name: {"state": state, **(status.get(name) or {})}
            for name, state in self._states.items()
        }
        return {**status, **confirmed}


class ShutdownTracker:
    """Ends the print that a halted Klipper still shows as unfinished.

    An emergency stop, a heater fault or a lost board halts Klipper for good, and
    only ``webhooks`` says so. ``print_stats`` keeps the file and stays at
    ``paused`` or ``printing`` until somebody restarts the firmware. Feed it every
    status delta of one connection to Klipper.
    """

    def __init__(self) -> None:
        self._shutdown = False
        self._reason: object = None
        self._print_state: object = None

    def read(self, status: Mapping[str, Any]) -> Mapping[str, Any]:
        """The delta, with the interrupted print reported as failed."""
        webhooks, stats = status.get("webhooks"), status.get("print_stats")
        told = False
        if isinstance(webhooks, Mapping):
            if "state" in webhooks:
                self._shutdown, told = webhooks["state"] == "shutdown", True
            self._reason = webhooks.get("state_message", self._reason)
        if isinstance(stats, Mapping) and "state" in stats:
            self._print_state, told = stats["state"], True
        if (
            not told
            or not self._shutdown
            or self._print_state not in _ACTIVE_PRINT_STATES
        ):
            return status
        shown = stats if isinstance(stats, Mapping) else {}
        halted = {"state": "error", "message": self._reason}
        return {**status, "print_stats": {**shown, **halted}}


class RunTracker:
    """Report the run ID only while status and history agree on the run.

    Feed it every status delta and history announcement; ``changed()`` returns
    the ``print_stats`` fields to send when the reported run changes.

    Status and history arrive separately, so history can announce a print while
    the status still shows the one before it. A printer runs one job at a time:
    a run announced under a finished print, or under a print that already has
    its run, is the next one and waits until the status shows another print.
    """

    def __init__(self) -> None:
        self._state: str | None = None
        self._filename: str | None = None
        self._run: AnnouncedRun | None = None
        self._next: AnnouncedRun | None = None
        self._print_has_run = False
        self._elapsed = 0.0
        self._reported: dict[str, Any] = dict.fromkeys(RUN_FIELDS)

    def lost_run(self, status: Mapping[str, Any]) -> AnnouncedRun | None:
        """The run whose print this delta clears before showing how it ended."""
        print_stats = status.get("print_stats")
        cleared = (
            isinstance(print_stats, Mapping) and print_stats.get("state") == "standby"
        )
        if not cleared or self._state not in _ACTIVE_PRINT_STATES:
            return None
        return self._run if self._current() is not None else None

    def observe_status(self, status: Mapping[str, Any]) -> None:
        print_stats = status.get("print_stats")
        if not isinstance(print_stats, Mapping):
            return
        shown = (self._filename, self._state in _ACTIVE_PRINT_STATES)
        elapsed = _number(print_stats.get("total_duration"))
        restarted = elapsed is not None and elapsed < self._elapsed
        self._elapsed = self._elapsed if elapsed is None else elapsed
        if "state" in print_stats:
            self._state = str(print_stats.get("state") or "").lower() or None
        if "filename" in print_stats:
            filename = print_stats.get("filename")
            self._filename = filename if isinstance(filename, str) else None
        if self._state in _ACTIVE_PRINT_STATES and (
            restarted or shown != (self._filename, True)
        ):
            self._begin_print()

    def _begin_print(self) -> None:
        self._print_has_run = self._next is not None
        if self._next is not None:
            self._run, self._next = self._next, None

    @property
    def has_file(self) -> bool:
        """Whether the status names a file a history job could describe.

        Without one there is no run to identify, so reading history for it
        would only cost a request.
        """
        return bool(self._filename)

    def observe_history_job(self, job: object) -> None:
        if not isinstance(job, Mapping):
            return
        job_id = job.get("job_id")
        filename = job.get("filename")
        if job_id in (None, "") or not isinstance(filename, str):
            return
        run = AnnouncedRun(
            run_id=str(job_id),
            filename=filename,
            started_at=_number(job.get("start_time")),
            in_progress=job.get("status") == IN_PROGRESS,
            sliced=_slice_facts(job.get("metadata")),
        )
        if run.is_run(self._run):
            self._run = run
        elif not run.in_progress:
            self._run = run
            if run.is_run(self._next):
                self._next = None
        elif self._state in _ACTIVE_PRINT_STATES and not self._print_has_run:
            self._run, self._print_has_run = run, True
        else:
            self._next = run

    def _current(self) -> AnnouncedRun | None:
        run = self._run
        if run is None or not self._filename or run.filename != self._filename:
            return None
        if self._state in _ACTIVE_PRINT_STATES:
            # A finished job cannot describe a run that is printing now.
            return run if run.in_progress else None
        return run if self._state in _FINISHED_PRINT_STATES else None

    def changed(self) -> dict[str, Any] | None:
        run = self._current()
        sliced = run.sliced if run is not None else SliceFacts()
        current = {
            "run_id": run.run_id if run is not None else None,
            "run_started_at": run.started_at if run is not None else None,
            "file_seconds": sliced.seconds,
            "file_filament_mm": sliced.filament_mm,
        }
        if current == self._reported:
            return None
        self._reported = current
        return dict(current)
