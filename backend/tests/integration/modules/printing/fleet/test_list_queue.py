"""Reading the queue, scoped to what the caller may see.

The queue is fleet-wide but printer permissions are not, so the listing takes the
printer ids the caller has a role on and shows only jobs assigned to them. The
case worth pinning is the empty one: a caller with no printer roles must get an
empty queue, not the whole fleet's.

That direction matters because the obvious implementation of "filter by these
ids" degenerates on an empty set. A `WHERE printer_id IN ()` that is optimised
away, or a falsy check that skips the filter entirely, both turn "you may see
nothing" into "you may see everything" — and nothing else in the request would
notice.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import insert
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import OperatorGateState, PrintJob, PrintJobState
from app.db.stored_ids import stored_id
from app.modules.printing import queue_page
from tests.factories import a_gcode_artifact, build_print_job, build_printer
from tests.factories.print_history import print_history_rows
from tests.fakes.sqlite_work import sqlite_work


class TestListQueuePage:
    @pytest.mark.usefixtures("no_planner_statistics")
    def test_bounds_multi_printer_history_without_statistics(self, db_session):
        artifact = a_gcode_artifact(db_session, "Plate")
        printers = [stored_id(build_printer(db_session)) for _ in range(10)]
        visible = set(printers[:-1])
        history = list(
            print_history_rows(
                [artifact] * 10, printers, range(2000), utcnow() - timedelta(days=2)
            )
        )
        db_session.execute(insert(PrintJob), history)
        db_session.commit()
        expected = [
            row["remote_filename"]
            for row in reversed(history)
            if row["deleted_at"] is None and row["printer_id"] in visible
        ]

        with sqlite_work(db_session) as work:
            page = queue_page.list_queue_page(
                db_session,
                visible_printer_ids=visible,
                history_limit=20,
            )

        assert [job.remote_filename for job in page] == expected[:20]
        assert work.instructions < 60_000

    @pytest.mark.usefixtures("no_planner_statistics")
    @pytest.mark.parametrize("statistics", [False, True])
    def test_ignores_newer_history_of_a_hidden_printer(self, db_session, statistics):
        artifact = a_gcode_artifact(db_session, "Plate")
        first, second, hidden = (stored_id(build_printer(db_session)) for _ in range(3))
        epoch = utcnow() - timedelta(days=5)
        older = list(
            print_history_rows([artifact] * 10, [first, second] * 5, range(40), epoch)
        )
        newer = print_history_rows(
            [artifact] * 10, [hidden] * 10, range(40, 5000), epoch
        )
        db_session.execute(insert(PrintJob), [*older, *newer])
        db_session.commit()
        if statistics:
            db_session.connection().exec_driver_sql("ANALYZE")
        expected = [
            row["remote_filename"]
            for row in reversed(older)
            if row["deleted_at"] is None
        ]

        with sqlite_work(db_session) as work:
            page = queue_page.list_queue_page(
                db_session, visible_printer_ids={first, second}, history_limit=20
            )

        assert [job.remote_filename for job in page] == expected[:20]
        assert work.instructions < 15_000

    @pytest.mark.parametrize(
        ("offset", "expected"), [(0, [0, 1]), (1, [1, 2]), (2, [2]), (2**63 - 1, [])]
    )
    def test_pages_the_history_of_several_printers(
        self, db_session: Session, offset: int, expected: list[int]
    ) -> None:
        artifact = a_gcode_artifact(db_session, "Plate")
        printers = [build_printer(db_session) for _ in range(2)]
        newest_first = [
            build_print_job(
                db_session,
                artifact,
                printer=printers[i % 2],
                state=PrintJobState.COMPLETED,
                finished_at=utcnow() - timedelta(minutes=i),
            ).id
            for i in range(3)
        ]

        page = queue_page.list_queue_page(
            db_session,
            visible_printer_ids={stored_id(printer) for printer in printers},
            history_limit=2,
            history_offset=offset,
        )

        assert [newest_first.index(job.id) for job in page] == expected

    def test_shows_nothing_to_a_caller_with_no_printer_roles(
        self, db_session: Session
    ) -> None:
        # The dangerous degeneration: an empty allow-list read as "no filter".
        assert queue_page.list_queue_page(db_session, visible_printer_ids=set()) == []

    def test_offers_every_unreleased_bed_with_the_newest_history(
        self, db_session: Session
    ) -> None:
        artifact = a_gcode_artifact(db_session, "Plate")
        held, hidden, busy = (build_printer(db_session) for _ in range(3))
        now = utcnow()

        def finished(printer, minutes_ago: int, **gate) -> int | None:
            return build_print_job(
                db_session,
                artifact,
                printer=printer,
                state=PrintJobState.COMPLETED,
                finished_at=now - timedelta(minutes=minutes_ago),
                **gate,
            ).id

        pending = {"operator_gate_state": OperatorGateState.PENDING}
        newest = [finished(busy, 1, **pending), finished(busy, 2)]
        finished(busy, 3)
        waiting = [finished(held, 60, **pending), finished(held, 90, **pending)]
        finished(hidden, 60, **pending)
        visible = {stored_id(held), stored_id(busy)}

        def page(offset: int) -> list[int | None]:
            rows = queue_page.list_queue_page(
                db_session,
                history_limit=2,
                history_offset=offset,
                visible_printer_ids=visible,
            )
            return [job.id for job in rows]

        assert page(0) == [*newest, *waiting]
        assert page(3) == waiting


class TestListQueue:
    def test_reports_an_empty_queue_when_nothing_is_queued(
        self, db_session: Session
    ) -> None:
        assert queue_page.list_queue_page(db_session) == []
