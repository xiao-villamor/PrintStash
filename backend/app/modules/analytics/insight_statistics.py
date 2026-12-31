"""Statistical evidence for a printer's duration drift against comparable prints."""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from math import exp, fsum, lgamma, log, sqrt

from app.db.models.analytics import InsightDirection
from app.modules.analytics.insight_buckets import InsightDay

_MIN_OBSERVATIONS = 30
_MIN_EFFECT = 0.15
_MAX_Q = 0.05


@dataclass(frozen=True, order=True)
class PrinterCohort:
    printer_id: int
    filament_profile_id: int
    slicer_name: str


@dataclass(frozen=True)
class DurationCounts:
    n: int
    slower: int
    faster: int

    def count(self, direction: InsightDirection) -> int:
        return self.slower if direction is InsightDirection.SLOWER else self.faster

    def __add__(self, other: "DurationCounts") -> "DurationCounts":
        return DurationCounts(
            self.n + other.n, self.slower + other.slower, self.faster + other.faster
        )

    def __sub__(self, other: "DurationCounts") -> "DurationCounts":
        return DurationCounts(
            self.n - other.n, self.slower - other.slower, self.faster - other.faster
        )


@dataclass(frozen=True)
class DurationCohort:
    subject: PrinterCohort
    counts: DurationCounts
    median_factor: float


@dataclass(frozen=True)
class DurationFinding:
    subject: PrinterCohort
    direction: InsightDirection
    n: int
    flagged: int
    reference_n: int
    reference_flagged: int
    duration_factor: float
    q_value: float
    daily_evidence: tuple[InsightDay, ...] = ()


@dataclass(frozen=True)
class _Contrast:
    p: float
    cohort: DurationCohort
    reference: DurationCounts
    direction: InsightDirection


def wilson_interval(flagged: int, n: int) -> tuple[float, float]:
    """Two-sided 95% Wilson score interval for an observed proportion."""
    rate = flagged / n
    z = 1.959963984540054
    denominator = 1 + z * z / n
    center = (rate + z * z / (2 * n)) / denominator
    half_width = z * sqrt(rate * (1 - rate) / n + z * z / (4 * n * n)) / denominator
    return max(0.0, center - half_width), min(1.0, center + half_width)


def _log_choose(n: int, k: int) -> float:
    return lgamma(n + 1) - lgamma(k + 1) - lgamma(n - k + 1)


def fisher_tail(
    flagged: int, n: int, reference_flagged: int, reference_n: int
) -> float:
    # Conditional on the margins, evaluate the hypergeometric right tail.
    # Track log-probabilities through the recurrence for large cohorts.
    total_flagged = flagged + reference_flagged
    total_unflagged = n + reference_n - total_flagged
    limit = min(total_flagged, n)
    observed = (
        _log_choose(total_flagged, flagged)
        + _log_choose(total_unflagged, n - flagged)
        - _log_choose(n + reference_n, n)
    )

    def probabilities() -> Iterable[float]:
        log_probability = observed
        yield exp(log_probability)
        for k in range(flagged, limit):
            log_probability += (
                log(total_flagged - k)
                + log(n - k)
                - log(k + 1)
                - log(total_unflagged - n + k + 1)
            )
            yield exp(log_probability)

    return min(1.0, fsum(probabilities()))


def detect_duration_drift(cohorts: Iterable[DurationCohort]) -> list[DurationFinding]:
    """Compare each printer with the other printers in its profile and slicer."""
    groups: dict[tuple[int, str], list[DurationCohort]] = defaultdict(list)
    for cohort in cohorts:
        key = (cohort.subject.filament_profile_id, cohort.subject.slicer_name)
        groups[key].append(cohort)

    contrasts = []
    for peers in groups.values():
        total = sum((peer.counts for peer in peers), DurationCounts(0, 0, 0))
        for cohort in peers:
            counts = cohort.counts
            reference = total - counts
            if min(counts.n, reference.n) < _MIN_OBSERVATIONS:
                continue
            for direction in InsightDirection:
                p = fisher_tail(
                    counts.count(direction),
                    counts.n,
                    reference.count(direction),
                    reference.n,
                )
                contrasts.append(_Contrast(p, cohort, reference, direction))

    findings = []
    adjusted = 1.0
    ordered = sorted(
        contrasts, key=lambda test: (test.p, test.cohort.subject, test.direction)
    )
    for rank, test in reversed(list(enumerate(ordered, 1))):
        adjusted = min(adjusted, test.p * len(ordered) / rank)
        if adjusted > _MAX_Q:
            continue
        counts = test.cohort.counts
        flagged = counts.count(test.direction)
        reference_flagged = test.reference.count(test.direction)
        gap_numerator = flagged * test.reference.n - reference_flagged * counts.n
        if 100 * gap_numerator < 15 * counts.n * test.reference.n:
            continue
        factor = test.cohort.median_factor
        matches_direction = (
            factor >= 1 + _MIN_EFFECT
            if test.direction is InsightDirection.SLOWER
            else factor <= 1 - _MIN_EFFECT
        )
        if matches_direction:
            findings.append(
                DurationFinding(
                    test.cohort.subject,
                    test.direction,
                    counts.n,
                    flagged,
                    test.reference.n,
                    reference_flagged,
                    factor,
                    adjusted,
                )
            )
    return sorted(findings, key=lambda finding: (finding.q_value, finding.subject))
