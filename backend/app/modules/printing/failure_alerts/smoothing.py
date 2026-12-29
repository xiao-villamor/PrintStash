"""Turn a stream of detector answers into one decision: raise an alert or not.

One detection is weak evidence: a purge line, a hand or a reflection produces
one now and then. Obico documents the idea used here in
https://github.com/TheSpaghettiDetective/obico-server/blob/release/ml_api/README.md
(watch the trend, ignore the start of a print, subtract what this camera always
sees, scale by sensitivity). Obico is AGPL-3.0, so none of its code is used:
the formulas and numbers below are PrintStash's own.

- A photo scores the chance that at least one of its detections is right,
  ``1 - (1 - p1)(1 - p2)…``, which stays between 0 and 1 however many there are.
- ``recent`` and ``baseline`` are averages that forget with time, over about a
  minute and a half and about half an hour. Time-based averages keep their
  meaning when photos arrive late; one photo is credited for at most
  ``MAX_STEP_S``, so the first one after a gap cannot decide on its own.
- The print is suspicious when ``recent`` rises above ``baseline`` by the
  threshold of its sensitivity, never during the first ``WARM_UP_S`` watched.
- "Not a failure" makes what is visible now the new baseline and raises the
  threshold for the rest of that print.
"""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from math import exp, prod

from app.db.models.failure_alerts import FailureSensitivity

RECENT_S = 90.0
BASELINE_S = 1800.0
WARM_UP_S = 300.0
MAX_STEP_S = 20.0
DISMISSAL_STEP = 0.1
MAX_THRESHOLD = 0.95
THRESHOLDS = {
    FailureSensitivity.LOW: 0.55,
    FailureSensitivity.NORMAL: 0.38,
    FailureSensitivity.HIGH: 0.25,
}


def photo_score(confidences: Iterable[float]) -> float:
    return 1.0 - prod(1.0 - confidence for confidence in confidences)


def threshold(sensitivity: FailureSensitivity, dismissals: int) -> float:
    return min(MAX_THRESHOLD, THRESHOLDS[sensitivity] + DISMISSAL_STEP * dismissals)


def _toward(average: float, score: float, step_s: float, memory_s: float) -> float:
    return average + (score - average) * (1.0 - exp(-step_s / memory_s))


@dataclass(frozen=True, slots=True)
class Evidence:
    watched_s: float = 0.0
    recent: float = 0.0
    baseline: float = 0.0
    dismissals: int = 0

    def observe(self, score: float, *, elapsed_s: float) -> "Evidence":
        if not 0.0 <= score <= 1.0 or elapsed_s < 0:
            raise ValueError("invalid_failure_observation")
        step = min(elapsed_s, MAX_STEP_S)
        return replace(
            self,
            watched_s=self.watched_s + step,
            recent=_toward(self.recent, score, step, RECENT_S),
            baseline=_toward(self.baseline, score, step, BASELINE_S),
        )

    def dismiss(self) -> "Evidence":
        return replace(self, baseline=self.recent, dismissals=self.dismissals + 1)

    def suspicious(self, sensitivity: FailureSensitivity) -> bool:
        return self.watched_s >= WARM_UP_S and (
            self.recent - self.baseline >= threshold(sensitivity, self.dismissals)
        )
