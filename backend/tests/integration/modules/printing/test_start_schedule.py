"""A queued print starts no earlier, and no later, than a person accepted.

Nobody may be at the printer when a scheduled print starts, so the time is a
promise in both directions: the dispatcher cannot see the job before it, and a
job whose latest cheap start has passed waits for a decision instead of printing
at a price nobody chose.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, update

from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.models import (
    File,
    Printer,
    PrinterStatus,
    PrintJob,
    PrintJobState,
    RoutingStrategy,
    ScheduleHoldReason,
    SpoolReservationPlan,
    StartMode,
    StockReason,
    User,
)
from app.modules.printing import fleet, printer_jobs, restored_jobs, start_schedule
from app.modules.printing.energy import tariff_schedule
from app.modules.printing.start_schedule import StartPlan, StartTarget
from app.schemas.energy_tariffs import CalendarWrite
from app.schemas.fleet import (
    BatchCreate,
    PrinterRoutingUpdate,
    QueueJobCreate,
    QueueJobUpdate,
)
from app.schemas.print_start import (
    CheapestStart,
    CheapestStartUnavailable,
    CheapestUnavailable,
    StartAsap,
    StartAtTime,
    StartWhenCheapest,
)
from tests.factories import (
    a_gcode_artifact,
    build_material_requirement,
    build_material_slot,
    build_metadata,
    build_print_job,
    build_printer,
    build_printer_maintenance_window,
    build_printer_profile,
    build_printer_tool,
    build_user,
)
from tests.factories.energy_tariffs import (
    NIGHT_RATE,
    ONE_PRICE,
    build_energy_tariff,
)
from tests.factories.print_history_scale import build_print_history_at_scale
from tests.fakes.sqlite_work import sqlite_work

EVENING = datetime(2026, 1, 5, 18)
NIGHT = datetime(2026, 1, 5, 22)
MORNING = datetime(2026, 1, 6, 8)
HOUR = timedelta(hours=1)


def aware(value: datetime) -> str:
    return f"{value.isoformat()}Z"


def at_time(value: datetime) -> StartAtTime:
    return StartAtTime.model_validate({"mode": "at_time", "at": aware(value)})


def cheapest(latest: datetime = MORNING) -> StartWhenCheapest:
    return StartWhenCheapest.model_validate(
        {"mode": "cheapest", "latest_start_at": aware(latest)}
    )


def scheduled(start: datetime, latest: datetime | None = None) -> dict[str, object]:
    return {
        "start_mode": StartMode.CHEAPEST if latest else StartMode.AT_TIME,
        "scheduled_start_at": start,
        "latest_start_at": latest,
    }


@pytest.fixture
def evening(monkeypatch: pytest.MonkeyPatch) -> datetime:
    monkeypatch.setattr(start_schedule, "utcnow", lambda: EVENING)
    return EVENING


@pytest.fixture
def operator(db_session: Session) -> User:
    return build_user(db_session, "scheduler", superuser=True)


@pytest.fixture
def printer(db_session: Session) -> Printer:
    return build_printer(db_session, name="Night printer")


@pytest.fixture
def two_hour_print(db_session: Session) -> File:
    artifact = a_gcode_artifact(db_session, "Night cube")
    build_metadata(db_session, artifact, estimated_time_s=7200)
    return artifact


def queue(
    session: Session,
    artifact: File,
    printer: Printer,
    user: User,
    start: StartAtTime | StartWhenCheapest | StartAsap,
) -> PrintJob:
    return fleet.enqueue_job(
        session,
        QueueJobCreate(file_id=artifact.id, printer_id=printer.id, start=start),
        user,
    )


def manual(artifact: File, printer: Printer) -> StartTarget:
    return StartTarget(artifact.id, None, RoutingStrategy.MANUAL, printer.id, None)


def claimed_id() -> int | None:
    claim = printer_jobs._claim_next_sync()
    return claim.job_id if claim is not None else None


class TestStoredSchedule:
    @pytest.mark.parametrize(
        "fields",
        [
            pytest.param({"start_mode": StartMode.AT_TIME}, id="mode-without-time"),
            pytest.param({"scheduled_start_at": NIGHT}, id="time-without-mode"),
            pytest.param(
                {"start_mode": StartMode.CHEAPEST, "scheduled_start_at": NIGHT},
                id="cheapest-without-latest",
            ),
            pytest.param({"latest_start_at": MORNING}, id="latest-without-mode"),
            pytest.param(
                {
                    "start_mode": StartMode.AT_TIME,
                    "scheduled_start_at": NIGHT,
                    "latest_start_at": MORNING,
                },
                id="latest-at-a-fixed-time",
            ),
            pytest.param(scheduled(MORNING, NIGHT), id="latest-before-start"),
        ],
    )
    def test_the_database_refuses_an_impossible_schedule(
        self, db_session: Session, two_hour_print: File, fields: dict[str, object]
    ) -> None:
        with pytest.raises(IntegrityError):
            build_print_job(db_session, two_hour_print, **fields)
        db_session.rollback()


class TestNextStart:
    def test_reports_the_earliest_future_start(
        self, db_session: Session, two_hour_print: File
    ) -> None:
        for start in (MORNING, NIGHT, EVENING - HOUR):
            build_print_job(db_session, two_hour_print, **scheduled(start))

        assert start_schedule.next_start(db_session, EVENING) == NIGHT

    def test_ignores_jobs_that_no_clock_can_start(
        self, db_session: Session, two_hour_print: File
    ) -> None:
        build_print_job(
            db_session,
            two_hour_print,
            hold_reason=ScheduleHoldReason.WINDOW_MISSED,
            **scheduled(NIGHT, MORNING),
        )
        build_print_job(
            db_session, two_hour_print, deleted_at=EVENING, **scheduled(NIGHT)
        )
        build_print_job(
            db_session,
            two_hour_print,
            state=PrintJobState.COMPLETED,
            **scheduled(NIGHT),
        )

        assert start_schedule.next_start(db_session, EVENING) is None

    @pytest.mark.usefixtures("no_planner_statistics")
    @pytest.mark.parametrize("statistics", [False, True], ids=["absent", "fresh"])
    def test_its_work_does_not_grow_with_finished_prints(
        self,
        db_session: Session,
        make_model,
        two_hour_print: File,
        printer: Printer,
        statistics: bool,
    ) -> None:
        costs = []
        for prints in (100, 1000):
            build_print_history_at_scale(
                db_session,
                model_ids=[make_model().id],
                printer_ids=[printer.id],
                prints=prints,
                start=EVENING - 48 * HOUR,
                spacing=timedelta(seconds=1),
            )
            build_print_job(
                db_session, two_hour_print, **scheduled(EVENING - HOUR, EVENING)
            )
            if statistics:
                db_session.connection().exec_driver_sql("ANALYZE print_jobs")
                db_session.commit()
            with sqlite_work(db_session, exact=True) as work:
                start_schedule.next_start(db_session, NIGHT)
                assert start_schedule.hold_missed(db_session, NIGHT) == 1
            costs.append(work.instructions)

        assert costs[1] < costs[0] * 1.5


class TestHoldMissed:
    def test_holds_a_cheapest_job_whose_latest_start_passed(
        self, db_session: Session, two_hour_print: File
    ) -> None:
        job = build_print_job(
            db_session,
            two_hour_print,
            blocked_reason="printer_unavailable",
            **scheduled(NIGHT, MORNING),
        )

        held = start_schedule.hold_missed(db_session, MORNING + HOUR)

        db_session.refresh(job)
        assert held == 1
        assert job.hold_reason is ScheduleHoldReason.WINDOW_MISSED
        assert job.blocked_reason is None

    def test_leaves_a_job_alone_until_its_latest_start(
        self, db_session: Session, two_hour_print: File
    ) -> None:
        build_print_job(db_session, two_hour_print, **scheduled(NIGHT, MORNING))

        assert start_schedule.hold_missed(db_session, MORNING) == 0

    def test_never_holds_a_job_set_for_a_time(
        self, db_session: Session, two_hour_print: File
    ) -> None:
        build_print_job(db_session, two_hour_print, **scheduled(NIGHT))

        assert start_schedule.hold_missed(db_session, MORNING + 48 * HOUR) == 0

    @pytest.mark.parametrize(
        ("began", "held"),
        [
            pytest.param({"started_at": NIGHT + HOUR}, 0, id="started-in-time"),
            pytest.param(
                {"started_at": NIGHT - 5 * HOUR}, 1, id="started-before-this-schedule"
            ),
            pytest.param({}, 1, id="never-started"),
        ],
    )
    def test_a_batch_that_began_in_time_keeps_going(
        self,
        db_session: Session,
        two_hour_print: File,
        printer: Printer,
        operator: User,
        began: dict[str, datetime],
        held: int,
    ) -> None:
        _, (first, second) = fleet.create_batch(
            db_session,
            BatchCreate(
                file_id=two_hour_print.id,
                quantity=2,
                strategy="manual",
                printer_id=printer.id,
            ),
            operator,
        )
        for job in (first, second):
            start_schedule.apply(job, StartPlan(StartMode.CHEAPEST, NIGHT, MORNING))
        first.state = PrintJobState.COMPLETED
        first.started_at = began.get("started_at")
        db_session.commit()

        assert start_schedule.hold_missed(db_session, MORNING + HOUR) == held

    def test_a_restored_job_returns_to_its_missed_hold(
        self, db_session: Session, two_hour_print: File, operator: User
    ) -> None:
        job = build_print_job(
            db_session,
            two_hour_print,
            hold_reason=ScheduleHoldReason.WINDOW_MISSED,
            **scheduled(NIGHT, MORNING),
        )
        restored_jobs.hold_all(db_session)
        db_session.commit()

        fleet.operator_decision(db_session, job.id, "release", operator)

        db_session.refresh(job)
        assert job.hold_reason is ScheduleHoldReason.WINDOW_MISSED


class TestClaim:
    def test_a_job_before_its_time_does_not_block_the_next_one(
        self, db_session: Session, two_hour_print: File, printer: Printer
    ) -> None:
        build_print_job(
            db_session,
            two_hour_print,
            printer=printer,
            queue_position=1,
            **scheduled(utcnow().replace(tzinfo=None) + 3 * HOUR),
        )
        behind = build_print_job(
            db_session, two_hour_print, printer=printer, queue_position=2
        )

        assert claimed_id() == behind.id

    @pytest.mark.parametrize(
        "latest",
        [
            pytest.param(None, id="at-time"),
            pytest.param(HOUR, id="cheapest"),
        ],
    )
    def test_starts_a_job_once_its_time_has_come(
        self,
        db_session: Session,
        two_hour_print: File,
        printer: Printer,
        latest: timedelta | None,
    ) -> None:
        now = utcnow().replace(tzinfo=None)
        job = build_print_job(
            db_session,
            two_hour_print,
            printer=printer,
            **scheduled(now - 5 * HOUR, now + latest if latest else None),
        )

        assert claimed_id() == job.id

    def test_never_starts_a_job_past_its_latest_start(
        self, db_session: Session, two_hour_print: File, printer: Printer
    ) -> None:
        now = utcnow().replace(tzinfo=None)
        build_print_job(
            db_session,
            two_hour_print,
            printer=printer,
            **scheduled(now - 5 * HOUR, now - HOUR),
        )

        assert claimed_id() is None

    @pytest.mark.parametrize(
        ("routing", "obstacle", "reason"),
        [
            pytest.param("manual", "bed", "bed_release_required", id="bed"),
            pytest.param("default", "bed", "bed_release_required", id="default-bed"),
            pytest.param("least_busy", "bed", "bed_release_required", id="any-bed"),
            pytest.param("manual", "drain", "printer_unavailable", id="drained"),
            pytest.param("manual", "role", "printer_access_revoked", id="role-lost"),
            pytest.param(
                "manual", "maintenance", "printer_unavailable", id="maintenance"
            ),
            pytest.param(
                "manual",
                "material",
                "material_mismatch_confirmation_required",
                id="other-material",
            ),
        ],
    )
    def test_checks_the_printer_again_when_the_time_comes(
        self,
        db_session: Session,
        two_hour_print: File,
        routing: str,
        obstacle: str,
        reason: str,
    ) -> None:
        printer = build_printer(
            db_session, is_default=True, drain_mode=obstacle == "drain"
        )
        if obstacle == "bed":
            build_print_job(
                db_session,
                two_hour_print,
                printer=printer,
                state=PrintJobState.COMPLETED,
                operator_gate_state="pending",
            )
        if obstacle == "maintenance":
            build_printer_maintenance_window(db_session, printer)
        if obstacle == "material":
            build_material_requirement(db_session, two_hour_print, material_type="PLA")
            build_printer_tool(db_session, printer)
            build_material_slot(db_session, printer, material_type="PETG")
        asker = build_user(db_session, "asker") if obstacle == "role" else None
        job = build_print_job(
            db_session,
            two_hour_print,
            printer=printer if routing == "manual" else None,
            routing_strategy=RoutingStrategy(routing),
            requested_by=asker.id if asker else None,
            **scheduled(utcnow().replace(tzinfo=None) - HOUR),
        )

        assert claimed_id() is None
        db_session.refresh(job)
        assert (job.state, job.blocked_reason) == (PrintJobState.QUEUED, reason)

    def test_a_print_whose_spool_is_in_doubt_does_not_start_at_its_hour(
        self, db_session: Session, two_hour_print: File, printer: Printer
    ) -> None:
        job = build_print_job(
            db_session,
            two_hour_print,
            printer=printer,
            spool_selection_target="fixture",
            **scheduled(utcnow().replace(tzinfo=None) - HOUR),
        )
        assert claimed_id() == job.id
        db_session.add(
            SpoolReservationPlan(
                job_id=job.id, identities={}, hold_reason=StockReason.REVIEW_REQUIRED
            )
        )
        db_session.commit()

        assert claimed_id() is None


@pytest.mark.usefixtures("evening")
class TestPlan:
    def test_keeps_the_time_a_person_chose(
        self, db_session: Session, two_hour_print: File, printer: Printer
    ) -> None:
        planned = start_schedule.plan(
            db_session, at_time(NIGHT), manual(two_hour_print, printer)
        )

        assert planned == StartPlan(StartMode.AT_TIME, NIGHT, None)

    def test_has_no_plan_for_as_soon_as_possible(
        self, db_session: Session, two_hour_print: File, printer: Printer
    ) -> None:
        planned = start_schedule.plan(
            db_session, StartAsap(), manual(two_hour_print, printer)
        )

        assert planned is None

    def test_waits_for_the_night_rate(
        self, db_session: Session, two_hour_print: File, printer: Printer
    ) -> None:
        build_energy_tariff(db_session, printer)

        planned = start_schedule.plan(
            db_session, cheapest(), manual(two_hour_print, printer)
        )

        assert planned == StartPlan(StartMode.CHEAPEST, NIGHT, MORNING)

    def test_follows_a_revision_that_takes_effect_before_the_latest_start(
        self, db_session: Session, two_hour_print: File, printer: Printer
    ) -> None:
        change = datetime(2026, 1, 6, 2)
        build_energy_tariff(db_session, printer)
        build_energy_tariff(
            db_session, printer, ((0, 24, "0.02"),), effective_at=change, version=2
        )

        planned = start_schedule.plan(
            db_session, cheapest(), manual(two_hour_print, printer)
        )

        assert planned is not None
        assert planned.at == change

    def test_ignores_a_scheduled_revision_a_newer_one_replaced(
        self, db_session: Session, two_hour_print: File, printer: Printer
    ) -> None:
        build_energy_tariff(
            db_session,
            printer,
            ((0, 24, "0.02"),),
            effective_at=datetime(2026, 1, 6, 2),
        )
        build_energy_tariff(
            db_session, printer, effective_at=datetime(2026, 1, 1), version=2
        )

        planned = start_schedule.plan(
            db_session, cheapest(), manual(two_hour_print, printer)
        )

        assert planned is not None
        assert planned.at == NIGHT

    @pytest.mark.parametrize(
        ("request_", "code"),
        [
            pytest.param(at_time(EVENING), "start_time_past", id="at-now"),
            pytest.param(at_time(EVENING - HOUR), "start_time_past", id="at-past"),
            pytest.param(
                at_time(EVENING + timedelta(days=367)),
                "start_time_too_late",
                id="at-far",
            ),
            pytest.param(cheapest(EVENING), "start_time_past", id="latest-now"),
            pytest.param(
                cheapest(EVENING + timedelta(days=15)),
                "start_time_too_late",
                id="latest-far",
            ),
        ],
    )
    def test_refuses_a_time_out_of_range(
        self,
        db_session: Session,
        two_hour_print: File,
        printer: Printer,
        request_: StartAtTime | StartWhenCheapest,
        code: str,
    ) -> None:
        build_energy_tariff(db_session, printer)

        with pytest.raises(OperationError, match=code):
            start_schedule.plan(db_session, request_, manual(two_hour_print, printer))


@pytest.mark.usefixtures("evening")
class TestPreview:
    def test_shows_the_chosen_start_with_its_saving(
        self, db_session: Session, two_hour_print: File
    ) -> None:
        profile = build_printer_profile(
            db_session,
            expenses={
                "acquisition_cost": 0,
                "lifetime_hours": 1,
                "lifetime_maintenance": 0,
                "power_watts": 200,
                "electricity_per_kwh": 0.25,
                "extra_per_hour": 0,
                "failure_rate_percent": 0,
            },
        )
        printer = build_printer(db_session, cost_profile_id=profile.id)
        build_energy_tariff(db_session, printer)

        shown = start_schedule.preview(
            db_session, manual(two_hour_print, printer), MORNING
        )

        assert isinstance(shown, CheapestStart)
        assert (shown.start_at, shown.currency) == (NIGHT, "EUR")
        assert shown.saving_percent == pytest.approx(200 / 3)
        assert shown.saving_amount == pytest.approx(0.08)

    def test_leaves_the_amount_out_without_a_power_rating(
        self, db_session: Session, two_hour_print: File, printer: Printer
    ) -> None:
        build_energy_tariff(db_session, printer)

        shown = start_schedule.preview(
            db_session, manual(two_hour_print, printer), MORNING
        )

        assert isinstance(shown, CheapestStart)
        assert shown.saving_amount is None
        assert shown.saving_percent is not None

    def test_leaves_the_saving_out_while_no_tariff_is_in_force(
        self, db_session: Session, two_hour_print: File, printer: Printer
    ) -> None:
        build_energy_tariff(db_session, printer, effective_at=EVENING + HOUR)

        shown = start_schedule.preview(
            db_session, manual(two_hour_print, printer), MORNING
        )

        assert isinstance(shown, CheapestStart)
        assert (shown.start_at, shown.saving_percent) == (NIGHT, None)

    @pytest.mark.parametrize(
        ("hours", "reason"),
        [
            pytest.param([], CheapestUnavailable.NO_TARIFF, id="no-tariff"),
            pytest.param([ONE_PRICE], CheapestUnavailable.FIXED_TARIFF, id="flat"),
            pytest.param([None], CheapestUnavailable.FIXED_TARIFF, id="turned-off"),
        ],
    )
    def test_says_why_a_printers_tariff_offers_no_choice(
        self,
        db_session: Session,
        two_hour_print: File,
        printer: Printer,
        hours: list,
        reason: CheapestUnavailable,
    ) -> None:
        for day in hours:
            build_energy_tariff(db_session, printer, day)

        shown = start_schedule.preview(
            db_session, manual(two_hour_print, printer), MORNING
        )

        assert shown == CheapestStartUnavailable(reason=reason)

    @pytest.mark.parametrize(
        "estimate",
        [
            pytest.param(None, id="no-metadata"),
            pytest.param({"estimated_time_s": None}, id="not-reported"),
            pytest.param({"estimated_time_s": 0}, id="zero"),
        ],
    )
    def test_needs_the_slicers_estimate(
        self,
        db_session: Session,
        printer: Printer,
        estimate: dict[str, int | None] | None,
    ) -> None:
        artifact = a_gcode_artifact(db_session, "Unknown length")
        if estimate is not None:
            build_metadata(db_session, artifact, **estimate)
        build_energy_tariff(db_session, printer)

        shown = start_schedule.preview(db_session, manual(artifact, printer), MORNING)

        assert shown == CheapestStartUnavailable(reason=CheapestUnavailable.NO_ESTIMATE)

    @pytest.mark.parametrize(
        ("second", "shared"),
        [
            pytest.param(NIGHT_RATE, True, id="same-prices"),
            pytest.param(((0, 6, "0.05"), (6, 24, "0.30")), False, id="other-prices"),
            pytest.param(None, False, id="one-has-none"),
        ],
    )
    def test_automatic_routing_needs_one_tariff_for_every_candidate(
        self, db_session: Session, two_hour_print: File, second, shared: bool
    ) -> None:
        printers = [build_printer(db_session, group="farm") for _ in range(2)]
        build_printer(db_session, name="Elsewhere", group="office")
        for printer, hours in zip(printers, (NIGHT_RATE, second), strict=True):
            if hours is not None:
                build_energy_tariff(db_session, printer, hours)

        shown = start_schedule.preview(
            db_session,
            StartTarget(
                two_hour_print.id, None, RoutingStrategy.LEAST_BUSY, None, "farm"
            ),
            MORNING,
        )

        if shared:
            assert isinstance(shown, CheapestStart)
            assert shown.start_at == NIGHT
        else:
            assert shown == CheapestStartUnavailable(
                reason=CheapestUnavailable.PICK_PRINTER
            )

    def test_automatic_routing_prices_only_the_machine_the_file_was_sliced_for(
        self, db_session: Session
    ) -> None:
        artifact = a_gcode_artifact(db_session, "Voron cube")
        build_metadata(
            db_session, artifact, estimated_time_s=7200, printer_model="Voron 2.4"
        )
        voron = build_printer(db_session, model_name="Voron 2.4")
        build_printer(db_session, model_name="MK4")
        build_energy_tariff(db_session, voron, NIGHT_RATE)

        shown = start_schedule.preview(
            db_session,
            StartTarget(artifact.id, None, RoutingStrategy.LEAST_BUSY, None, None),
            MORNING,
        )

        assert isinstance(shown, CheapestStart)
        assert shown.start_at == NIGHT


@pytest.mark.usefixtures("evening")
class TestQueueWithAStart:
    def test_a_busy_printer_is_no_problem_before_the_start(
        self, db_session: Session, two_hour_print: File, operator: User
    ) -> None:
        busy = build_printer(db_session, status=PrinterStatus.PRINTING)

        job = queue(db_session, two_hour_print, busy, operator, at_time(NIGHT))

        assert (job.scheduled_start_at, job.blocked_reason) == (NIGHT, None)

    def test_every_copy_of_a_batch_gets_the_same_window(
        self,
        db_session: Session,
        two_hour_print: File,
        printer: Printer,
        operator: User,
    ) -> None:
        build_energy_tariff(db_session, printer)

        _, jobs = fleet.create_batch(
            db_session,
            BatchCreate(
                file_id=two_hour_print.id,
                quantity=3,
                strategy="manual",
                printer_id=printer.id,
                start=cheapest(),
            ),
            operator,
        )

        assert {(job.scheduled_start_at, job.latest_start_at) for job in jobs} == {
            (NIGHT, MORNING)
        }

    def test_refuses_a_cheapest_start_that_cannot_be_worked_out(
        self,
        db_session: Session,
        two_hour_print: File,
        printer: Printer,
        operator: User,
    ) -> None:
        with pytest.raises(OperationError, match="cheapest_start_no_tariff"):
            queue(db_session, two_hour_print, printer, operator, cheapest())


@pytest.mark.usefixtures("evening")
class TestChangeAStart:
    def test_start_now_answers_a_missed_window(
        self, db_session: Session, two_hour_print: File, printer: Printer, operator
    ) -> None:
        job = build_print_job(
            db_session,
            two_hour_print,
            printer=printer,
            hold_reason=ScheduleHoldReason.WINDOW_MISSED,
            **scheduled(EVENING - 3 * HOUR, EVENING - HOUR),
        )

        changed = fleet.update_queue_job(
            db_session, job.id, QueueJobUpdate(start=StartAsap()), operator
        )

        assert (changed.start_mode, changed.scheduled_start_at) == (None, None)
        assert (changed.latest_start_at, changed.hold_reason) == (None, None)

    def test_a_new_time_covers_every_waiting_copy(
        self, db_session: Session, two_hour_print: File, printer: Printer, operator
    ) -> None:
        _, (printed, second, third) = fleet.create_batch(
            db_session,
            BatchCreate(
                file_id=two_hour_print.id,
                quantity=3,
                strategy="manual",
                printer_id=printer.id,
            ),
            operator,
        )
        printed.state = PrintJobState.COMPLETED
        db_session.commit()

        fleet.update_queue_job(
            db_session, second.id, QueueJobUpdate(start=at_time(NIGHT)), operator
        )

        for job in (printed, second, third):
            db_session.refresh(job)
        assert [job.scheduled_start_at for job in (printed, second, third)] == [
            None,
            NIGHT,
            NIGHT,
        ]

    def test_an_edit_without_a_start_keeps_it(
        self, db_session: Session, two_hour_print: File, printer: Printer, operator
    ) -> None:
        job = queue(db_session, two_hour_print, printer, operator, at_time(NIGHT))

        changed = fleet.update_queue_job(
            db_session, job.id, QueueJobUpdate(priority="rush"), operator
        )

        assert changed.scheduled_start_at == NIGHT

    def test_moving_to_another_printer_follows_its_tariff(
        self, db_session: Session, two_hour_print: File, printer: Printer, operator
    ) -> None:
        other = build_printer(db_session, name="Other tariff")
        build_energy_tariff(db_session, printer)
        build_energy_tariff(
            db_session, other, ((0, 3, "0.30"), (3, 5, "0.10"), (5, 24, "0.30"))
        )
        job = queue(db_session, two_hour_print, printer, operator, cheapest())

        changed = fleet.update_queue_job(
            db_session,
            job.id,
            QueueJobUpdate(strategy="manual", printer_id=other.id),
            operator,
        )

        assert changed.scheduled_start_at == datetime(2026, 1, 6, 3)

    def test_a_printer_without_a_tariff_keeps_the_chosen_time(
        self, db_session: Session, two_hour_print: File, printer: Printer, operator
    ) -> None:
        other = build_printer(db_session, name="No tariff")
        build_energy_tariff(db_session, printer)
        job = queue(db_session, two_hour_print, printer, operator, cheapest())

        changed = fleet.update_queue_job(
            db_session,
            job.id,
            QueueJobUpdate(strategy="manual", printer_id=other.id),
            operator,
        )

        assert changed.scheduled_start_at == NIGHT

    def test_a_retry_starts_as_soon_as_possible(
        self, db_session: Session, two_hour_print: File, printer: Printer, operator
    ) -> None:
        job = build_print_job(
            db_session,
            two_hour_print,
            printer=printer,
            state=PrintJobState.FAILED,
            retryable=True,
            **scheduled(NIGHT, MORNING),
        )

        again = fleet.retry_queue_job(db_session, job.id, operator)

        assert (again.state, again.start_mode) == (PrintJobState.QUEUED, None)


@pytest.mark.usefixtures("evening")
class TestReplan:
    def _save_tariff(
        self,
        session: Session,
        monkeypatch: pytest.MonkeyPatch,
        printer: Printer,
        user: User,
        cheap_hour: int,
    ) -> None:
        monkeypatch.setattr(tariff_schedule, "utcnow", lambda: EVENING)
        day = [
            {"start_minute": 0, "end_minute": cheap_hour * 60, "rate_per_kwh": "0.3"},
            {
                "start_minute": cheap_hour * 60,
                "end_minute": cheap_hour * 60 + 120,
                "rate_per_kwh": "0.1",
            },
            {
                "start_minute": cheap_hour * 60 + 120,
                "end_minute": 1440,
                "rate_per_kwh": "0.3",
            },
        ]
        tariff_schedule.append(
            session,
            user,
            printer.id,
            CalendarWrite.model_validate(
                {
                    "kind": "calendar",
                    "previous_version": 1,
                    "currency": "EUR",
                    "zone": "UTC",
                    "weekdays": [day] * 7,
                }
            ),
        )

    def test_a_new_tariff_moves_the_jobs_waiting_for_it(
        self,
        db_session: Session,
        two_hour_print: File,
        printer: Printer,
        operator: User,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        elsewhere = build_printer(db_session, name="Elsewhere")
        for owner in (printer, elsewhere):
            build_energy_tariff(db_session, owner)
        moved = queue(db_session, two_hour_print, printer, operator, cheapest())
        fixed = queue(db_session, two_hour_print, printer, operator, at_time(NIGHT))
        other = queue(db_session, two_hour_print, elsewhere, operator, cheapest())

        self._save_tariff(db_session, monkeypatch, printer, operator, 4)

        for job in (moved, fixed, other):
            db_session.refresh(job)
        assert moved.scheduled_start_at == datetime(2026, 1, 6, 4)
        assert (fixed.scheduled_start_at, other.scheduled_start_at) == (NIGHT, NIGHT)

    def test_leaves_a_print_that_already_started(
        self,
        db_session: Session,
        two_hour_print: File,
        printer: Printer,
        operator: User,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        build_energy_tariff(db_session, printer)
        job = queue(db_session, two_hour_print, printer, operator, cheapest())
        db_session.exec(
            update(PrintJob)
            .where(col(PrintJob.id) == job.id)
            .values(state=PrintJobState.PRINTING)
        )
        db_session.commit()

        self._save_tariff(db_session, monkeypatch, printer, operator, 4)

        db_session.refresh(job)
        assert job.scheduled_start_at == NIGHT

    def test_leaves_the_copies_of_a_batch_that_already_began(
        self,
        db_session: Session,
        two_hour_print: File,
        printer: Printer,
        operator: User,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        build_energy_tariff(db_session, printer)
        _, (first, second) = fleet.create_batch(
            db_session,
            BatchCreate(
                file_id=two_hour_print.id,
                quantity=2,
                strategy="manual",
                printer_id=printer.id,
            ),
            operator,
        )
        for job in (first, second):
            start_schedule.apply(job, StartPlan(StartMode.CHEAPEST, NIGHT, MORNING))
        first.state = PrintJobState.PRINTING
        first.started_at = NIGHT + timedelta(minutes=1)
        db_session.commit()

        self._save_tariff(db_session, monkeypatch, printer, operator, 4)

        db_session.refresh(second)
        assert second.scheduled_start_at == NIGHT
        assert start_schedule.hold_missed(db_session, MORNING + HOUR) == 0

    def test_a_new_default_printer_brings_its_tariff(
        self, db_session: Session, two_hour_print: File, operator: User
    ) -> None:
        old = build_printer(db_session, name="Old default", is_default=True)
        new = build_printer(db_session, name="New default")
        build_energy_tariff(db_session, old)
        build_energy_tariff(
            db_session, new, ((0, 3, "0.30"), (3, 5, "0.10"), (5, 24, "0.30"))
        )
        job = fleet.enqueue_job(
            db_session,
            QueueJobCreate(
                file_id=two_hour_print.id, strategy="default", start=cheapest()
            ),
            operator,
        )

        fleet.update_routing(
            db_session, new.id, PrinterRoutingUpdate(is_default=True), operator
        )

        db_session.refresh(job)
        assert job.scheduled_start_at == datetime(2026, 1, 6, 3)
