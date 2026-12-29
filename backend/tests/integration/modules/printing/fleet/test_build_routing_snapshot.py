"""Which printers routing leaves alone because a job was just handed to them.

A direct send holds a lease only until its start is acknowledged. Until the
printer reports the print, its stored status still says ready, so the job itself
is the only evidence that the bed is about to be used.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlmodel import Session

from app.db.models import PrinterProvider, PrinterStatus, PrintJobState
from app.modules.printing import fleet
from app.modules.printing.dispatch_leases import (
    NEXT_RUN_NAMED_FOR,
    START_OBSERVATION_MAX_AGE,
)
from tests._statements import StatementLog
from tests.factories import a_gcode_artifact, build_print_job, build_printer

NOW = datetime(2026, 12, 21, 12, 0)
AN_INSTANT = timedelta(microseconds=1)
SLOW_FIRST_REPORT = timedelta(seconds=45)
LONGEST_RECORDED_WAIT = timedelta(minutes=3, seconds=30)


@pytest.fixture(autouse=True)
def _frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fleet, "utcnow", lambda: NOW)


class TestDispatchingPrinters:
    @pytest.mark.parametrize(
        ("overrides", "busy"),
        [
            pytest.param({"state": PrintJobState.UPLOADING}, True, id="uploading"),
            pytest.param(
                {"state": PrintJobState.STARTED, "start_confirmed_at": NOW},
                True,
                id="just-started",
            ),
            pytest.param(
                {
                    "state": PrintJobState.STARTED,
                    "start_confirmed_at": NOW - SLOW_FIRST_REPORT,
                },
                True,
                id="awaiting-its-first-report",
            ),
            pytest.param(
                {
                    "state": PrintJobState.STARTED,
                    "start_confirmed_at": NOW - START_OBSERVATION_MAX_AGE,
                },
                True,
                id="last-instant",
            ),
            pytest.param(
                {
                    "state": PrintJobState.STARTED,
                    "start_confirmed_at": NOW - START_OBSERVATION_MAX_AGE - AN_INSTANT,
                },
                False,
                id="never-observed",
            ),
            pytest.param({"state": PrintJobState.STARTED}, False, id="unconfirmed"),
            pytest.param(
                {
                    "state": PrintJobState.STARTED,
                    "start_confirmed_at": NOW,
                    "deleted_at": NOW,
                },
                False,
                id="trashed",
            ),
            pytest.param(
                {"state": PrintJobState.COMPLETED, "start_confirmed_at": NOW},
                False,
                id="finished",
            ),
        ],
    )
    def test_a_job_handed_to_a_printer_reserves_it_until_it_should_have_shown(
        self, db_session: Session, overrides: dict[str, object], busy: bool
    ) -> None:
        printer = build_printer(db_session, status=PrinterStatus.READY)
        idle = build_printer(db_session, status=PrinterStatus.READY)
        build_print_job(
            db_session, a_gcode_artifact(db_session), printer=printer, **overrides
        )

        reserved = fleet.build_routing_snapshot(db_session).dispatching_printer_ids

        assert reserved == ({printer.id} if busy else set())
        assert idle.id not in reserved

    @pytest.mark.parametrize(
        ("waited", "busy"),
        [
            pytest.param(LONGEST_RECORDED_WAIT, True, id="longest-recorded-wait"),
            pytest.param(NEXT_RUN_NAMED_FOR, True, id="last-instant"),
            pytest.param(NEXT_RUN_NAMED_FOR + AN_INSTANT, False, id="never-observed"),
        ],
    )
    def test_a_bambu_stays_reserved_while_it_still_shows_the_print_before(
        self, db_session: Session, waited: timedelta, busy: bool
    ) -> None:
        printer = build_printer(
            db_session, provider=PrinterProvider.BAMBU_LAN, status=PrinterStatus.READY
        )
        build_print_job(
            db_session,
            a_gcode_artifact(db_session),
            printer=printer,
            state=PrintJobState.STARTED,
            start_confirmed_at=NOW - waited,
        )

        reserved = fleet.build_routing_snapshot(db_session).dispatching_printer_ids

        assert reserved == ({printer.id} if busy else set())

    def test_the_check_costs_the_same_for_every_fleet_size(
        self, db_session: Session
    ) -> None:
        artifact = a_gcode_artifact(db_session)
        costs = []
        for printers in (1, 9):
            for _ in range(printers):
                build_print_job(
                    db_session,
                    artifact,
                    printer=build_printer(db_session, status=PrinterStatus.READY),
                    state=PrintJobState.STARTED,
                    start_confirmed_at=NOW,
                )
            db_session.expire_all()
            with StatementLog().recording() as log:
                snapshot = fleet.build_routing_snapshot(db_session)
            costs.append(len(log.statements))

        assert len(snapshot.dispatching_printer_ids) == 10
        assert costs[0] == costs[1]
