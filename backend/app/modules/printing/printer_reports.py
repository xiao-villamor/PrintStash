"""Read what a printer reported: its state, its run identity and its counters.

Providers normalize their protocol before it reaches here, but a field can
still be missing, zero or malformed. Nothing in this module reads or writes
the database; it says what a report establishes and what it leaves open.
"""

from __future__ import annotations

import math
from collections.abc import Buffer
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Dict, SupportsFloat, SupportsIndex, SupportsInt

from app.core.time import ensure_utc
from app.db.models import PrinterStatus, PrintJob, ProductionAttempt

CLOCK_TOLERANCE = timedelta(seconds=15)
"""How far a printer's clock may differ from this server's.

It absorbs ordinary skew, observation delay and the whole seconds in which
some printers report. It stays well below a print's length, so a reprint
started right after a run is not taken for it.
"""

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


NO_ACTIVE_JOB_STATES = frozenset({"idle", "ready", "standby"})


TERMINAL_REPORT_STATES = frozenset({"complete", "cancelled", "error", "failed"})


def derive_printer_status(
    snapshot: dict[str, dict[str, object]],
) -> tuple[str, PrinterStatus]:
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


def reported_text(value: object) -> str | None:
    return str(value) if value is not None and value != "" else None


def reported_int(value: object) -> int | None:
    try:
        return (
            int(value)
            if value is not None
            and value != ""
            and isinstance(value, (str, Buffer, SupportsInt, SupportsIndex))
            else None
        )
    except TypeError, ValueError:
        return None


def reported_float(value: object) -> float | None:
    try:
        return (
            float(value)
            if value is not None
            and value != ""
            and isinstance(value, (str, Buffer, SupportsFloat, SupportsIndex))
            else None
        )
    except TypeError, ValueError:
        return None


_RUN_START_TOLERANCE = timedelta(seconds=2)


def live_number(value: object, maximum: float) -> float | None:
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 <= value <= maximum
    ):
        return float(value)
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
        started = reported_float(print_stats.get("run_started_at"))
        start_time = None
        if started is not None and math.isfinite(started) and started > 0:
            try:
                start_time = datetime.fromtimestamp(started, tz=UTC).replace(
                    tzinfo=None
                )
            except OverflowError, OSError, ValueError:
                pass
        return cls(
            run_id=reported_text(print_stats.get("run_id")),
            started_at=start_time,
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

    def predates_command(self, job: PrintJob) -> bool:
        """Whether this run's own start falls before the start of ``job`` was sent.

        A printer stamps a run when it obeys the command, so a run of that
        command can only look earlier through the two clocks. Moonraker sends
        its host's time with fractions and Bambu whole seconds, which drops up
        to one second. ``CLOCK_TOLERANCE`` covers that and the skew of a clock
        set from the network. PrusaLink, OctoPrint and Elegoo report no start
        while they print, and a report without one rules nothing out.

        A printer whose clock is slow by hours makes its genuine runs look
        this old too. The caller therefore weighs what the printer is doing
        as well, and never rejects a run on this evidence alone.
        """
        return (
            self.started_at is not None
            and job.start_requested_at is not None
            and ensure_utc(job.start_requested_at) - ensure_utc(self.started_at)
            > CLOCK_TOLERANCE
        )

    def names(self, job: PrintJob) -> bool:
        """Whether ``job`` already carries this report's run ID."""
        return self.run_id is not None and job.provider_job_id == self.run_id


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
            before = reported_float(previous.get(field))
            after = reported_float(incoming.get(field))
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


LIVE_RUN_KEYS = ("filename", "run_id", "run_started_at", *BAMBU_ID_FIELDS)


def live_run_key(stats: dict[str, object]) -> tuple[object, ...]:
    return tuple(stats.get(key) for key in LIVE_RUN_KEYS)


def bambu_identity(
    values: dict[str, object] | PrintJob | ProductionAttempt,
) -> dict[str, str]:
    """Return non-empty Bambu identity fields without erasing their types."""

    identity: dict[str, str] = {}
    for field in BAMBU_ID_FIELDS:
        value = (
            values.get(field)
            if isinstance(values, dict)
            else getattr(values, field, None)
        )
        text = reported_text(value)
        if text not in (None, "0"):
            identity[field] = text
    return identity
