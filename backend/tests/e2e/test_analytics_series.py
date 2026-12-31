"""An authorized printer's sampled telemetry reaches the columnar API."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr

from app.core.config import _overlay
from app.core.telemetry_sampling import TelemetryInterval
from app.modules.analytics.telemetry import TelemetryPrinterState as State
from app.modules.analytics.telemetry import TelemetrySample, append_duckdb
from tests.factories.printers import build_printer

_START = datetime(2026, 3, 1, tzinfo=UTC)


def _at(seconds: int) -> datetime:
    return _START + timedelta(seconds=seconds)


class TestTelemetrySeries:
    @pytest.mark.asyncio
    async def test_returns_rollup_series_with_explicit_coverage(
        self, api, superuser_headers, e2e_db, monkeypatch, tmp_path
    ):
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        printer = build_printer(e2e_db)
        append_duckdb(
            tmp_path / "analytics.duckdb",
            [
                TelemetrySample(
                    printer.id,
                    _at(i),
                    state,
                    None,
                    nozzle,
                    None,
                    None,
                    None,
                    fan,
                    speed,
                )
                for i, state, nozzle, fan, speed in (
                    (0, State.PRINTING, 100, 0.25, 1),
                    (5, State.PRINTING, 200, 0.5, 1.66),
                    (10, State.OFFLINE, None, None, None),
                    (300, State.IDLE, 0, 0, 0),
                    (303, State.IDLE, 1000, 1, None),
                )
            ],
            None,
            interval=TelemetryInterval.SECONDS_5,
        )

        response = await api.get(
            "/api/v1/analytics/series",
            params={
                "printer_id": printer.id,
                "series": "nozzle,fan,speed",
                "from": _START.isoformat(),
                "to": _at(24 * 3600 + 1).isoformat(),
            },
            headers=superuser_headers,
        )

        assert response.status_code == 200, response.text
        result = response.json()
        assert result["step"] == "5m"
        assert result["tier"] == "1m"
        assert result["series"]["nozzle"]["avg"][:3] == [150, 500, None]
        assert result["series"]["nozzle"]["min"][:3] == [100, 0, None]
        assert result["series"]["nozzle"]["max"][:3] == [200, 1000, None]
        assert result["series"]["fan"]["last"][:3] == [50, 100, None]
        assert result["series"]["speed"]["last"][:3] == [166, 0, None]
        assert result["series"]["speed"]["n"][:3] == [2, 1, 0]
        assert result["coverage"][:3] == [
            {"received": 2, "expected": 60},
            {"received": 2, "expected": 60},
            {"received": 0, "expected": 60},
        ]
        assert result["coverage"][-1] == {"received": 0, "expected": 1}
        assert result["partial_last"] is True
        assert result["gaps"][:2] == [
            {
                "from": "2026-03-01T00:00:10Z",
                "to": "2026-03-01T00:00:15Z",
                "reason": "offline",
            },
            {
                "from": "2026-03-01T00:00:15Z",
                "to": "2026-03-01T00:05:00Z",
                "reason": "no_data",
            },
        ]
