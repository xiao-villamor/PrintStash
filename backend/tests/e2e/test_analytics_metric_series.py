"""Calendar-series metrics reconcile with committed jobs through the API."""

from datetime import datetime

import pytest
from pydantic import SecretStr

from app.core.config import _overlay
from app.db.models import JobKind, PrintJobState
from app.modules.work import nudge
from tests.factories import build_file, build_model, build_print_job, build_printer


class TestBusinessCalendarSeries:
    @pytest.mark.asyncio
    async def test_returns_calendar_metric_coverage(
        self, api, superuser_headers, e2e_db, work_engine, monkeypatch, tmp_path
    ):
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        printer = build_printer(e2e_db)
        file = build_file(e2e_db, build_model(e2e_db))
        for state, minute, grams, cost in (
            (PrintJobState.COMPLETED, 2, 100, 2),
            (PrintJobState.FAILED, 3, None, None),
            (PrintJobState.CANCELLED, 4, None, None),
        ):
            build_print_job(
                e2e_db,
                file,
                printer=printer,
                state=state,
                finished_at=datetime(2026, 3, 28, 23, minute),
                filament_g_effective=grams,
                cost=cost,
            )
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

        for metric, expected in {
            "print_outcomes": {
                state: {"value": 1, "n": 1}
                for state in ("completed", "failed", "cancelled")
            },
            "success_rate": {
                "success_rate": {"numerator": 1, "denominator": 2, "n": 2}
            },
            "print_cost": {"total_cost": {"value": 2, "n": 1}},
            "print_filament_kg": {"filament_kg": {"value": 0.1, "n": 1}},
        }.items():
            response = await api.get(
                f"/api/v1/analytics/metrics/{metric}/series",
                params={
                    "tz": "Europe/Madrid",
                    "printer_id": printer.id,
                    "step": "week",
                    "week_start": 6,
                },
                headers=superuser_headers,
            )

            assert response.status_code == 200, response.text
            result = response.json()
            assert result["tz"] == "Europe/Madrid"
            assert result["step"] == "week"
            assert result["coverage"] == [3]
            assert result["as_of"] is not None
            assert result["rows"] == [
                {"keys": {"bucket": "2026-03-29"}, "n": 3, "values": expected}
            ]
