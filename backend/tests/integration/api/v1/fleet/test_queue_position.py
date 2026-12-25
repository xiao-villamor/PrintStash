"""Append one job or a batch without loading the queue into the request."""

import pytest
from sqlalchemy import event

from app.core.time import utcnow
from app.db.models import PrintJob, PrintJobState
from tests.factories import a_gcode_artifact, build_print_job, build_printer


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
