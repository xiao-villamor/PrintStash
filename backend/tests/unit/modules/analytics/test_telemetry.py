"""Preserve missing readings and distinguish offline from idle."""

from datetime import UTC, datetime

from printstash_core.printers.models import (
    PrinterSnapshot,
    PrintSnapshot,
    TemperatureSnapshot,
)

from app.modules.analytics.telemetry import TelemetryPrinterState, from_snapshot
from app.modules.analytics.telemetry_jobs import _CADENCE
from app.modules.work.sources import latest_occurrence, next_occurrence

_INSTANT = datetime(2026, 2, 1, 0, 0, 7, tzinfo=UTC)


class TestTelemetrySample:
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
    def test_samples_on_five_second_boundaries(self):
        assert latest_occurrence(_CADENCE, now=_INSTANT).second == 5
        assert next_occurrence(_CADENCE, now=_INSTANT).second == 10
