"""Scheduled telemetry persists provider samples in the configured ledger."""

from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from printstash_core.printers import Capability
from printstash_core.printers.models import ProviderCapabilities, ProviderError
from pydantic import SecretStr
from sqlalchemy.exc import OperationalError

from app.core.config import _overlay
from app.core.telemetry_sampling import TelemetryInterval
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    AnalyticsTelemetryStart,
    JobKind,
    JobState,
    PrintJobState,
    PrintTelemetrySummary,
    ReconcileCursor,
)
from app.modules.administration.runtime_config import get_config
from app.modules.analytics import telemetry_jobs
from app.modules.analytics.duckdb_projection import connect
from app.modules.analytics.telemetry import append_duckdb, from_snapshot
from app.modules.work import nudge
from app.modules.work.contracts import JobOutcome, PassSubmission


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


def _recovery(at):
    ctx = Mock(
        subject_key=f"{JobKind.ANALYTICS_TELEMETRY.value}@{at.isoformat()}", attempt=2
    )
    ctx.cancelled.return_value = False
    return ctx


class TestRecoveredTelemetry:
    @pytest.mark.parametrize("ledger", ["absent", "projection", "other_slot"])
    def test_expired_recovery_leaves_an_unobserved_interval_empty(
        self, db_session, make_printer, telemetry_path, provider_for, ledger
    ):
        printer = make_printer()
        provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(return_value={"extruder": {"temperature": 215}}),
        )
        slot = utcnow() - timedelta(minutes=10)
        if ledger == "projection":
            with connect(telemetry_path) as engine:
                engine.execute("CREATE TABLE unrelated (id INTEGER)")
        if ledger == "other_slot":
            append_duckdb(
                telemetry_path,
                [from_snapshot(printer.id, slot - timedelta(seconds=30), None, None)],
                None,
                interval=TelemetryInterval.SECONDS_30,
            )
        ctx = _recovery(slot)

        telemetry_jobs.definition().steps[0].fn(ctx)

        if ledger == "absent":
            assert not telemetry_path.exists()
        else:
            with connect(telemetry_path) as engine:
                if ledger == "projection":
                    assert engine.execute(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'main'"
                    ).fetchall() == [("unrelated",)]
                else:
                    assert engine.execute(
                        "SELECT sampled_at FROM printer_telemetry"
                    ).fetchall() == [
                        ((slot - timedelta(seconds=30)).replace(tzinfo=None),)
                    ]
        assert db_session.get(AnalyticsTelemetryStart, 1) is None
        ctx.finish.assert_called_once_with(
            JobOutcome.CANCELLED, error="telemetry_occurrence_expired"
        )

    @pytest.mark.parametrize("retire", [False, True], ids=["live", "retired"])
    @pytest.mark.parametrize("age", [0, 600], ids=["current", "expired"])
    def test_a_recovered_commit_repairs_the_first_sample_marker(
        self, db_session, make_printer, telemetry_path, provider_for, age, retire
    ):
        printer = make_printer()
        later = make_printer()
        for item in (printer, later):
            provider_for[item.id] = Mock(
                capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
                query_status=AsyncMock(return_value={"extruder": {"temperature": 215}}),
            )
        slot = utcnow() - timedelta(seconds=age)
        append_duckdb(
            telemetry_path,
            [from_snapshot(printer.id, slot, None, None)],
            None,
            interval=TelemetryInterval.SECONDS_30,
        )
        if retire:
            for item in (printer, later):
                item.deleted_at = utcnow()
                db_session.add(item)
            db_session.commit()
        ctx = _recovery(slot)

        telemetry_jobs.definition().steps[0].fn(ctx)

        with connect(telemetry_path) as engine:
            assert engine.execute(
                "SELECT printer_id, sampled_at, state, nozzle_c FROM printer_telemetry"
            ).fetchall() == [(printer.id, slot.replace(tzinfo=None), "offline", None)]
        assert (
            ensure_utc(db_session.get_one(AnalyticsTelemetryStart, 1).sampled_at)
            == slot
        )
        ctx.nudge.assert_called_once_with(JobKind.ANALYTICS_TELEMETRY_SUMMARY)

    def test_a_retention_only_retry_keeps_its_original_cutoff(
        self, db_session, telemetry_path, provider_for
    ):
        slot = utcnow() - timedelta(minutes=10)
        ctx = _recovery(slot)

        telemetry_jobs.definition().steps[0].fn(ctx)

        with connect(telemetry_path) as engine:
            assert engine.execute(
                "SELECT pruned_at FROM printer_telemetry_retention"
            ).fetchall() == [(slot.replace(tzinfo=None),)]
        assert db_session.get(AnalyticsTelemetryStart, 1) is None
        ctx.finish.assert_not_called()
        ctx.nudge.assert_not_called()

    def test_recovery_within_the_interval_records_live_status(
        self, db_session, make_printer, telemetry_path, provider_for
    ):
        printer = make_printer()
        provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(return_value={"extruder": {"temperature": 215}}),
        )
        slot = utcnow()
        ctx = _recovery(slot)

        telemetry_jobs.definition().steps[0].fn(ctx)

        with connect(telemetry_path) as engine:
            assert engine.execute(
                "SELECT printer_id, sampled_at, nozzle_c FROM printer_telemetry"
            ).fetchall() == [(printer.id, slot.replace(tzinfo=None), 215)]

    def test_withdrawal_prevents_recovery_publication(
        self, db_session, make_printer, telemetry_path, provider_for
    ):
        printer = make_printer()
        provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(return_value={}),
        )
        slot = utcnow() - timedelta(minutes=10)
        append_duckdb(
            telemetry_path,
            [from_snapshot(printer.id, slot, None, None)],
            None,
            interval=TelemetryInterval.SECONDS_30,
        )
        ctx = _recovery(slot)
        ctx.cancelled.return_value = True

        telemetry_jobs.definition().steps[0].fn(ctx)

        assert db_session.get(AnalyticsTelemetryStart, 1) is None
        ctx.nudge.assert_not_called()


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

    def test_skips_empty_summary_discovery(
        self,
        db_session,
        telemetry_path,
        make_printer,
        provider_for,
        work_engine,
    ):
        printer = make_printer()
        provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(return_value={}),
        )
        db_session.add(AnalyticsTelemetryStart(sampled_at=utcnow() - timedelta(days=1)))
        db_session.commit()

        nudge(JobKind.ANALYTICS_TELEMETRY)
        work_engine.drain()

        with connect(telemetry_path) as engine:
            assert engine.execute(
                "SELECT printer_id FROM printer_telemetry"
            ).fetchall() == [(printer.id,)]
        assert not any(
            isinstance(queued.submission, PassSubmission)
            and queued.submission.source is JobKind.ANALYTICS_TELEMETRY_SUMMARY
            for queued in work_engine.executions.values()
        )

    def test_failed_summary_probe_falls_back_to_discovery(
        self, db_session, telemetry_path, make_printer, provider_for, monkeypatch
    ):
        printer = make_printer()
        provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(return_value={}),
        )
        db_session.add(AnalyticsTelemetryStart(sampled_at=utcnow() - timedelta(days=1)))
        db_session.commit()
        ctx = Mock(
            attempt=1,
            subject_key=f"{JobKind.ANALYTICS_TELEMETRY.value}@{utcnow().isoformat()}",
        )
        ctx.cancelled.return_value = False
        probe = Mock(
            side_effect=OperationalError("pending", {}, OSError("read failed"))
        )
        monkeypatch.setattr(telemetry_jobs, "summary_needs_pass", probe)

        telemetry_jobs.definition().steps[0].fn(ctx)

        ctx.nudge.assert_called_once_with(JobKind.ANALYTICS_TELEMETRY_SUMMARY)
        with connect(telemetry_path) as engine:
            assert engine.execute(
                "SELECT printer_id FROM printer_telemetry"
            ).fetchall() == [(printer.id,)]

    def test_wakes_a_summary_for_a_completed_print(
        self,
        db_session,
        make_model,
        make_file,
        make_printer,
        make_print_job,
        telemetry_path,
        provider_for,
        work_engine,
    ):
        printer = make_printer()
        provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(return_value={}),
        )
        start = utcnow() - timedelta(days=1)
        db_session.add(AnalyticsTelemetryStart(sampled_at=start))
        db_session.commit()
        job = make_print_job(
            make_file(make_model()),
            printer=printer,
            state=PrintJobState.COMPLETED,
            started_at=start,
            finished_at=start + timedelta(seconds=30),
        )

        nudge(JobKind.ANALYTICS_TELEMETRY)
        work_engine.drain()

        assert db_session.get(PrintTelemetrySummary, job.id) is not None

    def test_keeps_the_repair_pass_for_an_interrupted_summary(
        self,
        db_session,
        telemetry_path,
        make_printer,
        provider_for,
        make_job,
    ):
        printer = make_printer()
        provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(return_value={}),
        )
        db_session.add(AnalyticsTelemetryStart(sampled_at=utcnow() - timedelta(days=1)))
        db_session.commit()
        make_job(
            kind=JobKind.ANALYTICS_TELEMETRY_SUMMARY,
            state=JobState.INTERRUPTED,
            subject="42",
        )
        ctx = Mock(
            attempt=1,
            subject_key=f"{JobKind.ANALYTICS_TELEMETRY.value}@{utcnow().isoformat()}",
        )
        ctx.cancelled.return_value = False

        telemetry_jobs.definition().steps[0].fn(ctx)

        ctx.nudge.assert_called_once_with(JobKind.ANALYTICS_TELEMETRY_SUMMARY)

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
            attempt=1,
            subject_key=f"{JobKind.ANALYTICS_TELEMETRY.value}@{utcnow().isoformat()}",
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

    @pytest.mark.parametrize(
        ("enabled", "present", "interval"),
        [
            *((True, True, cadence) for cadence in TelemetryInterval),
            (False, True, TelemetryInterval.SECONDS_5),
            (True, False, TelemetryInterval.SECONDS_5),
        ],
    )
    def test_settlement_never_probes_the_analytics_store(
        self,
        db_session,
        make_printer,
        telemetry_path,
        monkeypatch,
        enabled,
        present,
        interval,
    ):
        if present:
            make_printer()
        _choose(db_session, enabled=enabled, interval=interval)
        last = utcnow().replace(minute=0, second=0, microsecond=0)
        db_session.add(
            ReconcileCursor(source=JobKind.ANALYTICS_TELEMETRY, last_occurrence_at=last)
        )
        db_session.commit()

        def unavailable():
            pytest.fail("storage lookup under the settlement writer")

        monkeypatch.setattr(telemetry_jobs, "configured_analytics", unavailable)
        monkeypatch.setattr(
            "app.modules.analytics.telemetry_sampling.configured_analytics", unavailable
        )
        source = telemetry_jobs.definition().source
        due = source.covered_until(db_session, now=last + timedelta(seconds=1))

        if not enabled:
            assert due is None
        else:
            assert due == last + timedelta(
                seconds=interval.seconds if present else 3600
            )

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
