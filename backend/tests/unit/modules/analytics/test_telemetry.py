"""Preserve missing readings and distinguish offline from idle."""

from datetime import UTC, datetime

import pytest
from printstash_core.printers.models import (
    PrinterSnapshot,
    PrintSnapshot,
    TemperatureSnapshot,
)

from app.core.telemetry_sampling import TelemetryInterval
from app.modules.analytics.telemetry import TelemetryPrinterState, from_snapshot
from app.modules.work.sources import latest_occurrence, next_occurrence

_INSTANT = datetime(2026, 2, 1, 0, 0, 7, tzinfo=UTC)


class TestTelemetrySample:
    @pytest.mark.parametrize(
        ("temperatures", "expected"),
        [
            ({"chamber": 31}, 31),
            ({"chamber": 31, "temperature_sensor chamber": 0}, 0),
            ({"temperature_sensor cabinet": 32}, None),
            ({"temperature_sensor chamber": float("inf")}, None),
        ],
        ids=["typed-legacy", "canonical-zero", "other-sensor", "nonfinite"],
    )
    def test_selects_the_chamber_sensor(self, temperatures, expected):
        snapshot = PrinterSnapshot(
            temperatures={
                key: TemperatureSnapshot(value) for key, value in temperatures.items()
            }
        )

        assert from_snapshot(1, _INSTANT, snapshot, None).chamber_c == expected

    def test_records_offline_as_missing_measurements(self):
        sample = from_snapshot(1, _INSTANT, None, 2)

        assert sample.state is TelemetryPrinterState.OFFLINE
        assert sample.print_job_id is None
        assert sample.nozzle_c is None

    def test_uses_the_current_print_snapshot(self):
        snapshot = PrinterSnapshot(
            print=PrintSnapshot(state="printing", progress=0.25),
            temperatures={
                "extruder": TemperatureSnapshot(215),
                "heater_bed": TemperatureSnapshot(60),
            },
            fan_speed=0,
        )

        sample = from_snapshot(1, _INSTANT, snapshot, 2)

        assert sample.state is TelemetryPrinterState.PRINTING
        assert (
            sample.print_job_id,
            sample.nozzle_c,
            sample.bed_c,
            sample.chamber_c,
        ) == (2, 215, 60, None)
        assert (sample.progress, sample.fan) == (0.25, 0)


class TestTelemetryCadence:
    @pytest.mark.parametrize(
        ("interval", "latest", "following"),
        [
            (
                TelemetryInterval.SECONDS_5,
                _INSTANT.replace(second=5),
                _INSTANT.replace(second=10),
            ),
            (
                TelemetryInterval.SECONDS_15,
                _INSTANT.replace(second=0),
                _INSTANT.replace(second=15),
            ),
            (
                TelemetryInterval.SECONDS_30,
                _INSTANT.replace(second=0),
                _INSTANT.replace(second=30),
            ),
            (
                TelemetryInterval.SECONDS_60,
                _INSTANT.replace(second=0),
                _INSTANT.replace(minute=1, second=0),
            ),
        ],
    )
    def test_samples_on_boundaries_of_the_chosen_interval(
        self, interval, latest, following
    ):
        assert latest_occurrence(interval.cron, now=_INSTANT) == latest
        assert next_occurrence(interval.cron, now=_INSTANT) == following


class TestTemperatureBands:
    @pytest.mark.parametrize("interval", list(TelemetryInterval))
    def test_raw_bands_are_never_narrower_than_the_interval(self, interval):
        from datetime import timedelta

        from app.modules.analytics.telemetry_series import SeriesWindow

        window = SeriesWindow.for_range(
            _INSTANT, _INSTANT + timedelta(minutes=10), interval=interval
        )

        assert window.step == interval.seconds
