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
from datetime import UTC, datetime
from math import isfinite
from typing import Any

from .history import (
    MAX_RUN_SPOOLS,
    MAX_SPOOL_PROVIDER_LENGTH,
    ProviderRun,
    RunEnergyField,
    RunOutcome,
    RunSpools,
)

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
_ACTIVE_PRINT_STATES = frozenset({"printing", "paused"})
_FINISHED_PRINT_STATES = frozenset({"complete", "cancelled", "error"})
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


def _instant(value: object) -> datetime | None:
    seconds = _number(value)
    return None if seconds is None else datetime.fromtimestamp(seconds, tz=UTC)


def history_start(job: Mapping[str, Any]) -> float | None:
    """When a history job started, in epoch seconds on the printer's clock."""
    return _number(job.get("start_time"))


def _energy_fields(auxiliary: object) -> tuple[RunEnergyField, ...]:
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
        value = _number(item.get("value"))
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
    finished_at = _instant(job.get("end_time"))
    if finished_at is not None and finished_at < started_at:
        finished_at = None
    job_id = job.get("job_id")
    fields = _energy_fields(job.get("auxiliary_data"))
    return ProviderRun(
        filename=filename,
        started_at=started_at,
        outcome=outcome,
        status=status,
        run_id=str(job_id) if job_id not in (None, "") else None,
        finished_at=finished_at,
        print_duration_s=_number(job.get("print_duration")),
        total_duration_s=_number(job.get("total_duration")),
        filament_used_mm=_number(job.get("filament_used")),
        energy_kwh=fields[0].energy_kwh if len(fields) == 1 else None,
        energy_fields=fields,
        spools=_run_spools(job.get("auxiliary_data")),
    )


@dataclass(frozen=True)
class _AnnouncedRun:
    run_id: str
    filename: str
    started_at: float | None
    in_progress: bool

    def is_run(self, other: _AnnouncedRun | None) -> bool:
        return other is not None and (self.run_id, self.started_at) == (
            other.run_id,
            other.started_at,
        )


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
        self._run: _AnnouncedRun | None = None
        self._next: _AnnouncedRun | None = None
        self._print_has_run = False
        self._elapsed = 0.0
        self._reported: tuple[str | None, float | None] = (None, None)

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
        run = _AnnouncedRun(
            run_id=str(job_id),
            filename=filename,
            started_at=_number(job.get("start_time")),
            in_progress=job.get("status") == IN_PROGRESS,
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

    def _current(self) -> tuple[str | None, float | None]:
        run = self._run
        if run is None or not self._filename or run.filename != self._filename:
            return (None, None)
        if self._state in _ACTIVE_PRINT_STATES:
            # A finished job cannot describe a run that is printing now.
            return (run.run_id, run.started_at) if run.in_progress else (None, None)
        if self._state in _FINISHED_PRINT_STATES:
            return (run.run_id, run.started_at)
        return (None, None)

    def changed(self) -> dict[str, Any] | None:
        current = self._current()
        if current == self._reported:
            return None
        self._reported = current
        return {"run_id": current[0], "run_started_at": current[1]}
