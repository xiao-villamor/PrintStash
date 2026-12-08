"""Finished print runs as a printer keeps them in its own history.

A provider that keeps a record of its runs (Moonraker's job history, the
Centauri Carbon's task list, OctoPrint's per-file print record) translates it
into :class:`ProviderRun` values. Consumers never see the wire shape, so one
importer serves every provider that declares ``Capability.PRINT_HISTORY``.

Times are the printer's own clock, as UTC. A run still in progress is not a
run yet: providers report only runs with an outcome.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from math import isfinite


class RunOutcome(StrEnum):
    """How a finished run ended, as far as the printer can tell."""

    COMPLETED = "completed"
    CANCELLED = "cancelled"
    # The run stopped without finishing and the printer does not say it was
    # cancelled: a firmware error, a host shutdown, or (OctoPrint) any
    # unsuccessful run, because OctoPrint counts a cancel as a failure.
    FAILED = "failed"


def _finite_or_none(value: float | None, name: str) -> None:
    if value is not None and (not isfinite(value) or value < 0):
        raise ValueError(f"run {name} must be a finite, non-negative number")


@dataclass(frozen=True)
class ProviderRun:
    """One finished run from a printer's history.

    ``run_id`` is the provider's identifier for the run when it has one. It is
    evidence, not a key on its own: Moonraker reuses IDs after history entries
    are deleted and PrusaLink's counter wraps. ``started_at`` and the filename
    always travel with it.

    ``status`` keeps the provider's own word for the outcome (for example
    ``klippy_shutdown``) for diagnostics; ``outcome`` is what consumers use.
    """

    filename: str
    started_at: datetime
    outcome: RunOutcome
    status: str
    run_id: str | None = None
    finished_at: datetime | None = None
    # Time spent printing (pauses excluded) and wall time, in seconds.
    print_duration_s: float | None = None
    total_duration_s: float | None = None
    filament_used_mm: float | None = None
    # Measured by a sensor the printer host reads, when it has one.
    energy_kwh: float | None = None

    def __post_init__(self) -> None:
        if not self.filename.strip():
            raise ValueError("run filename must not be empty")
        if self.started_at.tzinfo is None:
            raise ValueError("run start must be timezone-aware")
        if self.finished_at is not None:
            if self.finished_at.tzinfo is None:
                raise ValueError("run end must be timezone-aware")
            if self.finished_at < self.started_at:
                raise ValueError("run must not end before it starts")
        if self.run_id is not None and not self.run_id.strip():
            raise ValueError("run id must not be blank")
        _finite_or_none(self.print_duration_s, "print duration")
        _finite_or_none(self.total_duration_s, "total duration")
        _finite_or_none(self.filament_used_mm, "filament use")
        _finite_or_none(self.energy_kwh, "energy")


@dataclass(frozen=True)
class HistoryPage:
    """Runs that started after ``since``, oldest first.

    ``complete`` is false when the provider stopped at ``limit`` and more runs
    may follow the last one; a caller continues from the last run's start.
    ``total_runs`` is the printer's own lifetime count of runs when it keeps
    one (Moonraker's job totals), for comparing against what was recorded.
    """

    runs: tuple[ProviderRun, ...]
    complete: bool
    total_runs: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "runs", tuple(self.runs))
        starts = [run.started_at for run in self.runs]
        if starts != sorted(starts):
            raise ValueError("history runs must be ordered oldest first")
        if self.total_runs is not None and self.total_runs < 0:
            raise ValueError("total runs must not be negative")
