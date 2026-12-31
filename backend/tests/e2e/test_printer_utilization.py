"""Printer utilization reconciles live Fleet maintenance with sampled states."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr

from app.core.config import _overlay
from app.core.telemetry_sampling import TelemetryInterval
from app.db.models import JobKind
from app.modules.analytics.metric_catalog import MetricKind
from app.modules.analytics.metric_reads import (
    Measurement,
    MetricFilters,
    MetricReport,
    Rate,
)
from app.modules.analytics.reads import catalog_metric
from app.modules.analytics.telemetry import TelemetryPrinterState as State
from app.modules.analytics.telemetry import TelemetrySample, append_duckdb
from app.modules.work import nudge
from tests.factories.identity import build_user
from tests.factories.printers import build_printer

_START = datetime(2026, 3, 1, tzinfo=UTC)


def _at(seconds: int) -> datetime:
    return _START + timedelta(seconds=seconds)


class TestPrinterUtilization:
    @pytest.mark.asyncio
    async def test_counts_the_union_of_maintenance_with_online_time(
        self, api, superuser_headers, e2e_db, work_engine, monkeypatch, tmp_path
    ):
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        admin = build_user(e2e_db, superuser=True)
        printer = build_printer(e2e_db)
        path = f"/api/v1/fleet/printers/{printer.id}/maintenance-windows"
        for start, end in [(3, 8), (4, 6), (7, 22)]:
            response = await api.post(
                path,
                headers=superuser_headers,
                json={
                    "starts_at": _at(start).isoformat(),
                    "ends_at": _at(end).isoformat(),
                },
            )
            assert response.status_code == 201, response.text

        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        append_duckdb(
            tmp_path / "analytics.duckdb",
            [
                TelemetrySample(
                    printer.id, _at(i), state, None, None, None, None, None, None, None
                )
                for i, state in (
                    (0, State.PRINTING),
                    (5, State.PRINTING),
                    (10, State.PAUSED),
                    (15, State.OFFLINE),
                    (25, State.IDLE),
                )
            ],
            None,
            interval=TelemetryInterval.SECONDS_5,
        )
        filters = MetricFilters(start_at=_START, end_at=_at(30), printer_id=printer.id)
        report = catalog_metric(e2e_db, admin, MetricKind.PRINTER_UTILIZATION, filters)
        assert isinstance(report, MetricReport)
        [row] = report.rows
        assert row.keys == {"printer_id": printer.id}
        assert row.n == 4
        assert row.values == {
            "utilization": Rate(3, 8, 2),
            "offline_seconds": Measurement(5, 1),
            "maintenance_seconds": Measurement(12, 2),
            "unknown_seconds": Measurement(5, 1),
        }
