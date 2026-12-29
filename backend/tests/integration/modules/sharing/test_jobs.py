"""``sharing.request_retention``: closed print requests are deleted every hour.

A closed request is only kept so both sides can look it up for a while. It holds a
stranger's name and contact, so it goes once the retention period ends. An open
request stays however old it is, because someone still waits for an answer.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlmodel import Session, select

from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import Job, PrintRequest, PrintRequestState
from app.modules.sharing import jobs as sharing_jobs
from app.modules.work.submission import submit

(RETENTION,) = sharing_jobs.definitions()


class TestRequestRetention:
    def test_runs_every_hour(self, db_session: Session) -> None:
        assert RETENTION.source is not None
        assert RETENTION.source.cron(db_session) == "20 * * * *"  # type: ignore[attr-defined]

    def test_deletes_only_requests_closed_before_the_period(
        self,
        db_session: Session,
        work_engine,
        make_user,
        make_collection,
        make_model,
        make_collection_share_link,
        make_print_request,
        make_job,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setitem(_overlay, "print_request_retention_days", 10)
        shelf = make_collection()
        model = make_model(collection=shelf)
        link = make_collection_share_link(shelf, make_user(), allow_requests=True)
        old, recent = utcnow() - timedelta(days=11), utcnow() - timedelta(days=9)
        make_print_request(link, model, state=PrintRequestState.DECLINED, closed_at=old)
        make_print_request(link, model, state=PrintRequestState.READY, closed_at=old)
        kept = [
            make_print_request(
                link, model, state=PrintRequestState.READY, closed_at=recent
            ).id,
            make_print_request(link, model, created_at=old).id,
        ]
        job = make_job(kind=RETENTION.name, subject=f"{RETENTION.name}@now")

        submit(job.id)
        work_engine.run_one()

        db_session.expire_all()
        assert list(db_session.exec(select(PrintRequest.id))) == kept
        row = db_session.get(Job, job.id)
        assert row is not None
        assert json.loads(row.status_json)["result"] == {"outcome": 2}
