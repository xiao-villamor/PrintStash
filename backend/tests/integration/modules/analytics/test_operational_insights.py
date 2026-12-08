"""Operational findings require measured idle time and known spool inventory."""

import json
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from app.core.telemetry_sampling import TelemetryInterval
from app.core.time import ensure_utc, utcnow
from app.db.models import DerivativeKind, FileType, InsightKind, PrintJobState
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
from app.modules.printing.spoolman import SpoolmanError, SpoolmanFailure
from tests.factories import (
    build_derivative,
    build_file,
    build_material_requirement,
    build_model,
    build_print_job,
    build_printer,
)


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
            interval=TelemetryInterval.SECONDS_5,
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


class TestFleetQueueMatching:
    def test_ignores_a_queue_no_live_printer_can_take(self, db_session, tmp_path):
        build_printer(db_session, group="workshop")
        build_print_job(
            db_session,
            build_file(db_session, build_model(db_session)),
            state=PrintJobState.QUEUED,
            target_group="office",
            created_at=utcnow() - timedelta(minutes=10),
        )

        report = evaluate_operations(db_session, tmp_path / "ledger.duckdb")

        assert report.findings == []


@pytest.fixture
def spoolman(db_session, monkeypatch):
    """Enable Spoolman and answer its inventory with the given records."""
    runtime_config.set_spoolman_config(db_session, base_url="http://spoolman.local")
    runtime_config.set_spoolman_enabled(db_session, True)
    client = AsyncMock()
    monkeypatch.setattr(
        "app.modules.analytics.operational_insights.get_spoolman_client",
        lambda _session: client,
    )

    def answer(*records):
        client.list_spools.return_value = list(records)
        return client

    return answer


def _queue(db_session, file, *, plate_index=None, spool_id=7):
    build_print_job(
        db_session,
        file,
        state=PrintJobState.QUEUED,
        spool_id=spool_id,
        plate_index=plate_index,
    )


class TestSpoolShortageEvidence:
    def test_evaluates_an_empty_spool_queue(self, db_session, tmp_path, spoolman):
        spoolman({"id": 7, "remaining_weight": 1})

        report = evaluate_operations(db_session, tmp_path / "ledger.duckdb")

        assert InsightKind.SPOOL_SHORTAGE in report.evaluated
        assert report.findings == []

    def test_skips_a_queue_beyond_the_evaluation_limit(
        self, db_session, tmp_path, spoolman, monkeypatch
    ):
        monkeypatch.setattr(
            "app.modules.analytics.operational_insights.SPOOL_JOB_LIMIT", 1
        )
        file = build_file(
            db_session, build_model(db_session), metadata={"filament_weight_g": 60}
        )
        for _ in range(2):
            _queue(db_session, file)
        spoolman({"id": 7, "remaining_weight": 1})

        report = evaluate_operations(db_session, tmp_path / "ledger.duckdb")

        assert InsightKind.SPOOL_SHORTAGE not in report.evaluated
        assert report.findings == []

    def test_skips_the_evaluation_when_spoolman_fails(
        self, db_session, tmp_path, spoolman
    ):
        file = build_file(
            db_session, build_model(db_session), metadata={"filament_weight_g": 60}
        )
        _queue(db_session, file)
        spoolman().list_spools.side_effect = SpoolmanError(
            "unreachable", code=SpoolmanFailure.UNREACHABLE
        )

        report = evaluate_operations(db_session, tmp_path / "ledger.duckdb")

        assert InsightKind.SPOOL_SHORTAGE not in report.evaluated

    def test_uses_the_queued_plate_of_a_container(self, db_session, tmp_path, spoolman):
        file = build_file(
            db_session,
            build_model(db_session),
            file_type=FileType.THREE_MF,
            filename="plates.3mf",
        )
        build_derivative(
            db_session,
            file,
            DerivativeKind.METADATA,
            output_json=json.dumps(
                {
                    "plate_metadata": [
                        {"number": 1, "metadata": {"filament_weight_g": 10}},
                        {"number": 2, "metadata": {"filament_weight_g": 80}},
                    ]
                }
            ),
        )
        for _ in range(2):
            _queue(db_session, file, plate_index=2)
        spoolman({"id": 7, "remaining_weight": 100})

        [row] = evaluate_operations(db_session, tmp_path / "ledger.duckdb").findings

        assert row.evidence == SpoolShortageEvidence(
            spool_id=7, queued=2, required_grams=160, remaining_grams=100
        )

    def test_withholds_a_multi_material_estimate(self, db_session, tmp_path, spoolman):
        file = build_file(
            db_session, build_model(db_session), metadata={"filament_weight_g": 500}
        )
        for tool in (0, 1):
            build_material_requirement(db_session, file, tool_index=tool)
        _queue(db_session, file)
        spoolman({"id": 7, "remaining_weight": 1})

        report = evaluate_operations(db_session, tmp_path / "ledger.duckdb")

        assert report.findings == []

    def test_ignores_malformed_inventory_records(self, db_session, tmp_path, spoolman):
        file = build_file(
            db_session, build_model(db_session), metadata={"filament_weight_g": 60}
        )
        _queue(db_session, file)
        spoolman({"id": 0}, {"id": 7, "remaining_weight": 10})

        [row] = evaluate_operations(db_session, tmp_path / "ledger.duckdb").findings

        assert row.evidence.spool_id == 7
