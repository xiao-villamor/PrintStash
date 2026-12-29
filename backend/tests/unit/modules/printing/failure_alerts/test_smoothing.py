"""When a stream of detector answers becomes an alert, and when it must not.

A false alarm teaches people to ignore the next one, and a missed failure wastes
a night of filament. When this goes red PrintStash either cries wolf at a purge
line or stays quiet over a plate of spaghetti.
"""

import pytest

from app.db.models.failure_alerts import FailureSensitivity
from app.modules.printing.failure_alerts.smoothing import (
    MAX_THRESHOLD,
    WARM_UP_S,
    Evidence,
    photo_score,
    threshold,
)

NORMAL = FailureSensitivity.NORMAL
SAMPLE_S = 15


def watch(evidence: Evidence, score: float, minutes: float) -> Evidence:
    for _ in range(round(minutes * 60 / SAMPLE_S)):
        evidence = evidence.observe(score, elapsed_s=SAMPLE_S)
    return evidence


@pytest.fixture
def quiet_print() -> Evidence:
    """Half an hour of a print in which the detector saw nothing."""
    return watch(Evidence(), 0.0, minutes=30)


class TestPhotoScore:
    def test_no_detection_scores_zero(self) -> None:
        assert photo_score([]) == 0

    def test_one_detection_scores_its_confidence(self) -> None:
        assert photo_score([0.25]) == pytest.approx(0.25)

    def test_several_detections_score_the_chance_that_one_is_right(self) -> None:
        assert photo_score([0.5, 0.5]) == pytest.approx(0.75)

    def test_many_certain_detections_stay_at_one(self) -> None:
        assert photo_score([1.0] * 50) == 1


class TestThreshold:
    def test_higher_sensitivity_needs_less_evidence(self) -> None:
        low, normal, high = (threshold(level, 0) for level in FailureSensitivity)

        assert low > normal > high

    def test_every_dismissal_asks_for_more(self) -> None:
        steps = [threshold(NORMAL, dismissals) for dismissals in range(4)]

        assert steps == sorted(set(steps))

    def test_many_dismissals_stop_at_the_highest_threshold(self) -> None:
        assert threshold(NORMAL, 50) == MAX_THRESHOLD


class TestObserve:
    def test_a_late_photo_counts_as_one_photo(self, quiet_print: Evidence) -> None:
        after_an_hour = quiet_print.observe(1.0, elapsed_s=3600)

        assert not after_an_hour.suspicious(FailureSensitivity.HIGH)

    def test_a_repeated_photo_adds_nothing(self, quiet_print: Evidence) -> None:
        assert quiet_print.observe(1.0, elapsed_s=0) == quiet_print

    @pytest.mark.parametrize(
        ("score", "elapsed_s"),
        [
            pytest.param(1.01, 15, id="score-above-one"),
            pytest.param(-0.01, 15, id="score-below-zero"),
            pytest.param(float("nan"), 15, id="score-not-a-number"),
            pytest.param(0.5, -1, id="time-going-back"),
        ],
    )
    def test_an_impossible_answer_is_refused(
        self, score: float, elapsed_s: float
    ) -> None:
        with pytest.raises(ValueError, match="invalid_failure_observation"):
            Evidence().observe(score, elapsed_s=elapsed_s)


class TestSuspicious:
    @pytest.mark.parametrize("sensitivity", list(FailureSensitivity))
    def test_a_failure_that_stays_raises_within_four_minutes(
        self, quiet_print: Evidence, sensitivity: FailureSensitivity
    ) -> None:
        assert watch(quiet_print, 0.7, minutes=4).suspicious(sensitivity)

    @pytest.mark.parametrize("sensitivity", list(FailureSensitivity))
    def test_one_certain_photo_is_not_enough(
        self, quiet_print: Evidence, sensitivity: FailureSensitivity
    ) -> None:
        assert not quiet_print.observe(1.0, elapsed_s=15).suspicious(sensitivity)

    def test_nothing_is_raised_while_the_print_starts(self) -> None:
        starting = watch(Evidence(), 1.0, minutes=WARM_UP_S / 60 - 0.5)

        assert not starting.suspicious(FailureSensitivity.HIGH)

    def test_a_failure_from_the_start_is_raised_after_the_warm_up(self) -> None:
        assert watch(Evidence(), 1.0, minutes=WARM_UP_S / 60).suspicious(NORMAL)

    def test_what_the_camera_always_sees_is_not_a_failure(self) -> None:
        cluttered = watch(Evidence(), 0.3, minutes=60)

        assert not cluttered.suspicious(FailureSensitivity.HIGH)

    def test_a_weak_signal_raises_only_on_high_sensitivity(
        self, quiet_print: Evidence
    ) -> None:
        weak = watch(quiet_print, 0.4, minutes=4)

        assert [weak.suspicious(level) for level in FailureSensitivity] == [
            False,
            False,
            True,
        ]


class TestDismiss:
    def test_the_same_picture_does_not_raise_again(self, quiet_print: Evidence) -> None:
        dismissed = watch(quiet_print, 0.7, minutes=4).dismiss()

        assert not watch(dismissed, 0.7, minutes=30).suspicious(NORMAL)

    def test_a_clearly_worse_picture_raises_again(self, quiet_print: Evidence) -> None:
        dismissed = watch(quiet_print, 0.4, minutes=4).dismiss()

        assert watch(dismissed, 1.0, minutes=5).suspicious(NORMAL)
