"""How long a print took is only read from its clock when both ends were seen.

A Bambu printer measures no time. PrintStash dates such a print by when it heard of
its start and of its end, and a lost connection puts hours between the end and the
report about it. Those hours are nobody's print time: the slicer's estimate says more.
"""

from dataclasses import dataclass
from datetime import timedelta

import pytest
from sqlmodel import col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    PrinterProvider,
    PrintJob,
    PrintJobState,
    ProductionAttempt,
)
from app.modules.analytics.duckdb_metrics import DuckDBMetricReader
from app.modules.analytics.duckdb_projection import rebuild_print_projection
from app.modules.analytics.metric_catalog import MetricKind
from app.modules.analytics.metric_reads import MetricFilters, read_metric
from app.modules.library.model_views.statistics import StatsWindow, print_statistics
from app.modules.printing import dispatch_leases, production_attempts
from app.modules.printing.expenses.attempt_costs import compose_attempt
from app.modules.printing.printer_care import read_fleet_care
from app.modules.printing.production_costing import (
    finish_job_cost,
    launch_job_cost,
)
from tests.factories import (
    a_gcode_artifact,
    build_metadata,
    build_print_job,
    build_printer,
    build_printer_profile,
)
from tests.fakes.printer_hub import build_hub

FILE = "plate.gcode.3mf"
ESTIMATE = timedelta(hours=2)
AWAY = timedelta(hours=48)
_HOURLY = 2
_EXPENSES = {
    "acquisition_cost": 1500,
    "lifetime_hours": 1000,
    "lifetime_maintenance": 500,
    "power_watts": 0,
    "electricity_per_kwh": 0,
    "extra_per_hour": 0,
    "failure_rate_percent": 0,
}


@dataclass(frozen=True)
class Told:
    """The hours every reader gives for the only print of a printer."""

    care: float
    dashboard: float
    metric: float
    job_cost: float | None
    attempt_cost: float | None
    recorded: int

    @classmethod
    def alike(cls, spent: timedelta, *, recorded: bool) -> "Told":
        hours = pytest.approx(spent / timedelta(hours=1), abs=0.01)
        return cls(hours, hours, hours, hours, hours, int(recorded))


class Bench:
    """One Bambu printer, a job sent to it and the hub that hears it."""

    def __init__(self, session, admin, directory):
        self._session = session
        self._admin = admin
        self._analytics = directory / "analytics.duckdb"
        self.hub = build_hub()
        profile = build_printer_profile(session, expenses=_EXPENSES)
        self.printer = build_printer(
            session, provider=PrinterProvider.BAMBU_LAN, cost_profile_id=profile.id
        )
        self.artifact = a_gcode_artifact(session)
        build_metadata(
            session, self.artifact, estimated_time_s=int(ESTIMATE.total_seconds())
        )

    def sent(self, state=PrintJobState.STARTED, **recorded) -> PrintJob:
        job = build_print_job(
            self._session,
            self.artifact,
            printer=self.printer,
            state=state,
            remote_filename=FILE,
            **recorded,
        )
        launch_job_cost(self._session, self.printer, job, self.artifact)
        self._session.add(job)
        self._session.commit()
        return job

    async def hear(self, state, *, filename=FILE, **stats):
        await self.hub._handle_status(
            self.printer.id,
            {"print_stats": {"state": state, "filename": filename, **stats}},
            provider=PrinterProvider.BAMBU_LAN,
        )

    async def lose(self):
        await self.hub._provider_offline(self.printer.id, "lost")

    def turn_back(self, job, by, *, heard=None):
        """As if the start, and the last word about it, were that long ago."""
        self._session.refresh(job)
        assert job.started_at is not None
        job.started_at -= by
        job.updated_at = utcnow() - (heard if heard is not None else timedelta(0))
        self._session.add(job)
        self._session.commit()

    def attempt(self, job) -> ProductionAttempt:
        self._session.expire_all()
        return self._session.exec(
            select(ProductionAttempt).where(
                ProductionAttempt.job_id == job.id, col(ProductionAttempt.is_current)
            )
        ).one()

    def told(self, job) -> Told:
        attempt = self.attempt(job)
        now = utcnow() + timedelta(minutes=1)
        statistics = print_statistics(self._session, StatsWindow("all", None, now))
        [care] = read_fleet_care(self._session, [self.printer.id]).printers
        rebuild_print_projection(self._session, self._analytics)
        [metric] = read_metric(
            DuckDBMetricReader(self._analytics),
            self._session,
            self._admin,
            MetricKind.PRINT_HOURS,
            MetricFilters(end_at=ensure_utc(now)),
        )
        cost = job.production_cost and job.production_cost["machine"]
        charge = compose_attempt(attempt, None, energy_estimated=False)
        machine = charge.breakdown["machine"]
        return Told(
            care=care.print_hours,
            dashboard=statistics.total_print_time_s / 3600,
            metric=metric.values["print_hours"].value,
            job_cost=None if cost is None else cost / _HOURLY,
            attempt_cost=None if machine is None else float(machine) / _HOURLY,
            recorded=statistics.data_coverage.recorded_time,
        )


@pytest.fixture
def bench(db_session, make_user, tmp_path) -> Bench:
    return Bench(db_session, make_user(superuser=True), tmp_path)


@pytest.mark.asyncio
class TestCompletedPrintTime:
    async def test_an_end_heard_after_an_outage_counts_the_estimate(self, bench):
        job = bench.sent()
        await bench.hear("standby", filename=None)
        await bench.hear("printing", progress=0.0)
        await bench.lose()
        bench.turn_back(job, AWAY, heard=AWAY)

        before = utcnow()
        await bench.hear("complete")

        assert bench.told(job) == Told.alike(ESTIMATE, recorded=False)
        assert job.actual_duration_s is None
        assert ensure_utc(job.finished_at) >= before
        assert bench.attempt(job).finished_at == job.finished_at

    async def test_an_end_that_was_watched_counts_its_own_time(self, bench):
        job = bench.sent()
        await bench.hear("standby", filename=None)
        await bench.hear("printing")
        bench.turn_back(job, timedelta(minutes=30))

        await bench.hear("complete")

        assert bench.told(job) == Told.alike(timedelta(minutes=30), recorded=True)
        assert job.actual_duration_s is None

    async def test_an_outage_during_the_print_does_not_hide_a_watched_end(self, bench):
        job = bench.sent()
        await bench.hear("standby", filename=None)
        await bench.hear("printing")
        await bench.lose()
        bench.turn_back(job, timedelta(hours=3), heard=timedelta(hours=1))
        await bench.hear("printing")

        await bench.hear("complete")

        assert bench.told(job) == Told.alike(timedelta(hours=3), recorded=True)

    @pytest.mark.parametrize("measured", [900, 0])
    async def test_a_measured_time_outranks_an_unseen_end(self, bench, measured):
        job = bench.sent()
        await bench.hear("printing")
        await bench.lose()
        bench.turn_back(job, AWAY, heard=AWAY)

        await bench.hear("complete", total_duration=float(measured))

        assert bench.told(job) == Told.alike(timedelta(seconds=measured), recorded=True)

    async def test_a_print_first_seen_near_its_end_counts_the_estimate(self, bench):
        """Nothing tells when it began: only its last minutes were seen."""
        job = bench.sent()
        await bench.hear("printing", progress=0.9)
        bench.turn_back(job, timedelta(minutes=12))

        await bench.hear("complete")

        assert bench.told(job) == Told.alike(ESTIMATE, recorded=False)

    async def test_a_late_acknowledgement_does_not_make_the_first_report_its_start(
        self, bench, db_session
    ):
        asked = utcnow()
        job = bench.sent(PrintJobState.UPLOADING, start_requested_at=asked)
        await bench.hear("printing", progress=0.9)
        assert dispatch_leases.confirm_start(db_session, job.id, asked)
        bench.turn_back(job, timedelta(minutes=12))

        await bench.hear("complete")

        assert bench.told(job) == Told.alike(ESTIMATE, recorded=False)

    async def test_an_acknowledged_start_is_when_it_began(self, bench, db_session):
        asked = utcnow()
        job = bench.sent(PrintJobState.UPLOADING, start_requested_at=asked)
        assert dispatch_leases.confirm_start(db_session, job.id, asked)
        await bench.hear("printing")
        bench.turn_back(job, timedelta(minutes=30))

        await bench.hear("complete")

        assert bench.told(job) == Told.alike(timedelta(minutes=30), recorded=True)

    async def test_time_it_stood_still_is_not_taken_from_an_unseen_end(self, bench):
        job = bench.sent()
        await bench.hear("printing")
        await bench.lose()
        bench.turn_back(job, AWAY, heard=AWAY)
        job.production_rates = {**job.production_rates, "stopped_seconds": 600}

        await bench.hear("complete")

        assert bench.told(job) == Told.alike(ESTIMATE, recorded=False)
        assert job.actual_duration_s is None

    async def test_an_unseen_end_without_an_estimate_has_no_machine_cost(
        self, bench, db_session
    ):
        job = bench.sent()
        job.production_rates = {**job.production_rates, "slicer_seconds": None}
        db_session.commit()
        await bench.hear("printing")
        await bench.lose()
        bench.turn_back(job, AWAY, heard=AWAY)

        await bench.hear("complete")

        charge = compose_attempt(bench.attempt(job), None, energy_estimated=False)
        assert (job.production_cost or {}).get("machine") is None
        assert "machine" in charge.missing


@pytest.mark.asyncio
class TestStoppedPrintTime:
    @pytest.mark.parametrize("ending", ["cancelled", "error"])
    async def test_an_unseen_stop_is_charged_until_it_was_last_seen(
        self, bench, ending
    ):
        """Neither the outage nor a whole print's estimate is what it used."""
        job = bench.sent()
        await bench.hear("printing")
        await bench.lose()
        bench.turn_back(job, AWAY, heard=AWAY - timedelta(minutes=30))

        await bench.hear(ending)

        told = bench.told(job)
        half_an_hour = pytest.approx(0.5, abs=0.01)
        assert (told.job_cost, told.attempt_cost) == (half_an_hour, half_an_hour)
        assert (told.care, told.recorded) == (0, 0)
        assert job.actual_duration_s is None

    @pytest.mark.parametrize("ending", ["cancelled", "error"])
    async def test_a_watched_stop_is_charged_to_its_end(self, bench, ending):
        job = bench.sent()
        await bench.hear("printing")
        bench.turn_back(job, timedelta(hours=1), heard=timedelta(minutes=20))

        await bench.hear(ending)

        told = bench.told(job)
        an_hour = pytest.approx(1, abs=0.01)
        assert (told.job_cost, told.attempt_cost) == (an_hour, an_hour)


@pytest.mark.asyncio
class TestPrintTimeAfterTheEnd:
    async def test_a_retry_keeps_the_doubt_with_the_attempt_it_is_about(
        self, bench, db_session
    ):
        job = bench.sent()
        await bench.hear("printing")
        await bench.lose()
        bench.turn_back(job, AWAY, heard=AWAY)
        await bench.hear("error")
        lost = bench.attempt(job)

        production_attempts.retire_for_retry(db_session, job)
        asked = utcnow()
        job.state, job.start_requested_at = PrintJobState.UPLOADING, asked
        db_session.commit()
        assert not job.start_time_known and not job.finish_time_known
        launch_job_cost(db_session, bench.printer, job, bench.artifact)
        db_session.commit()
        assert dispatch_leases.confirm_start(db_session, job.id, asked)
        await bench.hear("printing")
        bench.turn_back(job, timedelta(minutes=30))
        await bench.hear("complete")

        assert bench.told(job) == Told.alike(timedelta(minutes=30), recorded=True)
        db_session.refresh(lost)
        assert (lost.is_current, lost.elapsed_known) == (False, False)

    async def test_a_cost_worked_out_again_stays_the_same(self, bench, db_session):
        job = bench.sent()
        await bench.hear("printing")
        await bench.lose()
        bench.turn_back(job, AWAY, heard=AWAY)
        await bench.hear("complete")
        first = bench.told(job)

        finish_job_cost(job)
        production_attempts.record(db_session, job)
        db_session.commit()

        assert bench.told(job) == first == Told.alike(ESTIMATE, recorded=False)

    @pytest.mark.parametrize("watched", [True, False])
    async def test_every_reader_of_the_api_says_whether_the_time_is_known(
        self, bench, client, auth_headers, watched
    ):
        job = bench.sent()
        await bench.hear("standby", filename=None)
        await bench.hear("printing")
        if not watched:
            await bench.lose()
        bench.turn_back(job, AWAY, heard=AWAY)
        await bench.hear("complete")

        def read(path):
            response = client.get(f"/api/v1/{path}", headers=auth_headers)
            assert response.status_code == 200, response.text
            return response.json()

        [of_printer] = read(f"printers/{bench.printer.id}/jobs")
        [of_model] = read(f"models/{job.model_id}/print-jobs")
        [attempt] = read(f"print-jobs/{job.id}/attempts")["items"]
        for shown in (of_printer, of_model, attempt):
            assert shown["elapsed_known"] is watched
            assert shown["actual_duration_s"] is None
            assert shown["finished_at"] is not None


class TestAttemptRecordedBefore:
    """Nobody recorded whether an old print was watched. Its receipt does not move."""

    def test_keeps_the_cost_it_had(self, bench, db_session):
        job = bench.sent(
            PrintJobState.COMPLETED,
            started_at=utcnow() - timedelta(hours=5),
            finished_at=utcnow(),
            start_time_known=False,
            finish_time_known=False,
        )
        attempt = production_attempts.historical_attempt(job, PrinterProvider.BAMBU_LAN)
        db_session.add(attempt)
        db_session.commit()
        before = compose_attempt(attempt, None, energy_estimated=False).breakdown

        production_attempts.record(db_session, job)

        after = compose_attempt(attempt, None, energy_estimated=False).breakdown
        assert attempt.elapsed_known is None
        assert float(after["machine"]) == pytest.approx(5 * _HOURLY, abs=0.01)
        assert after == before
