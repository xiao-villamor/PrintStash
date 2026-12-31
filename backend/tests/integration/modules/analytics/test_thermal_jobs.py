"""A finished print receives a durable summary from its own ledger rows."""

from datetime import UTC, datetime, timedelta

import pytest
from printstash_core.printers.models import (
    PrinterSnapshot,
    PrintSnapshot,
    TemperatureSnapshot,
)
from pydantic import SecretStr

from app.core.config import _overlay
from app.core.telemetry_sampling import TelemetryInterval
from app.db.models import (
    AnalyticsTelemetryStart,
    JobKind,
    PrinterProvider,
    PrintJobState,
    PrintTelemetrySummary,
)
from app.modules.analytics.telemetry import append_duckdb, from_snapshot
from app.modules.work import nudge

_START = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def telemetry_path(monkeypatch, tmp_path):
    monkeypatch.setitem(
        _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
    )
    monkeypatch.setitem(_overlay, "data_root", tmp_path)
    monkeypatch.setitem(_overlay, "analytics_telemetry_enabled", True)
    return tmp_path / "analytics.duckdb"


class TestThermalSummaryJob:
    def test_freezes_the_summary_in_the_source_database(
        self,
        db_session,
        make_model,
        make_file,
        make_printer,
        make_print_job,
        tmp_path,
        monkeypatch,
        work_engine,
    ):
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(_overlay, "analytics_telemetry_enabled", True)
        printer = make_printer()
        job = make_print_job(
            make_file(make_model()),
            printer=printer,
            state=PrintJobState.COMPLETED,
            started_at=_START,
            finished_at=_START + timedelta(seconds=10),
        )
        snapshot = PrinterSnapshot(
            print=PrintSnapshot(state="printing"),
            temperatures={"extruder": TemperatureSnapshot(215)},
        )
        append_duckdb(
            tmp_path / "analytics.duckdb",
            [from_snapshot(printer.id, _START, snapshot, job.id)],
            90,
            interval=TelemetryInterval.SECONDS_5,
        )
        db_session.add(AnalyticsTelemetryStart(sampled_at=_START))
        db_session.commit()

        nudge(JobKind.ANALYTICS_TELEMETRY_SUMMARY)
        work_engine.drain()

        result = db_session.get_one(PrintTelemetrySummary, job.id)
        assert (result.samples, result.missed_samples, result.nozzle_peak_c) == (
            1,
            2,
            215,
        )

    @pytest.mark.parametrize(
        ("printer", "chamber"),
        [
            pytest.param(
                {
                    "provider": PrinterProvider.BAMBU_LAN,
                    "bambu_serial": "01P00A000000001",
                },
                None,
                id="bambu-without-a-sensor",
            ),
            pytest.param(
                {
                    "provider": PrinterProvider.BAMBU_LAN,
                    "bambu_serial": "00M00A000000001",
                },
                5,
                id="bambu-with-a-sensor",
            ),
            pytest.param({}, 5, id="another-provider"),
        ],
    )
    def test_ignores_chamber_samples_no_sensor_measured(
        self,
        printer,
        chamber,
        db_session,
        make_model,
        make_file,
        make_printer,
        make_print_job,
        telemetry_path,
        work_engine,
    ):
        printer = make_printer(**printer)
        job = make_print_job(
            make_file(make_model()),
            printer=printer,
            state=PrintJobState.COMPLETED,
            started_at=_START,
            finished_at=_START + timedelta(seconds=10),
        )
        snapshot = PrinterSnapshot(
            print=PrintSnapshot(state="printing"),
            temperatures={"temperature_sensor chamber": TemperatureSnapshot(5)},
        )
        append_duckdb(
            telemetry_path,
            [from_snapshot(printer.id, _START, snapshot, job.id)],
            90,
            interval=TelemetryInterval.SECONDS_5,
        )
        db_session.add(AnalyticsTelemetryStart(sampled_at=_START))
        db_session.commit()

        nudge(JobKind.ANALYTICS_TELEMETRY_SUMMARY)
        work_engine.drain()

        result = db_session.get_one(PrintTelemetrySummary, job.id)
        assert (result.chamber_peak_c, result.chamber_mean_c) == (chamber, chamber)

    def test_waits_until_telemetry_has_started(self, db_session, tmp_path, monkeypatch):
        from app.modules.analytics.thermal_jobs import ThermalSummarySource

        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(_overlay, "analytics_telemetry_enabled", True)

        assert ThermalSummarySource().pending(db_session, now=_START, limit=1) == []

    def test_skips_a_print_without_a_start_time(
        self, db_session, make_file, make_model, make_print_job, tmp_path, monkeypatch
    ):
        from unittest.mock import Mock

        from app.modules.analytics.thermal_jobs import definition

        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(_overlay, "analytics_telemetry_enabled", True)
        job = make_print_job(make_file(make_model()), state=PrintJobState.QUEUED)

        definition().steps[0].fn(Mock(subject_key=str(job.id)))

        assert db_session.get(PrintTelemetrySummary, job.id) is None
