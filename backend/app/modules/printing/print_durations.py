"""How long a print was seen running, when its printer did not measure it."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from pydantic import BaseModel

from app.core.time import ensure_utc
from app.db.models.production_attempts import ProductionAttempt
from app.db.models.types import PrintJobState


def elapsed_seconds(
    started_at: datetime | None, finished_at: datetime | None
) -> int | None:
    """Whole seconds from start to finish, or None when the clocks say nothing.

    A finish at the very instant of the start is one report that set both
    times, not a measurement. A finish before the start is a clock error.
    """
    if started_at is None or finished_at is None:
        return None
    elapsed = ensure_utc(finished_at) - ensure_utc(started_at)
    return int(elapsed.total_seconds()) if elapsed > timedelta(0) else None


class _FrozenTime(BaseModel):
    """What the frozen rates of an attempt tell about its time."""

    slicer_seconds: int | None = None
    stopped_seconds: int = 0
    last_seen_printing: datetime | None = None


@dataclass(frozen=True, slots=True)
class PrintTime:
    """How long an attempt printed, and between which times it was seen.

    ``seen_whole`` tells whether what happened between those times is what the
    attempt is charged for. Otherwise they are only when PrintStash heard of it.
    """

    seconds: Decimal | None
    estimated: bool
    started_at: datetime | None
    ended_at: datetime | None
    seen_whole: bool


def attempt_print_time(attempt: ProductionAttempt) -> PrintTime:
    """The one time that every cost of an attempt follows.

    An attempt recorded before ``elapsed_known`` was kept counts its whole window.
    """
    terms = _FrozenTime.model_validate(attempt.production_rates or {})
    start = ensure_utc(attempt.started_at) if attempt.started_at else None
    end = ensure_utc(attempt.finished_at) if attempt.finished_at else None
    unwatched = attempt.elapsed_known is False
    completed = attempt.state is PrintJobState.COMPLETED
    unseen_end = unwatched and not completed and terms.last_seen_printing is not None
    if unseen_end and start is not None and end is not None:
        assert terms.last_seen_printing is not None
        end = max(start, min(end, ensure_utc(terms.last_seen_printing)))
    seen_whole = not unwatched or (
        not completed and attempt.production_rates is not None
    )
    seconds, estimated = None, False
    if attempt.actual_duration_s is not None:
        seconds = Decimal(attempt.actual_duration_s)
    elif unwatched and completed:
        if terms.slicer_seconds is not None:
            seconds, estimated = Decimal(terms.slicer_seconds), True
    elif start is not None and end is not None:
        seconds = Decimal(str((end - start).total_seconds()))
        estimated = unseen_end
        if attempt.elapsed_known is not None and terms.stopped_seconds:
            seconds = max(Decimal(0), seconds - terms.stopped_seconds)
            estimated = True
    return PrintTime(seconds, estimated, start, end, seen_whole)
