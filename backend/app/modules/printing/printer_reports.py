"""Read what a printer reported: its state, its run identity and its counters.

Providers normalize their protocol before it reaches here, but a field can
still be missing, zero or malformed. Nothing in this module reads or writes
the database; it says what a report establishes and what it leaves open.
"""

from __future__ import annotations

import math
from collections.abc import Buffer, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Dict, SupportsFloat, SupportsIndex

from printstash_core.printers.history import SliceFacts
from printstash_core.printers.models import telemetry_counter, telemetry_number
from sqlalchemy import ColumnElement, true
from sqlmodel import col

from app.db.models import PrinterProvider, PrinterStatus, PrintJob, ProductionAttempt

CLOCK_TOLERANCE = timedelta(seconds=15)
"""How far a printer's clock may differ from this server's.

It absorbs ordinary skew, observation delay and the whole seconds in which
some printers report. It stays well below a print's length, so a reprint
started right after a run is not taken for it. A clock can be wrong by more, so
a comparison that uses it is only good where no better evidence exists.
"""

_STATE_MAP: Dict[str, PrinterStatus] = {
    "standby": PrinterStatus.READY,
    "ready": PrinterStatus.READY,
    "printing": PrinterStatus.PRINTING,
    "paused": PrinterStatus.PAUSED,
    "complete": PrinterStatus.READY,
    "cancelled": PrinterStatus.READY,
    "cancelling": PrinterStatus.PRINTING,
    "error": PrinterStatus.ERROR,
    "attention": PrinterStatus.ERROR,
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
_KLIPPER_NOT_READY = frozenset({"startup", "shutdown", "error"})


NO_ACTIVE_JOB_STATES = frozenset({"idle", "ready", "standby"})


TERMINAL_REPORT_STATES = frozenset(
    {"complete", "cancelled", "cancelling", "error", "failed"}
)


def _is_only_the_last_result(snapshot: dict[str, dict[str, object]]) -> bool:
    """Whether a Bambu printer shows a failed print and no fault that is still there.

    It keeps FAILED until the next print and accepts that one. Without a list of
    faults nothing says that the cause is gone.
    """
    return snapshot.get("faults", {}).get("active") == []


def derive_printer_status(
    snapshot: dict[str, dict[str, object]], provider: PrinterProvider | None = None
) -> tuple[str, PrinterStatus]:
    """Derive coarse printer status from snapshot data.

    `print_stats.state` reflects the print, and Klipper keeps its last value
    while it is starting, in error or shut down. Only `webhooks.state` then says
    what the printer can do. It also stands in for a missing `print_stats`.
    """
    print_state = str(snapshot.get("print_stats", {}).get("state") or "").lower()
    klipper = str(snapshot.get("webhooks", {}).get("state") or "").lower()
    if (
        provider is PrinterProvider.BAMBU_LAN
        and print_state == "error"
        and _is_only_the_last_result(snapshot)
    ):
        return print_state, PrinterStatus.READY
    if print_state and klipper not in _KLIPPER_NOT_READY:
        return print_state, _STATE_MAP.get(print_state, PrinterStatus.UNKNOWN)
    return print_state or klipper, _WEBHOOK_STATE_MAP.get(
        klipper, PrinterStatus.UNKNOWN
    )


def names_job_state(
    frame: dict[str, dict[str, object]], snapshot: dict[str, dict[str, object]]
) -> bool:
    """Whether a frame itself carries the state its merged snapshot derives.

    Printers send only what changed, so a spool or temperature frame leaves
    the derived state as old as the last report that named it.
    """
    source = (
        "print_stats" if snapshot.get("print_stats", {}).get("state") else "webhooks"
    )
    return bool(frame.get(source, {}).get("state"))


def reported_text(value: object) -> str | None:
    return str(value) if value is not None and value != "" else None


def reported_float(value: object) -> float | None:
    try:
        return (
            float(value)
            if value is not None
            and value != ""
            and isinstance(value, (str, Buffer, SupportsFloat, SupportsIndex))
            else None
        )
    except TypeError, ValueError, OverflowError:
        return None


def reported_duration(value: object) -> float | None:
    seconds = telemetry_number(value)
    return seconds if seconds is not None and 0 <= seconds < 2**31 else None


_RUN_START_TOLERANCE = timedelta(seconds=2)


def live_number(value: object, maximum: float) -> float | None:
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 <= value <= maximum
    ):
        return float(value)
    return None


def epoch_instant(value: object) -> datetime | None:
    """A printer's epoch seconds as naive UTC; None for a missing or unusable one."""
    seconds = reported_float(value)
    if seconds is None or not math.isfinite(seconds) or seconds <= 0:
        return None
    try:
        return datetime.fromtimestamp(seconds, tz=UTC).replace(tzinfo=None)
    except OverflowError, OSError, ValueError:
        return None


@dataclass(frozen=True)
class ReportedRun:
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
    def from_print_stats(cls, print_stats: dict[str, object]) -> ReportedRun:
        return cls(
            run_id=reported_text(print_stats.get("run_id")),
            started_at=epoch_instant(print_stats.get("run_started_at")),
        )

    def contradicts(self, job: PrintJob | ProductionAttempt) -> bool:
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

    def corroborates(self, job: PrintJob) -> bool:
        return not self.contradicts(job) and (
            self.names(job)
            or (self.started_at is not None and job.provider_started_at is not None)
        )

    def uncontradicted_jobs(self) -> ColumnElement[bool]:
        """The jobs :meth:`contradicts` lets pass, as a query condition."""
        possible: ColumnElement[bool] = true()
        if self.run_id is not None:
            recorded_id = col(PrintJob.provider_job_id)
            possible &= recorded_id.is_(None) | (recorded_id == self.run_id)
        if self.started_at is not None:
            recorded_start = col(PrintJob.provider_started_at)
            possible &= recorded_start.is_(None) | recorded_start.between(
                self.started_at - _RUN_START_TOLERANCE,
                self.started_at + _RUN_START_TOLERANCE,
            )
        return possible

    def names(self, job: PrintJob) -> bool:
        """Whether ``job`` already carries this report's run ID."""
        return self.run_id is not None and job.provider_job_id == self.run_id


def slice_facts(print_stats: Mapping[str, object]) -> SliceFacts:
    """What the printer read in the file it prints."""
    return SliceFacts(
        seconds=telemetry_counter(print_stats.get("file_seconds")),
        filament_mm=reported_float(print_stats.get("file_filament_mm")),
    )


def reset_prusalink_estimate(
    previous: dict[str, object], incoming: dict[str, object]
) -> None:
    if "slicer_filament_g" not in previous:
        return
    run_id = incoming.get("run_id")
    filename = incoming.get("filename")
    before = reported_duration(previous.get("print_duration"))
    after = reported_duration(incoming.get("print_duration"))
    continuing = (
        (before is None or after is None or after >= before)
        and incoming.get("state") in ("printing", "paused", "complete")
        and run_id is not None
        and run_id == previous.get("run_id")
        and filename == previous.get("filename")
    )
    retired = (
        incoming.get("state") == "complete"
        and not filename
        and (run_id is None or run_id == previous.get("run_id"))
    )
    if previous.get("state") not in ("printing", "paused") or not (
        continuing or retired
    ):
        previous.pop("slicer_filament_g")


MOONRAKER_MEASUREMENTS = ("filament_used", "total_duration", "print_duration")


def reset_moonraker_measurements(
    previous: dict[str, object], incoming: dict[str, object]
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
            before = reported_duration(previous.get(field))
            after = reported_duration(incoming.get(field))
            if before is not None and after is not None and 0 <= after < before:
                reset_elapsed = True
                break
    if started or different_file or different_run or reset_elapsed:
        for field in MOONRAKER_MEASUREMENTS:
            previous.pop(field, None)
    if started or different_file:
        previous.pop("run_id", None)
        previous.pop("run_started_at", None)


BAMBU_ID_FIELDS = (
    "external_task_id",
    "external_subtask_id",
    "external_project_id",
)

PRINT_COUNTER_FIELDS = (
    "external_plate_index",
    "external_current_layer",
    "external_total_layers",
)


LIVE_RUN_KEYS = ("filename", "run_id", "run_started_at", *BAMBU_ID_FIELDS)


def live_run_key(stats: dict[str, object]) -> tuple[object, ...]:
    return tuple(stats.get(key) for key in LIVE_RUN_KEYS)


def bambu_identity(
    values: Mapping[str, object] | PrintJob | ProductionAttempt,
) -> dict[str, str]:
    """Return non-empty Bambu identity fields without erasing their types."""

    identity: dict[str, str] = {}
    for field in BAMBU_ID_FIELDS:
        value = (
            values.get(field)
            if isinstance(values, Mapping)
            else getattr(values, field, None)
        )
        text = reported_text(value)
        if text not in (None, "0"):
            identity[field] = text
    return identity
