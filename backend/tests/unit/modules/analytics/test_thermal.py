"""Summarized temperatures retain unknown observations and sampling gaps."""

from datetime import UTC, datetime, timedelta

from app.modules.analytics.thermal import summarize

_START = datetime(2026, 1, 1, tzinfo=UTC)


class TestPrintThermalSummary:
    def test_summarizes_a_partially_observed_print(self):
        end = _START + timedelta(seconds=10)
        result = summarize(
            7,
            _START,
            end,
            200,
            60,
            [
                (_START, 190, None, None, 5),
                (end, 210, 60, None, 5),
            ],
            interval_seconds=5,
        )

        assert (result.samples, result.missed_samples) == (2, 1)
        assert (
            result.nozzle_peak_c,
            result.nozzle_mean_c,
            result.nozzle_mean_deviation_c,
        ) == (210, 200, 10)
        assert result.nozzle_heatup_seconds == 10
        assert result.bed_mean_c == 60
        assert result.chamber_mean_c is None

    def test_does_not_invent_temperatures_without_samples(self):
        end = _START + timedelta(seconds=5)
        result = summarize(7, _START, end, 200, None, [], interval_seconds=5)

        assert (result.samples, result.missed_samples) == (0, 2)
        assert result.nozzle_mean_c is None
        assert result.nozzle_heatup_seconds is None

    def test_counts_missed_samples_at_the_interval_the_print_was_sampled_at(self):
        end = _START + timedelta(seconds=90)
        readings = [
            (_START + timedelta(seconds=at), 200, 60, None, 30) for at in (0, 60)
        ]

        result = summarize(7, _START, end, 200, 60, readings, interval_seconds=5)

        # Occurrences at 0, 30, 60 and 90 s; the 30 s and 90 s samples are missing.
        assert (result.samples, result.missed_samples) == (2, 2)

    def test_counts_a_print_without_readings_at_the_current_interval(self):
        end = _START + timedelta(seconds=60)

        result = summarize(7, _START, end, 200, None, [], interval_seconds=30)

        assert (result.samples, result.missed_samples) == (0, 3)

    def test_counts_readings_across_an_interval_change_by_the_time_they_cover(self):
        end = _START + timedelta(seconds=60)
        readings = [
            *(
                (_START + timedelta(seconds=at), 200, 60, None, 5)
                for at in range(0, 30, 5)
            ),
            (_START + timedelta(seconds=30), 200, 60, None, 30),
            (_START + timedelta(seconds=60), 200, 60, None, 30),
        ]

        result = summarize(7, _START, end, 200, 60, readings, interval_seconds=30)

        # Six 5 s readings cover the first 30 s: nothing is missing.
        assert (result.samples, result.missed_samples) == (8, 0)
