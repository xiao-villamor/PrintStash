"""Administrative fleet history reconciles buckets against telemetry and maintenance."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr

from app.core.config import _overlay
from app.core.telemetry_sampling import TelemetryInterval
from app.db.models import JobKind
from app.modules.analytics.telemetry import TelemetryPrinterState as State
from app.modules.analytics.telemetry import TelemetrySample, append_duckdb
from app.modules.work import nudge
from tests.factories.printers import build_printer


class TestFleetAnalyticsHistory:
    @pytest.mark.asyncio
    async def test_reports_utilization_by_hour(
        self, api, superuser_headers, e2e_db, work_engine, monkeypatch, tmp_path
    ):
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        printer = build_printer(e2e_db)
        hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(
            hours=2
        )
        for start, end in [(2, 4), (3, 5)]:
            response = await api.post(
                f"/api/v1/fleet/printers/{printer.id}/maintenance-windows",
                headers=superuser_headers,
                json={
                    "starts_at": (hour + timedelta(seconds=start)).isoformat(),
                    "ends_at": (hour + timedelta(seconds=end)).isoformat(),
                },
            )
            assert response.status_code == 201, response.text

        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        append_duckdb(
            tmp_path / "analytics.duckdb",
            [
                TelemetrySample(
                    printer.id,
                    hour + timedelta(seconds=i),
                    state,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                )
                for i, state in (
                    (0, State.PRINTING),
                    (5, State.IDLE),
                    (10, State.OFFLINE),
                )
            ],
            None,
            interval=TelemetryInterval.SECONDS_5,
        )
        response = await api.get(
            "/api/v1/analytics/fleet/history", headers=superuser_headers
        )

        assert response.status_code == 200, response.text
        result = response.json()
        [row] = result["rows"]
        index = result["t"].index(hour.isoformat().replace("+00:00", "Z"))
        assert row["utilization"][index] == {
            "printing_seconds": 2,
            "available_seconds": 7,
            "rate": 2 / 7,
        }
        assert any(interval["state"] == "offline" for interval in row["state"])

    @pytest.mark.asyncio
    async def test_orders_live_printers_by_name_then_id(
        self, api, superuser_headers, e2e_db, work_engine, monkeypatch, tmp_path
    ):
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        build_printer(e2e_db, "Beta", id=1)
        build_printer(e2e_db, "Alpha", id=3)
        build_printer(e2e_db, "Alpha", id=2)
        build_printer(e2e_db, "Alpha", trashed=True)
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

        response = await api.get(
            "/api/v1/analytics/fleet/history", headers=superuser_headers
        )

        assert response.status_code == 200, response.text
        assert [row["printer_id"] for row in response.json()["rows"]] == [2, 3, 1]
