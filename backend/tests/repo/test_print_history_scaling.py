"""A bounded recent-history page should not sort the entire printing history."""

from datetime import timedelta

from sqlalchemy import insert

from app.api.v1.models import get_model_print_jobs
from app.api.v1.printers import list_jobs
from app.core.time import utcnow
from app.db.models import PrintJob, PrintJobState
from app.modules.printing.fleet import list_queue_page
from tests.factories import build_file, build_model, build_printer, build_user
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
