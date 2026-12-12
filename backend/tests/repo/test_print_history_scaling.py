"""A bounded recent-history page should not sort the entire printing history."""

from datetime import timedelta

import pytest
from sqlalchemy import insert

from app.api.v1.models import get_model_print_jobs
from app.api.v1.printers import list_jobs
from app.core.time import utcnow
from app.db.models import (
    CollectionRole,
    OperatorGateState,
    PrinterRole,
    PrinterStatus,
    PrintJob,
    PrintJobState,
)
from app.modules.printing.fleet import list_queue_page
from app.modules.printing.fleet_overview import read_overview
from tests.factories import (
    build_collection,
    build_file,
    build_model,
    build_print_job,
    build_printer,
    build_user,
    grant_collection_role,
    grant_printer_role,
)
from tests.factories.library_scale import build_library_at_scale
from tests.factories.print_history import print_history_rows
from tests.fakes.sqlite_work import sqlite_work


class TestRecentHistory:
    def test_fixed_pages_do_bounded_work_as_history_grows(self, db_session):
        admin = build_user(db_session, superuser=True)
        models = [build_model(db_session, f"Part {i}") for i in range(10)]
        files = [build_file(db_session, model) for model in models]
        printers = [
            build_printer(db_session, name=f"Printer {i}").id for i in range(10)
        ]
        epoch = utcnow() - timedelta(days=10)
        previous = 0
        bounds = {}
        all_rows = []
        for size in (2000, 10000):
            added = list(
                print_history_rows(files, printers, range(previous, size), epoch)
            )
            if previous == 0:
                # The queue stays small while history grows. Some pending jobs
                # have no printer yet; a restricted operator cannot see them.
                for i in range(4):
                    added[i]["state"] = PrintJobState.QUEUED
                    added[i]["finished_at"] = None
                    added[i]["printer_id"] = None if i % 2 else printers[3]
            # Older installs can have several events with an identical timestamp.
            added[-2]["created_at"] = added[-3]["created_at"]
            db_session.execute(insert(PrintJob), added)
            db_session.commit()
            db_session.connection().exec_driver_sql("ANALYZE")
            all_rows.extend(added)
            live = sorted(
                (r for r in all_rows if r["deleted_at"] is None),
                key=lambda r: r["created_at"],
                reverse=True,
            )
            terminal = sorted(
                (r for r in live if r["finished_at"] is not None),
                key=lambda r: r["finished_at"],
                reverse=True,
            )
            active = sorted(
                (r for r in live if r["finished_at"] is None),
                key=lambda r: r["created_at"],
            )
            for owner in (0, 3):
                printer_id, model_id = printers[owner], models[owner].id
                allowed = set(printers) if owner == 0 else {printer_id}
                queue = [
                    r
                    for r in active
                    if r["printer_id"] in allowed
                    or (owner == 0 and r["printer_id"] is None)
                ]
                recent = [r for r in terminal if r["printer_id"] in allowed]
                readers = [
                    (
                        "printer",
                        lambda printer_id=printer_id: list_jobs(
                            printer_id, 20, admin, db_session
                        ),
                        [r for r in live if r["printer_id"] == printer_id][:20],
                    ),
                    (
                        "model",
                        lambda model_id=model_id: get_model_print_jobs(
                            model_id, admin, db_session
                        ),
                        [r for r in live if r["model_id"] == model_id][:50],
                    ),
                    (
                        "fleet",
                        lambda allowed=allowed, owner=owner: list_queue_page(
                            db_session,
                            visible_printer_ids=allowed,
                            include_unassigned_queue=owner == 0,
                            history_limit=20,
                            history_offset=10,
                        ),
                        queue + recent[10:30],
                    ),
                ]
                for name, read, expected in readers:
                    with sqlite_work(db_session) as work:
                        items = read()
                    assert [j.remote_filename for j in items] == [
                        r["remote_filename"] for r in expected
                    ]
                    bounds.setdefault((name, owner), []).append(work.instructions)
            previous = size
        assert all(large <= small + 5000 for small, large in bounds.values()), bounds

    @pytest.mark.parametrize("admin", [False, True])
    def test_workshop_overview_ignores_unrelated_finished_jobs(self, db_session, admin):
        user = build_user(db_session, superuser=admin)
        models = [build_model(db_session, f"Part {i}") for i in range(10)]
        files = [build_file(db_session, model) for model in models]
        running = build_printer(db_session, status=PrinterStatus.PRINTING)
        grant_printer_role(db_session, user, running, PrinterRole.CONTROL)
        printers = [running, *(build_printer(db_session) for _ in range(9))]
        printer_ids = [printer.id for printer in printers]
        epoch = utcnow() - timedelta(days=10)
        pending = build_print_job(
            db_session,
            files[0],
            printer=printers[0],
            state=PrintJobState.COMPLETED,
            operator_gate_state=OperatorGateState.PENDING,
        )
        ambiguous = build_print_job(
            db_session,
            files[1],
            printer=printers[0],
            state=PrintJobState.FAILED,
            error="dispatch_outcome_unknown",
        )
        another = build_print_job(
            db_session,
            files[1],
            printer=printers[1],
            state=PrintJobState.FAILED,
            error="dispatch_outcome_unknown",
        )
        build_print_job(
            db_session,
            files[1],
            printer=running,
            state=PrintJobState.FAILED,
            error="dispatch_outcome_unknown",
            dedupe_absorbed_at=utcnow(),
            dedupe_survivor_id=ambiguous.id,
        )
        grant_printer_role(db_session, user, printers[1], PrinterRole.VIEW)
        blocked = build_print_job(
            db_session,
            files[2],
            printer=printers[0],
            blocked_reason="printer_busy",
        )
        previous = 0
        instructions: dict[bool, list[int]] = {False: [], True: []}
        for size in (2_000, 20_000):
            history = list(
                print_history_rows(files, printer_ids, range(previous, size), epoch)
            )
            db_session.execute(insert(PrintJob), history)
            db_session.commit()
            for with_statistics in (False, True):
                connection = db_session.connection()
                if with_statistics:
                    connection.exec_driver_sql("ANALYZE")
                else:
                    connection.exec_driver_sql("ANALYZE sqlite_schema")
                    connection.exec_driver_sql("DELETE FROM sqlite_stat1")
                    connection.exec_driver_sql("ANALYZE sqlite_schema")

                with sqlite_work(db_session) as work:
                    overview = read_overview(db_session, user, {})
                instructions[with_statistics].append(work.instructions)
                expected_unknown = (
                    [another.id, ambiguous.id] if admin else [ambiguous.id]
                )
                assert [row.job.id for row in overview.attention] == [
                    *expected_unknown,
                    pending.id,
                    blocked.id,
                ]
                assert overview.running[0].next_job.id == blocked.id
            previous = size

        assert all(large <= small + 500 for small, large in instructions.values()), (
            instructions
        )

    @pytest.mark.parametrize("admin", [False, True])
    def test_workshop_overview_work_ignores_unrelated_models(self, db_session, admin):
        user = build_user(db_session, superuser=admin)
        printer = build_printer(db_session)
        collection = build_collection(db_session)
        grant_printer_role(db_session, user, printer, PrinterRole.PRINT)
        grant_collection_role(db_session, user, collection, CollectionRole.VIEW)
        model = build_model(db_session, collection=collection)
        artifact = build_file(db_session, model)
        build_print_job(
            db_session, artifact, printer=printer, blocked_reason="printer_busy"
        )

        instructions = []
        for added in (1_000, 9_000):
            build_library_at_scale(db_session, collections=2, models=added)
            db_session.connection().exec_driver_sql("ANALYZE")

            with sqlite_work(db_session) as work:
                overview = read_overview(db_session, user, {})
            instructions.append(work.instructions)
            assert overview.attention[0].job.model.id == model.id

        assert instructions[1] <= instructions[0] + 500, instructions
