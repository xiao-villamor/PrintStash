"""Summarize sampled temperatures without guessing missing measurements."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from math import ceil, floor

from app.core.time import ensure_utc
from app.db.models import PrintTelemetrySummary


@dataclass
class Sensor:
    target: float | None
    count: int = 0
    total: float = 0
    peak: float | None = None
    deviation: float = 0
    reached_after: int | None = None

    def observe(self, at: datetime, value: float | None, started: datetime) -> None:
        if value is None:
            return
        self.count += 1
        self.total += value
        self.peak = value if self.peak is None else max(value, self.peak)
        if self.target is not None:
            self.deviation += abs(value - self.target)
            if value >= self.target and self.reached_after is None:
                self.reached_after = int((ensure_utc(at) - started).total_seconds())

    def mean(self) -> float | None:
        return self.total / self.count if self.count else None

    def mean_deviation(self) -> float | None:
        return (
            self.deviation / self.count
            if self.count and self.target is not None
            else None
        )


# A reading and the seconds its sample covered (the interval it was taken at).
ThermalReading = tuple[datetime, float | None, float | None, float | None, int]


def summarize(
    job_id: int,
    started_at: datetime,
    finished_at: datetime,
    nozzle_target: float | None,
    bed_target: float | None,
    readings: Iterable[ThermalReading],
    *,
    interval_seconds: int,
) -> PrintTelemetrySummary:
    """Summarize a print's readings; ``interval_seconds`` applies when it has none.

    Samples fall on multiples of their interval. A print sampled at one interval
    misses ``expected - samples`` of them. When the interval changed during the
    print, the readings count by the time they cover at the longest interval seen.
    """
    started = ensure_utc(started_at)
    finished = ensure_utc(finished_at)
    nozzle = Sensor(nozzle_target)
    bed = Sensor(bed_target)
    chamber = Sensor(None)
    samples = 0
    covered = 0
    longest = 0
    for at, nozzle_c, bed_c, chamber_c, seconds in readings:
        nozzle.observe(at, nozzle_c, started)
        bed.observe(at, bed_c, started)
        chamber.observe(at, chamber_c, started)
        samples += 1
        covered += seconds
        longest = max(longest, seconds)
    interval = longest or interval_seconds
    expected = max(
        0,
        floor(finished.timestamp() / interval)
        - ceil(started.timestamp() / interval)
        + 1,
    )
    return PrintTelemetrySummary(
        print_job_id=job_id,
        samples=samples,
        missed_samples=max(0, expected - covered // interval),
        nozzle_peak_c=nozzle.peak,
        nozzle_mean_c=nozzle.mean(),
        bed_peak_c=bed.peak,
        bed_mean_c=bed.mean(),
        chamber_peak_c=chamber.peak,
        chamber_mean_c=chamber.mean(),
        nozzle_mean_deviation_c=nozzle.mean_deviation(),
        bed_mean_deviation_c=bed.mean_deviation(),
        nozzle_heatup_seconds=nozzle.reached_after,
        bed_heatup_seconds=bed.reached_after,
    )
