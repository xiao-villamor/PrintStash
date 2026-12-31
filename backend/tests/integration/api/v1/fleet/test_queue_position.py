"""Append one job or a batch without loading the queue into the request."""

from datetime import timedelta

import pytest
from sqlalchemy import event
from sqlmodel import col, update

from app.core.time import utcnow
from app.db.models import PrintJob, PrintJobState
from tests.factories import a_gcode_artifact, build_print_job, build_printer
from tests.factories.print_history_scale import build_print_history_at_scale
from tests.fakes.sqlite_work import query_plans, sqlite_work


class TestQueuePosition:
    @pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
    def test_appends_after_the_last_live_queue_position(
        self, client, auth_headers, db_session, batch
    ):
        printer = build_printer(db_session)
        artifact = a_gcode_artifact(db_session, dispatchable=True)
        existing = {
            build_print_job(db_session, artifact, printer=printer, queue_position=n).id
            for n in (1, 3, 5, 9)
        }
        build_print_job(db_session, artifact, queue_position=21, deleted_at=utcnow())
        build_print_job(
            db_session, artifact, queue_position=30, state=PrintJobState.COMPLETED
        )
        payload = {"file_id": artifact.id, "strategy": "least_busy"}
        if batch:
            payload["quantity"] = 2
        loaded = set()

        def remember(job, _context):
            loaded.add(job.id)

        event.listen(PrintJob, "load", remember)
        try:
            response = client.post(
                "/api/v1/fleet/batches" if batch else "/api/v1/fleet/queue",
                headers=auth_headers,
                json=payload,
            )
        finally:
            event.remove(PrintJob, "load", remember)

        assert response.status_code == 201, response.text
        added = response.json()["jobs"] if batch else [response.json()]
        assert [row["queue_position"] for row in added] == ([10, 11] if batch else [10])
        assert loaded.isdisjoint(existing)

    @pytest.mark.usefixtures("no_planner_statistics")
    @pytest.mark.parametrize("statistics", ["absent", "fresh", "stale"])
    @pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
    def test_append_work_excludes_finished_history(
        self,
        client,
        auth_headers,
        db_session,
        make_model,
        sql_statements,
        statistics,
        batch,
    ):
        printer = build_printer(db_session)
        artifact = a_gcode_artifact(db_session, dispatchable=True)
        build_print_job(db_session, artifact, printer=printer, queue_position=9)
        payload = {"file_id": artifact.id, "strategy": "least_busy"}
        if batch:
            payload["quantity"] = 2
        path = "/api/v1/fleet/batches" if batch else "/api/v1/fleet/queue"

        def append(extra):
            model = make_model(f"Past prints {extra}")
            build_print_history_at_scale(
                db_session,
                model_ids=[model.id],
                printer_ids=[printer.id],
                prints=extra,
                start=utcnow() - timedelta(days=2),
                spacing=timedelta(seconds=1),
            )
            db_session.exec(
                update(PrintJob)
                .where(PrintJob.model_id == model.id)
                .values(queue_position=col(PrintJob.id) + 10)
            )
            if statistics == "fresh" or (statistics == "stale" and extra == 100):
                db_session.connection().exec_driver_sql("ANALYZE print_jobs")
            db_session.commit()
            with (
                query_plans(db_session) as plans,
                sqlite_work(db_session) as work,
                sql_statements.recording() as statements,
            ):
                response = client.post(path, headers=auth_headers, json=payload)
            assert response.status_code == 201, response.text
            jobs = response.json()["jobs"] if batch else [response.json()]
            assert [job["queue_position"] for job in jobs] == (
                [10, 11] if batch else [10]
            )
            db_session.exec(
                update(PrintJob)
                .where(col(PrintJob.id).in_([job["id"] for job in jobs]))
                .values(state=PrintJobState.COMPLETED)
            )
            db_session.commit()
            assert work.instructions > 0
            assert statements.count > 0 and statements.max_bound_parameters > 0
            shape = statements.count, statements.max_bound_parameters
            return (
                work.instructions,
                shape,
                [plan for plan in plans if "print_jobs" in plan],
            )

        small, initial, _ = append(100)
        large, grown, plans = append(900)
        assert plans
        assert grown[0] <= initial[0]
        assert grown[1] <= initial[1]
        assert large - small < 1_000, (small, large, plans)
