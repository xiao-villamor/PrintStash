"""What a scan's Job says while the scan runs.

A scan's progress is a Job write and a notice to every open Tasks panel; once
a second is as often as a person can read it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from time import monotonic

from app.modules.work.contracts import JobContext

FLUSH_INTERVAL_S = 1.0
PERCENT_STEP = 1


@dataclass
class ScanProgressCoalescer:
    """Bound progress writes by time or percentage while always flushing final."""

    total: int
    last_flush_at: float = field(default_factory=monotonic)
    last_percent: int = 0

    def should_flush(self, processed: int, *, now: float | None = None) -> bool:
        if self.total <= 0:
            return processed > 0
        current = monotonic() if now is None else now
        percent = min(100, int(processed * 100 / self.total))
        if (
            processed >= self.total
            or percent >= self.last_percent + PERCENT_STEP
            or current - self.last_flush_at >= FLUSH_INTERVAL_S
        ):
            self.last_percent = percent
            self.last_flush_at = current
            return True
        return False


class ReadingProgress:
    """Tells the Job which of a mounted scan's *total* files it is reading."""

    def __init__(self, job_context: JobContext | None, total: int) -> None:
        self._job_context = job_context
        self._total = total
        if job_context is not None:
            job_context.update(stage="hashing", total_steps=total or 1, total=total)
        self._writes = ScanProgressCoalescer(total=total)

    def reading(self, index: int, name: str) -> None:
        if self._job_context is None or not self._writes.should_flush(index):
            return
        self._job_context.update(
            step=index,
            total_steps=self._total,
            label="hashing",
            stage="hashing",
            current_item=name,
            processed=index,
            progress=index / self._total * 100,
        )


def discovery_reporter(
    job_context: JobContext | None,
) -> Callable[[int, int, str], None]:
    """Tell the Job what a long listing has found, at most once a second."""
    last = 0.0

    def report(found: int, listed: int, folder: str) -> None:
        nonlocal last
        now = monotonic()
        if job_context is None or now - last < FLUSH_INTERVAL_S:
            return
        last = now
        job_context.update(
            stage="discovering",
            processed=found,
            current_item=f"{folder or '/'} · {listed} folders",
        )

    return report
