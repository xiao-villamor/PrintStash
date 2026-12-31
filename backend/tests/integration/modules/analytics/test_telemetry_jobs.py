"""Scheduled telemetry persists provider samples in the configured ledger."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from printstash_core.printers import Capability
from printstash_core.printers.models import ProviderCapabilities, ProviderError
from pycentauri.models import Status
from pydantic import SecretStr
from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlmodel import Session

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
from app.modules.analytics.series import SeriesName, read_series
from app.modules.analytics.telemetry import append_duckdb, from_snapshot
from app.modules.printing.elegoo_centauri import ElegooCentauriClient
from app.modules.printing.octoprint import OctoPrintClient
from app.modules.printing.printer_provider import (
    BambuLanProvider,
    ElegooCentauriProvider,
    OctoPrintProvider,
)
from app.modules.work import nudge
from app.modules.work.contracts import JobOutcome, PassSubmission
from app.modules.work.service import dispatch
from tests.fakes.mock_bambu import make_mqtt_factory
from tests.fakes.print_sim import PrintSim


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


def _subject(at, *, cadence=TelemetryInterval.SECONDS_30.value):
    key = f"{JobKind.ANALYTICS_TELEMETRY.value}@{at.isoformat()}"
    return key if cadence is None else f"{key}@{cadence}"


def _recovery(at, *, attempt=2, cadence=TelemetryInterval.SECONDS_30.value):
    ctx = Mock(subject_key=_subject(at, cadence=cadence), attempt=attempt)
    ctx.cancelled.return_value = False
    return ctx


def _bambu(chamber):
    report = {"gcode_state": "RUNNING", "nozzle_temper": 215, "bed_temper": 60}
    if chamber is not None:
        report["chamber_temper"] = chamber
    factory, _ = make_mqtt_factory(
        PrintSim(total_mm=1000, total_seconds=10, print_seconds=1),
        pushall_report={"print": report},
    )
    return BambuLanProvider(
        "printer.invalid", "00M00A000000001", "test-code", mqtt_client_factory=factory
    )


def _centauri(chamber):
    report = {"TempOfNozzle": 215, "TempOfHotbed": 60, "PrintInfo": {"Status": 13}}
    if chamber is not None:
        report["TempOfBox"] = chamber
    connection = AsyncMock()
    connection.status.return_value = Status.from_payload(report)
    client = ElegooCentauriClient(
        "printer.invalid",
        model="elegoo_centauri_carbon",
        connector=AsyncMock(return_value=connection),
    )
    return ElegooCentauriProvider(client)


class TestSamplePrinters:
    @pytest.mark.asyncio
    @pytest.mark.critical
    @pytest.mark.parametrize("provider", ["bambu", "centauri"])
    async def test_preserves_chamber_temperature_in_history(
        self, provider, make_printer, telemetry_path, monkeypatch
    ):
        build = {"bambu": _bambu, "centauri": _centauri}[provider]
        printer = make_printer()
        start = datetime(2026, 1, 1, tzinfo=UTC)
        interval = TelemetryInterval.SECONDS_30
        clock = Mock()
        monkeypatch.setattr(telemetry_jobs, "utcnow", clock)
        end = start
        for reading in (32.5, 0, None):
            at = end
            end = at + timedelta(seconds=interval.seconds)
            clock.return_value = at
            samples = await telemetry_jobs.sample_printers(
                [printer], {}, at, Mock(return_value=build(reading)), expires_at=end
            )
            append_duckdb(telemetry_path, samples, None, interval=interval, at=at)

        history = read_series(
            printer.id,
            (SeriesName.NOZZLE, SeriesName.BED, SeriesName.CHAMBER),
            start,
            end,
            "UTC",
            None,
            interval=interval,
        )
        assert history.series[SeriesName.NOZZLE].avg == [215, 215, 215]
        assert history.series[SeriesName.BED].avg == [60, 60, 60]
        gauge = history.series[SeriesName.CHAMBER]
        assert gauge.avg == gauge.min == gauge.max == [32.5, 0, None]
        assert gauge.n == [1, 1, 0]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("completion", "expected"),
        [("bad", None), ("NaN", None), (None, None), (0, 0), ("25", 0.25)],
    )
    async def test_keeps_the_fleet_sample_when_progress_is_unusable(
        self, completion, expected, make_printer, telemetry_path, monkeypatch
    ):
        def respond(request):
            if request.url.path == "/api/printer":
                return httpx.Response(
                    200,
                    json={
                        "state": {"flags": {"printing": True}},
                        "temperature": {"tool0": {"actual": 205}},
                    },
                )
            assert request.url.path == "/api/job"
            return httpx.Response(200, json={"progress": {"completion": completion}})

        first, second = make_printer(), make_printer()
        providers = {
            first.id: OctoPrintProvider(
                OctoPrintClient(
                    "http://printer.invalid",
                    api_key="test-code",
                    transport=httpx.MockTransport(respond),
                )
            ),
            second.id: _bambu(32.5),
        }
        start = datetime(2026, 1, 1, tzinfo=UTC)
        end = start + timedelta(seconds=30)
        interval = TelemetryInterval.SECONDS_30
        monkeypatch.setattr(telemetry_jobs, "utcnow", lambda: start)
        samples = await telemetry_jobs.sample_printers(
            [first, second],
            {},
            start,
            lambda printer: providers[printer.id],
            expires_at=end,
        )
        by_id = {sample.printer_id: sample for sample in samples}
        assert by_id[first.id].state == "printing"
        assert by_id[first.id].nozzle_c == 205
        assert by_id[second.id].chamber_c == 32.5
        append_duckdb(telemetry_path, samples, None, interval=interval, at=start)
        history = read_series(
            first.id, (SeriesName.PROGRESS,), start, end, "UTC", None, interval=interval
        )
        progress = history.series[SeriesName.PROGRESS]
        assert progress.last == [expected]
        assert progress.n == [int(expected is not None)]

    @pytest.mark.asyncio
    async def test_isolates_a_rejected_centauri_status(self, make_printer, monkeypatch):
        async def malformed_status():
            return Status.from_payload({"PrintInfo": {"Progress": "bad"}})

        connection = AsyncMock()
        connection.status.side_effect = malformed_status
        client = ElegooCentauriClient(
            "printer.invalid",
            model="elegoo_centauri_carbon",
            connector=AsyncMock(return_value=connection),
        )
        first, second = make_printer(), make_printer()
        providers = {first.id: ElegooCentauriProvider(client), second.id: _bambu(32.5)}
        start = datetime(2026, 1, 1, tzinfo=UTC)
        monkeypatch.setattr(telemetry_jobs, "utcnow", lambda: start)
        samples = await telemetry_jobs.sample_printers(
            [first, second],
            {},
            start,
            lambda printer: providers[printer.id],
            expires_at=start + timedelta(seconds=30),
        )
        by_id = {sample.printer_id: sample for sample in samples}
        assert by_id[first.id].state == "offline"
        assert by_id[first.id].progress is None
        assert by_id[second.id].chamber_c == 32.5
        connection.close.assert_awaited_once()


class TestRecoveredTelemetry:
    def test_another_reader_can_see_the_previous_commit_during_a_live_poll(
        self, make_printer, telemetry_path, provider_for, monkeypatch
    ):
        printer = make_printer()
        slot = utcnow()
        previous = slot - timedelta(seconds=30)
        append_duckdb(
            telemetry_path,
            [from_snapshot(printer.id, previous, None, None)],
            None,
            interval=TelemetryInterval.SECONDS_30,
        )
        monkeypatch.setattr(telemetry_jobs, "utcnow", lambda: slot)

        def latest_reading():
            with connect(telemetry_path) as reader:
                return reader.execute(
                    "SELECT sampled_at FROM printer_telemetry ORDER BY sampled_at"
                ).fetchall()

        async def query_status():
            readings = await asyncio.get_running_loop().run_in_executor(
                None, latest_reading
            )
            assert readings == [(previous.replace(tzinfo=None),)]
            return {"extruder": {"temperature": 215}}

        provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=query_status,
        )

        telemetry_jobs.definition().steps[0].fn(_recovery(slot, attempt=1))

        with connect(telemetry_path) as reader:
            assert reader.execute(
                "SELECT sampled_at, nozzle_c FROM printer_telemetry ORDER BY sampled_at"
            ).fetchall() == [
                (previous.replace(tzinfo=None), None),
                (slot.replace(tzinfo=None), 215),
            ]

    @pytest.mark.parametrize("elapsed", [4, 5, 6])
    def test_recovery_keeps_the_discovered_interval(
        self,
        db_session,
        make_printer,
        telemetry_path,
        provider_for,
        monkeypatch,
        elapsed,
    ):
        printer = make_printer()
        provider = provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(return_value={}),
        )
        _choose(db_session, enabled=True, interval=TelemetryInterval.SECONDS_5)
        definition = telemetry_jobs.definition()
        discovered_at = utcnow().replace(second=5, microsecond=0)
        (item,) = definition.source.pending(db_session, now=discovered_at, limit=1)
        assert item.occurrence_at == discovered_at
        _choose(db_session, enabled=True, interval=TelemetryInterval.SECONDS_60)
        monkeypatch.setattr(
            telemetry_jobs, "utcnow", lambda: discovered_at + timedelta(seconds=elapsed)
        )
        ctx = Mock(subject_key=item.subject_key, attempt=1)
        ctx.cancelled.return_value = False

        definition.steps[0].fn(ctx)

        if elapsed < 5:
            with connect(telemetry_path) as engine:
                assert engine.execute(
                    "SELECT printer_id, cadence_seconds FROM printer_telemetry"
                ).fetchall() == [(printer.id, 5)]
        else:
            assert not telemetry_path.exists()
            provider.query_status.assert_not_called()
            ctx.finish.assert_called_once_with(
                JobOutcome.CANCELLED, error="telemetry_occurrence_expired"
            )

    @pytest.mark.parametrize(
        "error",
        [None, ProviderError("unreachable"), TimeoutError()],
        ids=["live", "provider-error", "timeout"],
    )
    @pytest.mark.parametrize("completed_ms", [-1, 29999, 30000, 30001])
    def test_a_status_completion_obeys_the_occurrence_deadline(
        self,
        db_session,
        make_printer,
        telemetry_path,
        provider_for,
        monkeypatch,
        error,
        completed_ms,
    ):
        printer = make_printer()
        definition = telemetry_jobs.definition()
        slot = utcnow().replace(second=0, microsecond=0)
        (item,) = definition.source.pending(db_session, now=slot, limit=1)
        clock = Mock(return_value=slot + timedelta(milliseconds=29500))
        monkeypatch.setattr(telemetry_jobs, "utcnow", clock)
        wait_for = AsyncMock(wraps=telemetry_jobs.asyncio.wait_for)
        monkeypatch.setattr(telemetry_jobs.asyncio, "wait_for", wait_for)

        async def query_status():
            clock.return_value = slot + timedelta(milliseconds=completed_ms)
            if error is not None:
                raise error
            return {"extruder": {"temperature": 215}}

        provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=query_status,
        )
        ctx = Mock(subject_key=item.subject_key, attempt=1)
        ctx.cancelled.return_value = False

        definition.steps[0].fn(ctx)

        with connect(telemetry_path) as engine:
            rows = engine.execute(
                "SELECT printer_id, nozzle_c FROM printer_telemetry"
            ).fetchall()
        expected = [(printer.id, 215 if error is None else None)]
        assert rows == (expected if 0 <= completed_ms < 30000 else [])
        assert wait_for.await_args.kwargs["timeout"] == 0.5

    def test_replay_before_the_slot_cannot_poll_a_printer(
        self, make_printer, telemetry_path, provider_for, monkeypatch
    ):
        printer = make_printer()
        provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(return_value={}),
        )
        slot = utcnow()
        monkeypatch.setattr(
            telemetry_jobs, "utcnow", lambda: slot - timedelta(seconds=1)
        )
        ctx = _recovery(slot, attempt=1)

        telemetry_jobs.definition().steps[0].fn(ctx)

        provider_for[printer.id].query_status.assert_not_called()
        assert not telemetry_path.exists()
        ctx.finish.assert_called_once_with(
            JobOutcome.CANCELLED, error="telemetry_occurrence_not_due"
        )

    def test_legacy_subject_without_a_commit_cannot_sample(
        self, make_printer, telemetry_path, provider_for, monkeypatch
    ):
        printer = make_printer()
        provider = provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(return_value={}),
        )
        slot = utcnow()
        monkeypatch.setattr(
            telemetry_jobs, "utcnow", lambda: slot + timedelta(seconds=1)
        )
        ctx = _recovery(slot, attempt=1, cadence=None)

        telemetry_jobs.definition().steps[0].fn(ctx)

        assert not telemetry_path.exists()
        provider.query_status.assert_not_called()
        ctx.finish.assert_called_once_with(
            JobOutcome.CANCELLED, error="telemetry_occurrence_cadence_unknown"
        )

    @pytest.mark.parametrize("attempt", [1, 2])
    @pytest.mark.parametrize("ledger", ["absent", "projection", "other_slot"])
    def test_expired_recovery_leaves_an_unobserved_interval_empty(
        self,
        db_session,
        make_printer,
        telemetry_path,
        provider_for,
        monkeypatch,
        ledger,
        attempt,
    ):
        printer = make_printer()
        provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(return_value={"extruder": {"temperature": 215}}),
        )
        slot = utcnow() - timedelta(seconds=30)
        monkeypatch.setattr(
            telemetry_jobs, "utcnow", lambda: slot + timedelta(seconds=30)
        )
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
        ctx = _recovery(slot, attempt=attempt)

        telemetry_jobs.definition().steps[0].fn(ctx)

        provider_for[printer.id].query_status.assert_not_called()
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

    @pytest.mark.parametrize("attempt", [1, 2])
    @pytest.mark.parametrize("retire", [False, True], ids=["live", "retired"])
    @pytest.mark.parametrize(
        ("age", "cadence", "enabled"),
        [
            pytest.param(0, "30s", True, id="current"),
            pytest.param(600, "30s", True, id="expired"),
            pytest.param(600, None, True, id="legacy"),
            pytest.param(600, "30s", False, id="disabled"),
        ],
    )
    def test_a_recovered_commit_repairs_the_first_sample_marker(
        self,
        db_session,
        make_printer,
        telemetry_path,
        provider_for,
        age,
        cadence,
        enabled,
        retire,
        attempt,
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
        _choose(db_session, enabled=enabled, interval=TelemetryInterval.SECONDS_60)
        ctx = _recovery(slot, attempt=attempt, cadence=cadence)

        telemetry_jobs.definition().steps[0].fn(ctx)

        for provider in provider_for.values():
            provider.query_status.assert_not_called()
        with connect(telemetry_path) as engine:
            assert engine.execute(
                "SELECT printer_id, sampled_at, state, nozzle_c FROM printer_telemetry"
            ).fetchall() == [(printer.id, slot.replace(tzinfo=None), "offline", None)]
        assert (
            ensure_utc(db_session.get_one(AnalyticsTelemetryStart, 1).sampled_at)
            == slot
        )
        ctx.nudge.assert_called_once_with(JobKind.ANALYTICS_TELEMETRY_SUMMARY)

    def test_next_occurrence_repairs_the_marker_of_a_failed_job(
        self,
        db_session,
        make_file,
        make_job,
        make_model,
        make_print_job,
        make_printer,
        monkeypatch,
        provider_for,
        telemetry_path,
        work_engine,
    ):
        printer = make_printer()
        provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(return_value={}),
        )
        kind = JobKind.ANALYTICS_TELEMETRY
        slot = utcnow().replace(microsecond=0)
        later = slot + timedelta(hours=1)
        first = make_job(kind=kind, subject=_subject(slot))
        monkeypatch.setattr(telemetry_jobs, "utcnow", lambda: slot)

        def reject_marker(session):
            if any(isinstance(row, AnalyticsTelemetryStart) for row in session.new):
                raise OperationalError("commit", {}, OSError("marker commit failed"))

        event.listen(Session, "before_commit", reject_marker)
        try:
            dispatch(first.id, kind)
            work_engine.drain()
        finally:
            event.remove(Session, "before_commit", reject_marker)

        db_session.refresh(first)
        assert first.state is JobState.FAILED
        assert db_session.get(AnalyticsTelemetryStart, 1) is None
        with connect(telemetry_path) as engine:
            assert engine.execute(
                "SELECT sampled_at FROM printer_telemetry"
            ).fetchall() == [(slot.replace(tzinfo=None),)]

        finished = make_print_job(
            make_file(make_model()),
            printer=printer,
            state=PrintJobState.COMPLETED,
            started_at=slot,
            finished_at=slot + timedelta(minutes=1),
        )
        next_job = make_job(kind=kind, subject=_subject(later))
        monkeypatch.setattr(telemetry_jobs, "utcnow", lambda: later)
        dispatch(next_job.id, kind)
        work_engine.drain()

        assert (
            ensure_utc(db_session.get_one(AnalyticsTelemetryStart, 1).sampled_at)
            == slot
        )
        assert db_session.get(PrintTelemetrySummary, finished.id) is not None

    def test_repair_includes_the_last_live_reading_in_the_frozen_summary(
        self,
        db_session,
        make_file,
        make_model,
        make_printer,
        make_print_job,
        monkeypatch,
        provider_for,
        telemetry_path,
    ):
        from app.modules.analytics import thermal_jobs

        slot = utcnow()
        printer = make_printer()
        job = make_print_job(
            make_file(make_model()),
            printer=printer,
            state=PrintJobState.PRINTING,
            started_at=slot - timedelta(seconds=15),
        )
        job_id = job.id
        earlier = slot - timedelta(seconds=30)
        append_duckdb(
            telemetry_path,
            [from_snapshot(printer.id, earlier, None, None)],
            None,
            interval=TelemetryInterval.SECONDS_30,
        )
        monkeypatch.setattr(
            telemetry_jobs, "utcnow", lambda: slot + timedelta(seconds=2)
        )
        provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(
                return_value={
                    "print_stats": {"state": "printing"},
                    "extruder": {"temperature": 217},
                }
            ),
        )

        def run_on_spare_worker(kind):
            assert kind is JobKind.ANALYTICS_TELEMETRY_SUMMARY
            # A print can finish after the poll captured its ID, before the
            # summary worker reads it. Its last sample must already be durable.
            job.state = PrintJobState.COMPLETED
            job.finished_at = slot + timedelta(seconds=1)
            db_session.commit()
            thermal_jobs.definition().steps[0].fn(Mock(subject_key=str(job_id)))

        monkeypatch.setattr(thermal_jobs, "nudge_projection", Mock())
        ctx = _recovery(slot, attempt=1)
        # Deliver this nudge immediately, as a second periodic worker may.
        ctx.nudge.side_effect = run_on_spare_worker

        telemetry_jobs.definition().steps[0].fn(ctx)

        with connect(telemetry_path) as engine:
            assert engine.execute(
                "SELECT nozzle_c FROM printer_telemetry WHERE print_job_id = ?",
                [job_id],
            ).fetchall() == [(217,)]
        summary = db_session.get_one(PrintTelemetrySummary, job_id)
        assert (summary.samples, summary.nozzle_peak_c) == (1, 217)
        ctx.nudge.assert_called_once_with(JobKind.ANALYTICS_TELEMETRY_SUMMARY)

    @pytest.mark.parametrize(
        "cadence",
        ["retention", None, "5s"],
        ids=["hourly", "legacy", "expired-after-last-printer-retired"],
    )
    def test_retention_only_occurrence_repairs_the_marker_before_pruning(
        self, db_session, make_printer, monkeypatch, telemetry_path, cadence
    ):
        printer = make_printer()
        now = utcnow()
        first = now - timedelta(days=2)
        append_duckdb(
            telemetry_path,
            [from_snapshot(printer.id, first, None, None)],
            None,
            interval=TelemetryInterval.SECONDS_30,
        )
        printer.deleted_at = now
        db_session.commit()
        monkeypatch.setitem(_overlay, "analytics_telemetry_retention", None)
        monkeypatch.setitem(_overlay, "analytics_telemetry_retention_days", 1)
        ctx = _recovery(now, attempt=1, cadence=cadence)
        monkeypatch.setattr(
            telemetry_jobs, "utcnow", lambda: now + timedelta(seconds=5)
        )

        telemetry_jobs.definition().steps[0].fn(ctx)

        with connect(telemetry_path) as engine:
            assert (
                engine.execute("SELECT sampled_at FROM printer_telemetry").fetchall()
                == []
            )
        assert (
            ensure_utc(db_session.get_one(AnalyticsTelemetryStart, 1).sampled_at)
            == first
        )

    def test_live_status_admission_respects_the_interval_end(
        self, make_printer, monkeypatch, provider_for, telemetry_path
    ):
        printer = make_printer()
        provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(return_value={}),
        )
        slot = utcnow()
        clock = Mock(side_effect=[slot, slot + timedelta(seconds=30)])
        monkeypatch.setattr(telemetry_jobs, "utcnow", clock)

        telemetry_jobs.definition().steps[0].fn(_recovery(slot, attempt=1))

        provider_for[printer.id].query_status.assert_not_called()
        with connect(telemetry_path) as engine:
            assert (
                engine.execute("SELECT sampled_at FROM printer_telemetry").fetchall()
                == []
            )

    def test_a_retention_only_retry_keeps_its_original_cutoff(
        self, db_session, make_printer, telemetry_path, provider_for, monkeypatch
    ):
        slot = utcnow().replace(minute=0, second=0, microsecond=0)
        definition = telemetry_jobs.definition()
        (item,) = definition.source.pending(db_session, now=slot, limit=1)
        printer = make_printer()
        provider = provider_for[printer.id] = Mock(
            capabilities=ProviderCapabilities({Capability.LIVE_STATUS}),
            query_status=AsyncMock(return_value={}),
        )
        monkeypatch.setattr(
            telemetry_jobs, "utcnow", lambda: slot + timedelta(seconds=1)
        )
        ctx = Mock(subject_key=item.subject_key, attempt=1)
        ctx.cancelled.return_value = False

        definition.steps[0].fn(ctx)

        provider.query_status.assert_not_called()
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
                "SELECT DISTINCT printer_id FROM printer_telemetry"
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
            subject_key=_subject(utcnow()),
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
            subject_key=_subject(utcnow()),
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
            subject_key=_subject(utcnow()),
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
