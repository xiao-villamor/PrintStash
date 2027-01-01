"""How long a print took is only read from its clock when both ends were seen.

A Bambu printer measures no time. PrintStash dates such a print by when it heard of
its start and of its end, and a lost connection puts hours between the end and the
report about it. Those hours are nobody's print time: the slicer's estimate says more.
Every cost of the print, its electricity included, follows the same time.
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
from app.db.stored_ids import stored_id
from app.modules.analytics.duckdb_metrics import DuckDBMetricReader
from app.modules.analytics.duckdb_projection import rebuild_print_projection
from app.modules.analytics.metric_catalog import MetricKind
from app.modules.analytics.metric_reads import MetricFilters, read_metric
from app.modules.library.model_views.statistics import StatsWindow, print_statistics
from app.modules.printing import dispatch_leases, production_attempts
from app.modules.printing.expenses import attempt_receipts
from app.modules.printing.expenses.attempt_costs import compose_attempt
from app.modules.printing.printer_care import read_fleet_care
from app.modules.printing.production_costing import (
    finish_job_cost,
    launch_job_cost,
    leave_out,
)
from tests.factories import (
    a_gcode_artifact,
    build_metadata,
    build_print_job,
    build_printer,
    build_printer_profile,
)
from tests.factories.energy_meters import Meter
from tests.fakes.printer_hub import build_hub

FILE = "plate.gcode.3mf"
ESTIMATE = timedelta(hours=2)
AWAY = timedelta(hours=48)
_HOURLY = 2
_ELECTRICITY = 0.04
_EXPENSES = {
    "acquisition_cost": 1500,
    "lifetime_hours": 1000,
    "lifetime_maintenance": 500,
    "power_watts": 200,
    "electricity_per_kwh": 0.20,
    "extra_per_hour": 0,
    "failure_rate_percent": 0,
}


@dataclass(frozen=True)
class Told:
    """The hours every reader gives for the only print of a printer."""

    care: float
    dashboard: float
    metric: float | None
    job_cost: float | None
    attempt_cost: float | None
    electricity: float | None
    recorded: int

    def assert_hours(self, spent: timedelta, *, recorded: bool) -> None:
        hours = pytest.approx(spent / timedelta(hours=1), abs=0.01)
        assert self.care == hours
        assert self.dashboard == hours
        assert self.metric == hours
        assert self.job_cost == hours
        assert self.attempt_cost == hours
        assert self.electricity == hours
        assert self.recorded == int(recorded)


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
        self.printer_id = stored_id(self.printer)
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
            self.printer_id,
            {"print_stats": {"state": state, "filename": filename, **stats}},
            provider=PrinterProvider.BAMBU_LAN,
        )

    async def lose(self):
        await self.hub._provider_offline(self.printer_id, "lost")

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
        [care] = read_fleet_care(self._session, [self.printer_id]).printers
        rebuild_print_projection(self._session, self._analytics)
        [metric] = read_metric(
            DuckDBMetricReader(self._analytics),
            self._session,
            self._admin,
            MetricKind.PRINT_HOURS,
            MetricFilters(end_at=ensure_utc(now)),
        )
        cost = job.production_cost and job.production_cost["machine"]
        charged = attempt_receipts.preview(self._session, attempt).breakdown
        machine, electricity = charged["machine"], charged["electricity"]
        return Told(
            care=care.print_hours,
            dashboard=statistics.total_print_time_s / 3600,
            metric=metric.values["print_hours"].value,
            job_cost=None if cost is None else cost / (_HOURLY + _ELECTRICITY),
            attempt_cost=None if machine is None else float(str(machine)) / _HOURLY,
            electricity=None
            if electricity is None
            else float(str(electricity)) / _ELECTRICITY,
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

        bench.told(job).assert_hours(ESTIMATE, recorded=False)
        assert job.actual_duration_s is None
        assert ensure_utc(job.finished_at) >= before
        assert bench.attempt(job).finished_at == job.finished_at

    async def test_an_end_that_was_watched_counts_its_own_time(self, bench):
        job = bench.sent()
        await bench.hear("standby", filename=None)
        await bench.hear("printing")
        bench.turn_back(job, timedelta(minutes=30))

        await bench.hear("complete")

        bench.told(job).assert_hours(timedelta(minutes=30), recorded=True)
        assert job.actual_duration_s is None

    async def test_an_outage_during_the_print_does_not_hide_a_watched_end(self, bench):
        job = bench.sent()
        await bench.hear("standby", filename=None)
        await bench.hear("printing")
        await bench.lose()
        bench.turn_back(job, timedelta(hours=3), heard=timedelta(hours=1))
        await bench.hear("printing")

        await bench.hear("complete")

        bench.told(job).assert_hours(timedelta(hours=3), recorded=True)

    @pytest.mark.parametrize("measured", [900, 0])
    async def test_a_measured_time_outranks_an_unseen_end(self, bench, measured):
        job = bench.sent()
        await bench.hear("printing")
        await bench.lose()
        bench.turn_back(job, AWAY, heard=AWAY)

        await bench.hear("complete", total_duration=float(measured))

        bench.told(job).assert_hours(timedelta(seconds=measured), recorded=True)

    async def test_a_print_first_seen_near_its_end_counts_the_estimate(self, bench):
        """Nothing tells when it began: only its last minutes were seen."""
        job = bench.sent()
        await bench.hear("printing", progress=0.9)
        bench.turn_back(job, timedelta(minutes=12))

        await bench.hear("complete")

        bench.told(job).assert_hours(ESTIMATE, recorded=False)

    async def test_a_late_acknowledgement_does_not_make_the_first_report_its_start(
        self, bench, db_session
    ):
        asked = utcnow()
        job = bench.sent(PrintJobState.UPLOADING, start_requested_at=asked)
        await bench.hear("printing", progress=0.9)
        assert dispatch_leases.confirm_start(db_session, job.id, asked)
        bench.turn_back(job, timedelta(minutes=12))

        await bench.hear("complete")

        bench.told(job).assert_hours(ESTIMATE, recorded=False)

    async def test_an_acknowledged_start_is_when_it_began(self, bench, db_session):
        asked = utcnow()
        job = bench.sent(PrintJobState.UPLOADING, start_requested_at=asked)
        assert dispatch_leases.confirm_start(db_session, job.id, asked)
        await bench.hear("printing")
        bench.turn_back(job, timedelta(minutes=30))

        await bench.hear("complete")

        bench.told(job).assert_hours(timedelta(minutes=30), recorded=True)

    async def test_time_it_stood_still_is_not_taken_from_an_unseen_end(self, bench):
        job = bench.sent()
        await bench.hear("printing")
        await bench.lose()
        bench.turn_back(job, AWAY, heard=AWAY)
        job.production_rates = {**job.production_rates, "stopped_seconds": 600}

        await bench.hear("complete")

        bench.told(job).assert_hours(ESTIMATE, recorded=False)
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

    async def test_an_unseen_end_without_an_estimate_has_no_electricity_cost(
        self, bench, db_session
    ):
        job = bench.sent()
        job.production_rates = {**job.production_rates, "slicer_seconds": None}
        db_session.commit()
        await bench.hear("printing")
        await bench.lose()
        bench.turn_back(job, AWAY, heard=AWAY)

        await bench.hear("complete")

        receipt = attempt_receipts.preview(db_session, bench.attempt(job))
        assert receipt.breakdown["electricity"] is None
        assert "electricity" in receipt.missing

    @pytest.mark.parametrize(
        ("watched", "hours"),
        [
            pytest.param(False, 2, id="unwatched-uses-the-estimate"),
            pytest.param(True, 6, id="watched-uses-the-meter"),
        ],
    )
    async def test_a_meter_only_charges_a_print_whose_end_was_watched(
        self, bench, db_session, watched, hours
    ):
        """The meter ran for the whole outage, long after the print had ended."""
        job = bench.sent()
        await bench.hear("standby", filename=None)
        await bench.hear("printing")
        if not watched:
            await bench.lose()
        bench.turn_back(job, AWAY, heard=AWAY)
        await bench.hear("complete")
        attempt = bench.attempt(job)
        meter = Meter(db_session, bench.printer.id)
        binding = meter.bind(start=attempt.started_at)
        meter.reading(binding, attempt.started_at, 0)
        meter.reading(binding, attempt.finished_at, 1_200_000)
        db_session.commit()

        receipt = attempt_receipts.preview(db_session, attempt)

        charged = float(str(receipt.breakdown["electricity"])) / _ELECTRICITY
        assert charged == pytest.approx(hours, abs=0.01)
        assert receipt.energy.counter_mwh == 1_200_000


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
        assert told.electricity == half_an_hour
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
        assert told.electricity == an_hour

    @pytest.mark.parametrize("ending", ["cancelled", "error"])
    async def test_an_unseen_stop_leaves_out_the_time_it_stood_still(
        self, bench, db_session, ending
    ):
        """It stood still after its attempt was recorded, as a power cut does."""
        job = bench.sent()
        await bench.hear("printing")
        assert bench.attempt(job).state is PrintJobState.PRINTING
        await bench.lose()
        bench.turn_back(job, timedelta(hours=20), heard=timedelta(hours=10))
        leave_out(job, timedelta(hours=8))
        db_session.commit()

        await bench.hear(ending)

        told = bench.told(job)
        two_hours = pytest.approx(2, abs=0.01)
        assert (told.job_cost, told.attempt_cost) == (two_hours, two_hours)
        assert told.electricity == two_hours
        assert job.actual_duration_s is None

    async def test_a_print_that_vanished_unseen_leaves_its_attempt_uncharged(
        self, bench
    ):
        """No report ended it, so the printer may still go on with it."""
        job = bench.sent()
        await bench.hear("printing")
        await bench.lose()
        bench.turn_back(job, AWAY, heard=AWAY - timedelta(minutes=30))

        await bench.hear("standby", filename=None)

        told = bench.told(job)
        assert job.state is PrintJobState.FAILED
        assert told.job_cost == pytest.approx(0.5, abs=0.01)
        assert (told.attempt_cost, told.electricity) == (None, None)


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

        bench.told(job).assert_hours(timedelta(minutes=30), recorded=True)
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

        assert bench.told(job) == first
        first.assert_hours(ESTIMATE, recorded=False)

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
        assert float(str(after["machine"])) == pytest.approx(5 * _HOURLY, abs=0.01)
        assert after == before

    def test_keeps_the_electricity_it_had(self, bench, db_session):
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

        production_attempts.record(db_session, job)

        charged = attempt_receipts.preview(db_session, attempt).breakdown["electricity"]
        assert float(str(charged)) == pytest.approx(5 * _ELECTRICITY, abs=0.001)
