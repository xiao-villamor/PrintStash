"""Scheduled telemetry persists provider samples in the configured ledger."""

from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from printstash_core.printers import Capability
from printstash_core.printers.models import ProviderCapabilities, ProviderError
from pydantic import SecretStr

from app.core.config import _overlay
from app.core.telemetry_sampling import TelemetryInterval
from app.core.time import ensure_utc, utcnow
from app.db.models import AnalyticsTelemetryStart, JobKind, PrintJobState
from app.modules.administration.runtime_config import get_config
from app.modules.analytics import telemetry_jobs
from app.modules.analytics.duckdb_projection import connect
from app.modules.work import nudge


@pytest.fixture
def telemetry_path(monkeypatch, tmp_path):
    monkeypatch.setitem(_overlay, "data_root", tmp_path)
    monkeypatch.setitem(
        _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
    )
    monkeypatch.setitem(_overlay, "analytics_telemetry_enabled", True)
    return tmp_path / "analytics.duckdb"


@pytest.fixture
def provider_for(monkeypatch):
    providers = {}
    monkeypatch.setattr(
        telemetry_jobs,
        "provider_builder",
        lambda: lambda printer: providers[printer.id],
    )
    return providers


class TestTelemetrySchedule:
    def test_is_disabled_without_a_projection(self, db_session, monkeypatch):
        monkeypatch.setitem(_overlay, "analytics_telemetry_enabled", True)
        monkeypatch.setitem(_overlay, "analytics_url", SecretStr(""))

        assert (
            telemetry_jobs.definition().source.pending(
                db_session, now=utcnow(), limit=1
            )
            == []
        )

    def test_records_the_active_print_sample(
        self,
        make_printer,
        make_file,
        make_model,
        make_print_job,
        telemetry_path,
        provider_for,
        work_engine,
    ):
        printer = make_printer()
        print_job = make_print_job(
            make_file(make_model()), printer=printer, state=PrintJobState.PRINTING
        )
        provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(
                return_value={
                    "print_stats": {"state": "printing"},
                    "extruder": {"temperature": 215},
                }
            ),
        )

        nudge(JobKind.ANALYTICS_TELEMETRY)
        work_engine.drain()

        with connect(telemetry_path) as engine:
            assert engine.execute(
                "SELECT DISTINCT printer_id, print_job_id, nozzle_c FROM printer_telemetry"
            ).fetchall() == [
                (printer.id, print_job.id, 215),
            ]

    @pytest.mark.parametrize("error", [ProviderError("unreachable"), TimeoutError()])
    def test_records_a_failed_status_query_as_offline(
        self, make_printer, telemetry_path, provider_for, work_engine, error
    ):
        printer = make_printer()
        provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(side_effect=error),
        )

        nudge(JobKind.ANALYTICS_TELEMETRY)
        work_engine.drain()

        with connect(telemetry_path) as engine:
            assert engine.execute(
                "SELECT DISTINCT state, nozzle_c FROM printer_telemetry"
            ).fetchall() == [("offline", None)]

    def test_skips_a_printer_without_live_status(
        self, db_session, make_printer, telemetry_path, provider_for, work_engine
    ):
        printer = make_printer()
        provider_for[printer.id] = Mock(capabilities=ProviderCapabilities(frozenset()))

        nudge(JobKind.ANALYTICS_TELEMETRY)
        work_engine.drain()

        with connect(telemetry_path) as engine:
            assert engine.execute(
                "SELECT count(*) FROM printer_telemetry"
            ).fetchone() == (0,)
        assert db_session.get(AnalyticsTelemetryStart, 1) is None

    def test_preserves_the_first_sample_time(
        self, db_session, make_printer, telemetry_path, provider_for, work_engine
    ):
        printer = make_printer()
        provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(return_value={}),
        )
        previous = utcnow() - timedelta(days=1)
        db_session.add(AnalyticsTelemetryStart(sampled_at=previous))
        db_session.commit()

        nudge(JobKind.ANALYTICS_TELEMETRY)
        work_engine.drain()

        with connect(telemetry_path) as engine:
            assert engine.execute(
                "SELECT DISTINCT printer_id FROM printer_telemetry"
            ).fetchall() == [(printer.id,)]
        assert (
            ensure_utc(db_session.get_one(AnalyticsTelemetryStart, 1).sampled_at)
            == previous
        )

    @pytest.mark.parametrize("enabled", [False, True])
    def test_discards_an_occurrence_when_sampling_cannot_publish(
        self, telemetry_path, monkeypatch, enabled
    ):
        monkeypatch.setitem(_overlay, "analytics_telemetry_enabled", enabled)
        ctx = Mock(
            subject_key=f"{JobKind.ANALYTICS_TELEMETRY.value}@{utcnow().isoformat()}"
        )
        ctx.cancelled.return_value = True

        telemetry_jobs.definition().steps[0].fn(ctx)

        assert not telemetry_path.exists()


def _choose(session, *, enabled: bool, interval: TelemetryInterval) -> None:
    config = get_config(session)
    config.analytics_telemetry_enabled = enabled
    config.analytics_telemetry_interval = interval
    session.add(config)
    session.commit()


def _cron(session) -> str | None:
    return telemetry_jobs.definition().source.cron(session)


class TestSamplingChoice:
    """The administrator's choice from setup or Settings drives the schedule."""

    @pytest.mark.parametrize("interval", list(TelemetryInterval))
    def test_samples_at_the_chosen_interval(
        self, db_session, make_printer, telemetry_path, interval
    ):
        make_printer()
        _choose(db_session, enabled=True, interval=interval)

        assert _cron(db_session) == interval.cron

    def test_samples_every_30_seconds_by_default(
        self, db_session, make_printer, telemetry_path
    ):
        make_printer()

        assert _cron(db_session) == TelemetryInterval.SECONDS_30.cron

    def test_only_applies_retention_hourly_without_a_printer(
        self, db_session, telemetry_path
    ):
        assert _cron(db_session) == "0 * * * *"

    def test_a_stored_choice_to_stop_overrides_the_environment(
        self, db_session, make_printer, telemetry_path
    ):
        make_printer()
        _choose(db_session, enabled=False, interval=TelemetryInterval.SECONDS_5)

        assert _cron(db_session) is None

    def test_records_the_interval_each_sample_covers(
        self, db_session, make_printer, telemetry_path, provider_for, work_engine
    ):
        printer = make_printer()
        _choose(db_session, enabled=True, interval=TelemetryInterval.SECONDS_15)
        provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(return_value={}),
        )

        nudge(JobKind.ANALYTICS_TELEMETRY)
        work_engine.drain()

        with connect(telemetry_path) as engine:
            assert engine.execute(
                "SELECT DISTINCT cadence_seconds FROM printer_telemetry"
            ).fetchall() == [(15,)]
