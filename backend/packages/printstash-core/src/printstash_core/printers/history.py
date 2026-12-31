"""Finished print runs as a printer keeps them in its own history.

A provider that keeps a record of its runs (Moonraker's job history, the
Centauri Carbon's task list, OctoPrint's per-file print record, the history of
a stock Creality printer) translates it
into :class:`ProviderRun` values. Consumers never see the wire shape, so one
importer serves every provider that declares ``Capability.PRINT_HISTORY``.

Times are the printer's own clock, as UTC. A run still in progress is not a
run yet: providers report only runs with an outcome.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from math import isfinite
from typing import TYPE_CHECKING, Self

if TYPE_CHECKING:
    from .contracts import PrintHistoryClient


HISTORY_UNANSWERED = "provider_history_unanswered"
"""A connected printer, free to answer, stayed silent when asked for its history."""


class RunOutcome(StrEnum):
    """How a finished run ended, as far as the printer can tell."""

    COMPLETED = "completed"
    CANCELLED = "cancelled"
    # The run stopped without finishing and the printer does not say it was
    # cancelled: a firmware error, a host shutdown, or (OctoPrint) any
    # unsuccessful run, because OctoPrint counts a cancel as a failure.
    FAILED = "failed"


# Bounds on one run's spool report: it is printer data, so it is capped like
# any other untrusted input before it reaches storage.
MAX_RUN_SPOOLS = 64
MAX_SPOOL_PROVIDER_LENGTH = 64


@dataclass(frozen=True)
class RunSpools:
    """The spools one inventory provider tracked during a run.

    ``provider`` names the inventory the IDs belong to (``spoolman`` for
    Moonraker's Spoolman component); IDs of different providers are
    unrelated. ``spool_ids`` are in the order the active spool changed, each
    once. Providers track only the active spool, so there is no tool.
    """

    provider: str
    spool_ids: tuple[int, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "spool_ids", tuple(self.spool_ids))
        provider = self.provider
        if (
            not provider.strip()
            or provider != provider.strip()
            or len(provider) > MAX_SPOOL_PROVIDER_LENGTH
        ):
            raise ValueError("spool provider must be a trimmed name of 1-64 chars")
        if not self.spool_ids or len(self.spool_ids) > MAX_RUN_SPOOLS:
            raise ValueError(f"a run reports 1-{MAX_RUN_SPOOLS} spools per provider")
        # ``bool`` is an ``int`` subclass and never a spool ID.
        if any(
            type(spool_id) is not int or spool_id <= 0 for spool_id in self.spool_ids
        ):
            raise ValueError("spool IDs must be positive integers")
        if len(set(self.spool_ids)) != len(self.spool_ids):
            raise ValueError("a spool is reported once per provider")


def _finite_or_none(value: float | None, name: str) -> None:
    if value is not None and (not isfinite(value) or value < 0):
        raise ValueError(f"run {name} must be a finite, non-negative number")


@dataclass(frozen=True)
class RunEnergyField:
    """An auxiliary energy reading with its original meaning and unit."""

    provider: str
    name: str
    unit: str
    energy_kwh: float
    per_job: bool


@dataclass(frozen=True, slots=True)
class SliceFacts:
    """What the slicer wrote in a G-code file about the print it holds.

    A printer host can add lines to a file and keeps these. Neither fact settles
    alone that two files differ: a host can replace the time with its own estimate,
    and some readers count one filament of several.
    """

    seconds: int | None = None
    filament_mm: float | None = None

    def agreement(self, other: SliceFacts) -> int:
        """How many facts both know and agree on."""
        return sum(self._compared(other))

    def contradicts(self, other: SliceFacts) -> bool:
        compared = self._compared(other)
        return len(compared) == 2 and not any(compared)

    def _compared(self, other: SliceFacts) -> list[bool]:
        pairs = (
            (self.seconds, other.seconds, 1),
            (self.filament_mm, other.filament_mm, 0.5),
        )
        return [
            abs(mine - theirs) <= tolerance
            for mine, theirs, tolerance in pairs
            if mine is not None and theirs is not None
        ]


@dataclass(frozen=True)
class ProviderRun:
    """One finished run from a printer's history.

    ``run_id`` is the provider's identifier for the run when it has one. It is
    evidence, not a key on its own: Moonraker reuses IDs after history entries
    are deleted and PrusaLink's counter wraps. ``started_at`` and the filename
    always travel with it.

    ``corrected_start`` is set when the printer's clock was changed during the
    run, as on a host that boots without the time. It is when the run began on
    the clock that dated its end; ``started_at`` still names the run.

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
    # The spools each inventory provider tracked, at most one entry each.
    spools: tuple[RunSpools, ...] = ()
    energy_fields: tuple[RunEnergyField, ...] = ()
    cut_short: bool = False
    """The printer stopped recording here, and the print may have gone on."""
    corrected_start: datetime | None = None
    file_size: int | None = None
    """Bytes of the file as the printer had it when the run began."""
    sliced: SliceFacts = SliceFacts()

    @property
    def began_at(self) -> datetime:
        return self.corrected_start or self.started_at

    def without_end(self) -> Self:
        """The run without the facts that only its end could settle."""
        return replace(
            self,
            finished_at=None,
            corrected_start=None,
            print_duration_s=None,
            total_duration_s=None,
            filament_used_mm=None,
            energy_kwh=None,
            energy_fields=(),
        )

    def __post_init__(self) -> None:
        if not self.filename.strip():
            raise ValueError("run filename must not be empty")
        if self.started_at.tzinfo is None:
            raise ValueError("run start must be timezone-aware")
        if self.corrected_start is not None:
            if self.corrected_start.tzinfo is None:
                raise ValueError("corrected run start must be timezone-aware")
            if self.finished_at is None:
                raise ValueError("only a run's end can correct its start")
        if self.finished_at is not None:
            if self.finished_at.tzinfo is None:
                raise ValueError("run end must be timezone-aware")
            if self.finished_at < self.began_at:
                raise ValueError("run must not end before it starts")
        if self.run_id is not None and not self.run_id.strip():
            raise ValueError("run id must not be blank")
        _finite_or_none(self.print_duration_s, "print duration")
        _finite_or_none(self.total_duration_s, "total duration")
        _finite_or_none(self.filament_used_mm, "filament use")
        _finite_or_none(self.energy_kwh, "energy")
        _finite_or_none(self.file_size, "file size")
        object.__setattr__(self, "spools", tuple(self.spools))
        providers = [entry.provider for entry in self.spools]
        if len(set(providers)) != len(providers):
            raise ValueError("a run reports each spool provider once")

    @property
    def observed_duration_s(self) -> int | None:
        """Use active printing time when available, otherwise the reported elapsed seconds."""
        seconds = self.print_duration_s
        if seconds is None:
            seconds = self.total_duration_s
        return int(seconds) if seconds is not None and seconds <= 2**31 - 1 else None


@dataclass(frozen=True)
class LastRun:
    """The newest run a printer knew of when it was asked.

    Asked just before a start is sent, it tells the run that start produces
    from the one before it, on the printer's own evidence. ``state`` and
    ``filename`` are what the printer showed at that moment, and ``run_id`` and
    ``started_at`` (epoch seconds on its clock) name the run when the provider
    has them. ``history_empty`` says that the printer keeps a history and has
    recorded no run yet, which a run without an identity does not say.
    """

    state: str | None
    filename: str | None
    run_id: str | None = None
    started_at: float | None = None
    history_empty: bool = False

    def __post_init__(self) -> None:
        _finite_or_none(self.started_at, "start")
        if self.history_empty and (
            self.run_id is not None or self.started_at is not None
        ):
            raise ValueError("an empty history names no run")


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


@dataclass(frozen=True)
class HistoryCursor:
    """Continue at an identified run, even when the printer clock is more precise than UTC storage."""

    since: datetime | None
    run_id: str | None = None
    seen_ids: frozenset[str] | None = frozenset()

    def __post_init__(self) -> None:
        if self.since is not None and self.since.tzinfo is None:
            raise ValueError("history cursor requires a timezone")
        if self.run_id is not None and (not self.run_id.strip() or self.since is None):
            raise ValueError("history run identity requires a start and an ID")

    @classmethod
    def after(cls, run: ProviderRun) -> Self:
        """Continue through this run in an ordered provider snapshot."""
        return cls(run.started_at, run.run_id, seen_ids=None)

    def advance(self, runs: Sequence[ProviderRun]) -> Self:
        """Remember each delivered ID at the newest start, even across tied pages."""
        last = runs[-1]
        if self.seen_ids is None:
            return type(self).after(last)
        seen = frozenset(
            run.run_id
            for run in runs
            if run.started_at == last.started_at and run.run_id is not None
        )
        if last.started_at == self.since:
            seen |= self.seen_ids
            if self.run_id is not None:
                seen |= {self.run_id}
        return type(self)(last.started_at, last.run_id, seen)

    def includes(self, run: ProviderRun) -> bool:
        """Whether a run in a fresh snapshot is beyond the saved checkpoint."""
        if self.since is None or run.started_at > self.since:
            return True
        return (
            run.started_at == self.since
            and self.run_id is not None
            and run.run_id is not None
            and run.run_id != self.run_id
            and (self.seen_ids is None or run.run_id not in self.seen_ids)
        )

    def _remaining(self, page: HistoryPage) -> tuple[ProviderRun, ...]:
        runs = page.runs
        if self.run_id is not None and self.since is not None:
            runs = tuple(run for run in runs if run.started_at >= self.since)
            if self.seen_ids is None:
                for index, run in enumerate(runs):
                    if run.started_at == self.since and run.run_id == self.run_id:
                        runs = runs[index + 1 :]
                        break
                else:
                    if runs and not page.complete and runs[-1].started_at == self.since:
                        return ()
            runs = tuple(run for run in runs if self.includes(run))
        identified = {run.started_at for run in runs if run.run_id is not None}
        return tuple(
            run
            for run in runs
            if run.run_id is not None
            or (
                run.started_at not in identified
                and (self.since is None or run.started_at > self.since)
            )
        )

    async def read(self, client: PrintHistoryClient, *, limit: int) -> HistoryPage:
        """Re-read identified starts and look past an anonymous page boundary."""
        if limit < 1:
            raise ValueError("history limit must be positive")
        since = self.since
        window = limit
        if self.run_id is not None and since is not None:
            since -= timedelta(microseconds=1)
            window += max(1, len(self.seen_ids)) if self.seen_ids is not None else 1
        for _ in range(12):
            page = await client.print_history(since=since, limit=window)
            runs = self._remaining(page)
            batch = runs[:limit]
            if page.complete or (
                batch
                and (
                    batch[-1].run_id is not None
                    or batch[-1].started_at < runs[-1].started_at
                )
            ):
                return HistoryPage(
                    batch,
                    complete=page.complete and len(runs) <= limit,
                    total_runs=page.total_runs,
                )
            if window >= 4096:
                break
            window = min(4096, window * 2)
        raise ValueError("history did not advance beyond the previous run")
