"""How long a print was seen running, when its printer did not measure it."""

from datetime import datetime, timedelta

from app.core.time import ensure_utc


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
