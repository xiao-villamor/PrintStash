"""Operational findings require measured idle time and known spool inventory."""

from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from app.core.time import ensure_utc, utcnow
from app.db.models import InsightKind, PrintJobState
from app.modules.administration import runtime_config
from app.modules.analytics.operational_insights import (
    IdlePrinterEvidence,
    SpoolShortageEvidence,
    evaluate_operations,
)
from app.modules.analytics.telemetry import (
    TelemetryPrinterState,
    TelemetrySample,
    append_duckdb,
)
from tests.factories import build_file, build_model, build_print_job, build_printer


class TestFleetImbalance:
    @pytest.mark.parametrize("gap", [False, True])
    def test_requires_continuous_idle_coverage(
        self, db_session, tmp_path, monkeypatch, gap
    ):
        now = utcnow().replace(microsecond=0)
        monkeypatch.setattr(
            "app.modules.analytics.operational_insights.utcnow", lambda: now
        )
        printer = build_printer(db_session)
        file = build_file(db_session, build_model(db_session))
        build_print_job(
            db_session,
            file,
            printer=printer,
            state=PrintJobState.QUEUED,
            created_at=now - timedelta(minutes=10),
        )
        path = tmp_path / "ledger.duckdb"
        append_duckdb(
            path,
            [
                TelemetrySample(
                    printer.id,
                    ensure_utc(now - timedelta(seconds=seconds)),
                    TelemetryPrinterState.IDLE,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                )
                for seconds in range(5, 36, 5)
                if not gap or seconds != 20
            ],
            None,
        )

        results = evaluate_operations(db_session, path)

        if gap:
            assert results.findings == []
        else:
            [row] = results.findings
            assert row.printer_id == printer.id
            assert row.evidence == IdlePrinterEvidence(
                queued=1, observed_idle_seconds=30
            )


class TestSpoolShortage:
    @pytest.mark.parametrize("remaining", [None, 90, 150])
    def test_compares_selected_spool_with_total_queued_grams(
        self, db_session, tmp_path, monkeypatch, remaining
    ):
        file = build_file(
            db_session, build_model(db_session), metadata={"filament_weight_g": 60}
        )
        for _ in range(2):
            build_print_job(db_session, file, state=PrintJobState.QUEUED, spool_id=7)
        runtime_config.set_spoolman_config(db_session, base_url="http://spoolman.local")
        runtime_config.set_spoolman_enabled(db_session, True)
        client = AsyncMock()
        client.list_spools.return_value = [{"id": 7, "remaining_weight": remaining}]
        monkeypatch.setattr(
            "app.modules.analytics.operational_insights.get_spoolman_client",
            lambda _session: client,
        )

        report = evaluate_operations(db_session, tmp_path / "ledger.duckdb")

        assert InsightKind.SPOOL_SHORTAGE in report.evaluated
        if remaining == 90:
            [row] = report.findings
            assert row.evidence == SpoolShortageEvidence(
                spool_id=7, queued=2, required_grams=120, remaining_grams=90
            )
        else:
            assert report.findings == []
