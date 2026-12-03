"""Summarized temperatures retain unknown observations and sampling gaps."""

from datetime import UTC, datetime, timedelta

from app.modules.analytics.thermal import summarize

_START = datetime(2026, 1, 1, tzinfo=UTC)


class TestPrintThermalSummary:
    def test_summarizes_measurements_and_missing_intervals(self):
        end = _START + timedelta(seconds=10)
        result = summarize(
            7,
            _START,
            end,
            200,
            60,
            [
                (_START, 190, None, None),
                (end, 210, 60, None),
            ],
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
        result = summarize(7, _START, end, 200, None, [])

        assert (result.samples, result.missed_samples) == (0, 2)
        assert result.nozzle_mean_c is None
        assert result.nozzle_heatup_seconds is None
