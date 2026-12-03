"""A finished print receives a durable summary from its own ledger rows."""

from datetime import UTC, datetime, timedelta

from printstash_core.printers.models import (
    PrinterSnapshot,
    PrintSnapshot,
    TemperatureSnapshot,
)
from pydantic import SecretStr

from app.core.config import _overlay
from app.db.models import (
    AnalyticsTelemetryStart,
    JobKind,
    PrintJobState,
    PrintTelemetrySummary,
)
from app.modules.analytics.telemetry import append_duckdb, from_snapshot
from app.modules.work import nudge

_START = datetime(2026, 1, 1, tzinfo=UTC)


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
