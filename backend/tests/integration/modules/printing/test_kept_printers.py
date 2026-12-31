"""A printer is free at the hour somebody scheduled a print on it.

The person is asleep or away at that hour, so a long print that slipped in first
breaks the promise and nobody notices until morning. Keeping the printer idle
for days would be just as wrong, so a print that surely ends before goes first.
"""

from datetime import datetime, timedelta

import pytest
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import (
    File,
    Printer,
    PrintJob,
    RoutingStrategy,
    ScheduleHoldReason,
    StartMode,
)
from app.modules.printing import kept_printers, printer_jobs, start_schedule
from tests.factories import (
    a_gcode_artifact,
    build_metadata,
    build_model,
    build_print_job,
    build_printer,
)
from tests.factories.printable import SlicedPlate, build_printable_plates

HOUR = timedelta(hours=1)
KEPT = start_schedule.KEPT_FOR_SCHEDULED_PRINT


def in_time(delta: timedelta) -> datetime:
    return utcnow().replace(tzinfo=None) + delta


@pytest.fixture
def printer(db_session: Session) -> Printer:
    return build_printer(db_session, name="Night printer", is_default=True)


@pytest.fixture
def lasting(db_session: Session):
    """G-code whose slicer estimate is this long, or that has none."""

    def build(duration: timedelta | None) -> File:
        artifact = a_gcode_artifact(db_session, f"Print of {duration}")
        if duration is not None:
            build_metadata(
                db_session, artifact, estimated_time_s=int(duration.total_seconds())
            )
        return artifact

    return build


@pytest.fixture
def scheduled(db_session: Session, printer: Printer, lasting):
    def build(start: timedelta, **overrides: object) -> PrintJob:
        values: dict[str, object] = {
            "printer": printer,
            "queue_position": 2,
            "start_mode": StartMode.AT_TIME,
            "scheduled_start_at": in_time(start),
            **overrides,
        }
        return build_print_job(db_session, lasting(HOUR), **values)

    return build


def claimed_id() -> int | None:
    claim = printer_jobs._claim_next_sync()
    return claim.job_id if claim is not None else None


class TestClaim:
    @pytest.mark.parametrize(
        ("duration", "start", "goes_first"),
        [
            pytest.param(2 * HOUR, 3 * HOUR, True, id="ends-before"),
            pytest.param(4 * HOUR, 3 * HOUR, False, id="ends-after"),
            pytest.param(None, 3 * HOUR, False, id="unknown-within-a-day"),
            pytest.param(None, 30 * HOUR, True, id="unknown-days-before"),
        ],
    )
    def test_only_a_print_that_ends_in_time_goes_first(
        self,
        db_session: Session,
        printer: Printer,
        lasting,
        scheduled,
        duration: timedelta | None,
        start: timedelta,
        goes_first: bool,
    ) -> None:
        scheduled(start)
        other = build_print_job(
            db_session, lasting(duration), printer=printer, queue_position=1
        )

        assert claimed_id() == (other.id if goes_first else None)

        db_session.refresh(other)
        assert other.blocked_reason == (None if goes_first else KEPT)

    @pytest.mark.parametrize(
        ("plates", "plate", "goes_first"),
        [
            pytest.param({1: 1800, 2: 4 * 3600}, 1, True, id="short-plate"),
            pytest.param({1: 1800, 2: 4 * 3600}, 2, False, id="long-plate"),
            pytest.param({1: 1800}, None, True, id="only-plate"),
            pytest.param({1: 1800, 2: None}, 2, False, id="plate-without-estimate"),
        ],
    )
    def test_a_plate_is_judged_by_its_own_estimate(
        self,
        db_session: Session,
        printer: Printer,
        scheduled,
        plates: dict[int, int | None],
        plate: int | None,
        goes_first: bool,
    ) -> None:
        scheduled(3 * HOUR)
        project = build_printable_plates(
            db_session,
            build_model(db_session),
            {
                number: SlicedPlate(machine=None, nozzle_mm=None, seconds=seconds)
                for number, seconds in plates.items()
            },
        )
        other = build_print_job(
            db_session, project, printer=printer, queue_position=1, plate_index=plate
        )

        claimed_id()

        db_session.refresh(other)
        assert (other.blocked_reason == KEPT) is not goes_first

    def test_the_scheduled_print_starts_before_what_waited_for_it(
        self, db_session: Session, printer: Printer, lasting, scheduled
    ) -> None:
        due = scheduled(-HOUR)
        build_print_job(db_session, lasting(HOUR), printer=printer, queue_position=1)

        assert claimed_id() == due.id

    def test_the_earlier_of_two_scheduled_prints_goes_first(
        self, db_session: Session, printer: Printer, scheduled
    ) -> None:
        scheduled(-HOUR, queue_position=1)
        earlier = scheduled(-2 * HOUR, queue_position=2)

        assert claimed_id() == earlier.id

    def test_a_kept_printer_sends_an_automatic_print_elsewhere(
        self, db_session: Session, lasting, scheduled
    ) -> None:
        scheduled(HOUR)
        free = build_printer(db_session, name="Free")
        other = build_print_job(
            db_session, lasting(4 * HOUR), routing_strategy=RoutingStrategy.LEAST_BUSY
        )

        assert claimed_id() == other.id

        db_session.refresh(other)
        assert other.printer_id == free.id

    def test_an_automatic_print_says_what_it_waits_for(
        self, db_session: Session, lasting, scheduled
    ) -> None:
        scheduled(HOUR)
        other = build_print_job(
            db_session, lasting(4 * HOUR), routing_strategy=RoutingStrategy.LEAST_BUSY
        )

        assert claimed_id() is None

        db_session.refresh(other)
        assert other.blocked_reason == KEPT


class TestStarts:
    @pytest.mark.parametrize(
        "overrides",
        [
            pytest.param(
                {"hold_reason": ScheduleHoldReason.WINDOW_MISSED},
                id="held-for-a-person",
            ),
            pytest.param({"deleted_at": datetime(2026, 1, 1)}, id="deleted"),
            pytest.param(
                {"routing_strategy": RoutingStrategy.LEAST_BUSY},
                id="any-printer-will-do",
            ),
            pytest.param(
                {
                    "scheduled_start_at": datetime(2026, 1, 1),
                    "blocked_reason": "printer_access_revoked",
                },
                id="due-but-cannot-start",
            ),
        ],
    )
    def test_a_print_that_will_not_start_there_keeps_nothing(
        self, db_session: Session, scheduled, overrides: dict[str, object]
    ) -> None:
        scheduled(HOUR, **overrides)

        assert kept_printers.starts(db_session, in_time(timedelta())) == {}

    def test_a_print_for_the_default_printer_keeps_it(
        self, db_session: Session, printer: Printer, scheduled
    ) -> None:
        job = scheduled(HOUR, routing_strategy=RoutingStrategy.DEFAULT, printer=None)

        assert kept_printers.starts(db_session, in_time(timedelta())) == {
            printer.id: job.scheduled_start_at
        }

    def test_the_first_of_several_starts_counts(
        self, db_session: Session, printer: Printer, scheduled
    ) -> None:
        scheduled(5 * HOUR)
        first = scheduled(HOUR)

        assert kept_printers.starts(db_session, in_time(timedelta())) == {
            printer.id: first.scheduled_start_at
        }
