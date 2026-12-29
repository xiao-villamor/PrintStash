"""A print asked for in the slicer enters the ordinary queue, once.

The upload Job ends long after the slicer's request. In between, the server can
restart, the key can be revoked or the printer taken away, so the request is a
row that is checked again when the Revision is ready.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    ApiKey,
    ApiKeyAccess,
    ArtifactDerivative,
    CollectionRole,
    DerivativeKind,
    DerivativeState,
    File,
    Job,
    JobKind,
    JobState,
    PrinterPermission,
    PrinterRole,
    PrintJob,
    PrintJobState,
    SlicerPrintRequest,
    SlicerPrintState,
    User,
)
from app.modules.printing import fleet, restored_jobs, slicer_prints, slicer_queue
from app.modules.printing.slicer_queue import SlicerPrintSource
from app.modules.work import service
from app.modules.work.jobs import jobs
from tests.factories import (
    build_api_key,
    build_collection,
    build_derivative,
    build_printer,
    build_user,
    grant_collection_role,
    grant_printer_role,
)

GCODE = b"; filament_type = PLA\nG28\nG1 X10 Y10 E1\n"


@pytest.fixture(autouse=True)
def _storage(local_storage) -> None:
    """Every accepted upload is staged on disk."""


class Requested:
    """One member who sent a file with "Upload and print"."""

    def __init__(self, client, session: Session, engine) -> None:
        self.client = client
        self.session = session
        self.engine = engine
        self.user = build_user(session, "operator")
        self.collection = build_collection(session, "Parts")
        grant_collection_role(session, self.user, self.collection, CollectionRole.EDIT)
        self.printer = build_printer(session)
        self.permission = grant_printer_role(
            session, self.user, self.printer, PrinterRole.PRINT
        )
        self.key, self.secret = build_api_key(
            session, self.user, access=ApiKeyAccess.SLICER_PRINT
        )

    def send(self, content: bytes = GCODE, **fields: str) -> str:
        response = self.client.post(
            f"/slicer/printers/{self.printer.id}/api/files/local",
            headers={"X-Api-Key": self.secret},
            data={"print": "true", "path": "Parts", **fields},
            files={"file": ("part.gcode", content, "application/octet-stream")},
        )
        assert response.status_code == 201, response.text
        return response.json()["printstash"]["job_id"]

    def settle(self) -> None:
        """Finish the upload, then let the delayed check run."""
        self.engine.drain()
        self.engine.advance(60)
        self.engine.drain()

    def wanted(self, upload_job_id: str) -> SlicerPrintRequest:
        self.session.expire_all()
        return self.session.get_one(SlicerPrintRequest, upload_job_id)

    def prints(self) -> list[PrintJob]:
        self.session.expire_all()
        return list(self.session.exec(select(PrintJob)).all())

    def queue_job(self) -> Job:
        self.session.expire_all()
        return self.session.exec(
            select(Job).where(Job.kind == JobKind.PRINTING_SLICER_QUEUE)
        ).one()


@pytest.fixture
def requested(client, db_session, work_engine) -> Requested:
    return Requested(client, db_session, work_engine)


class TestQueueing:
    def test_queues_the_uploaded_revision_for_the_printer(self, requested) -> None:
        upload_job_id = requested.send()

        requested.settle()

        [queued] = requested.prints()
        assert (queued.printer_id, queued.requested_by, queued.state) == (
            requested.printer.id,
            requested.user.id,
            PrintJobState.QUEUED,
        )
        assert requested.wanted(upload_job_id).state is SlicerPrintState.QUEUED

    def test_waits_for_the_upload_to_finish(self, requested, db_session) -> None:
        requested.send()

        pending = SlicerPrintSource().pending(db_session, now=utcnow(), limit=10)

        assert pending == []

    def test_waits_for_the_parsed_file_details(self, requested, db_session) -> None:
        requested.send()
        requested.settle()
        self._reopen_with_details(db_session, DerivativeState.RUNNING)

        pending = SlicerPrintSource().pending(db_session, now=utcnow(), limit=10)

        assert pending == []

    @pytest.mark.parametrize(
        ("state", "attempts"),
        [
            (DerivativeState.READY, 1),
            (DerivativeState.SKIPPED, 1),
            (DerivativeState.CANCELLED, 1),
            (DerivativeState.FAILED, 99),
        ],
    )
    def test_goes_on_once_the_details_cannot_change(
        self, requested, db_session, state, attempts
    ) -> None:
        requested.send()
        requested.settle()
        self._reopen_with_details(db_session, state, attempts=attempts)

        pending = SlicerPrintSource().pending(db_session, now=utcnow(), limit=10)

        assert len(pending) == 1

    def test_stops_waiting_for_details_that_never_come(
        self, requested, db_session
    ) -> None:
        requested.send()
        requested.settle()
        self._reopen_with_details(db_session, DerivativeState.RUNNING)

        pending = SlicerPrintSource().pending(
            db_session, now=utcnow() + timedelta(minutes=11), limit=10
        )

        assert len(pending) == 1

    def test_offers_no_more_than_it_was_asked_for(self, requested, db_session) -> None:
        requested.send()
        requested.send(GCODE + b"G1 X20\n")
        requested.settle()
        for wanted in db_session.exec(select(SlicerPrintRequest)).all():
            wanted.state = SlicerPrintState.WAITING
            wanted.settled_at = None
            db_session.add(wanted)
        db_session.commit()
        source = SlicerPrintSource()

        offered = [
            len(source.pending(db_session, now=utcnow(), limit=limit))
            for limit in (0, 1, 5)
        ]

        assert offered == [0, 1, 2]

    def test_checks_again_soon_while_a_print_waits(self, requested, db_session) -> None:
        requested.send()
        now = utcnow()

        due = SlicerPrintSource().next_due(db_session, now=now)

        assert due is not None
        assert timedelta(seconds=2) <= due - now <= timedelta(minutes=1)

    def test_never_checks_while_no_print_waits(self, db_session) -> None:
        assert SlicerPrintSource().next_due(db_session, now=utcnow()) is None

    def _reopen_with_details(
        self, session: Session, state: DerivativeState, *, attempts: int = 1
    ) -> None:
        session.expire_all()
        wanted = session.exec(select(SlicerPrintRequest)).one()
        wanted.state = SlicerPrintState.WAITING
        wanted.settled_at = None
        details = session.exec(
            select(ArtifactDerivative).where(
                ArtifactDerivative.kind == DerivativeKind.METADATA
            )
        ).one()
        file = session.get_one(File, details.file_id)
        session.add(wanted)
        session.delete(details)
        session.commit()
        build_derivative(
            session, file, DerivativeKind.METADATA, state=state, attempts=attempts
        )


class TestScale:
    def test_reads_waiting_prints_through_their_indexes(
        self, requested, db_session
    ) -> None:
        requested.send()
        source = SlicerPrintSource()
        emitted: list[tuple[str, object]] = []

        def before(_conn, _cursor, statement, parameters, _context, _many) -> None:
            if "FROM slicer_print_requests" in statement:
                emitted.append((statement, parameters))

        engine = db_session.get_bind()
        event.listen(engine, "before_cursor_execute", before)
        try:
            source.pending(db_session, now=utcnow(), limit=10)
            source.next_due(db_session, now=utcnow())
        finally:
            event.remove(engine, "before_cursor_execute", before)

        steps = [
            row[3]
            for statement, parameters in emitted
            for row in db_session.connection()
            .exec_driver_sql(f"EXPLAIN QUERY PLAN {statement}", parameters)
            .all()
        ]
        assert len(emitted) == 2
        assert [step for step in steps if "ix_slicer_print_requests_waiting" in step]
        assert [
            step
            for step in steps
            if step.startswith("SCAN")
            and "ix_slicer_print_requests_waiting" not in step
        ] == []


class TestExactlyOnce:
    def test_queueing_a_settled_request_again_adds_nothing(
        self, requested, db_session
    ) -> None:
        upload_job_id = requested.send()
        requested.settle()

        assert slicer_queue._enqueue(db_session, upload_job_id) is None

        assert len(requested.prints()) == 1

    def test_a_crash_before_the_commit_leaves_the_request_waiting(
        self, requested, db_session, monkeypatch
    ) -> None:
        upload_job_id = requested.send()
        requested.engine.drain()

        def dies(*_args, **_kwargs):
            raise KeyboardInterrupt

        monkeypatch.setattr(fleet, "enqueue_job", dies)
        with pytest.raises(KeyboardInterrupt):
            slicer_queue._enqueue(db_session, upload_job_id)
        db_session.rollback()

        assert requested.wanted(upload_job_id).state is SlicerPrintState.WAITING

    def test_a_request_withdrawn_meanwhile_queues_nothing(
        self, requested, db_session
    ) -> None:
        upload_job_id = requested.send()
        requested.engine.drain()
        slicer_prints.refuse(
            db_session, upload_job_id, slicer_prints.SlicerPrintRefusal.CANCELLED
        )
        db_session.commit()

        assert slicer_queue._enqueue(db_session, upload_job_id) is None

        assert requested.prints() == []

    def test_sending_the_file_again_queues_a_second_print(self, requested) -> None:
        for _ in range(2):
            requested.send()
            requested.settle()

        queued = requested.prints()
        assert len(queued) == 2
        assert len({job.file_id for job in queued}) == 1


class TestRefusals:
    """What was allowed at upload is checked again when it is queued."""

    def _refused(self, requested, upload_job_id: str) -> str | None:
        wanted = requested.wanted(upload_job_id)
        assert wanted.state is SlicerPrintState.REFUSED
        assert requested.prints() == []
        return wanted.refusal_code

    def test_refuses_a_key_revoked_meanwhile(self, requested, db_session) -> None:
        upload_job_id = requested.send()
        db_session.get_one(ApiKey, requested.key.id).revoked_at = utcnow()
        db_session.commit()

        requested.settle()

        assert self._refused(requested, upload_job_id) == "slicer_key_not_allowed"

    def test_refuses_a_user_disabled_meanwhile(self, requested, db_session) -> None:
        upload_job_id = requested.send()
        requested.engine.drain()
        db_session.get_one(User, requested.user.id).is_active = False
        db_session.commit()

        requested.settle()

        assert self._refused(requested, upload_job_id) == "slicer_key_not_allowed"

    def test_refuses_a_print_role_removed_meanwhile(
        self, requested, db_session
    ) -> None:
        upload_job_id = requested.send()
        db_session.get_one(
            PrinterPermission, requested.permission.id
        ).role = PrinterRole.VIEW
        db_session.commit()

        requested.settle()

        assert self._refused(requested, upload_job_id) == "printer_permission_denied"

    def test_refuses_a_printer_trashed_meanwhile(self, requested, db_session) -> None:
        upload_job_id = requested.send()
        requested.printer.deleted_at = utcnow()
        db_session.add(requested.printer)
        db_session.commit()

        requested.settle()

        assert self._refused(requested, upload_job_id) == "printer_not_found"

    def test_refuses_when_the_upload_failed(self, requested) -> None:
        upload_job_id = requested.send()
        service.cancel(upload_job_id, actor=requested.user)

        requested.settle()

        assert self._refused(requested, upload_job_id) == "slicer_upload_missing"

    def test_refuses_what_the_queue_refuses(self, requested, monkeypatch) -> None:
        upload_job_id = requested.send()

        def mismatch(*_args, **_kwargs):
            raise fleet.FleetError("material_mismatch_confirmation_required")

        monkeypatch.setattr(fleet, "enqueue_job", mismatch)

        requested.settle()

        assert self._refused(requested, upload_job_id) == (
            "material_mismatch_confirmation_required"
        )

    def test_shows_the_refusal_to_the_person_who_sent_it(
        self, requested, db_session
    ) -> None:
        requested.send()
        db_session.get_one(ApiKey, requested.key.id).revoked_at = utcnow()
        db_session.commit()

        requested.settle()

        job = requested.queue_job()
        status = jobs.get(job.id)
        assert status is not None
        assert (job.state, job.owner_user_id) == (JobState.FAILED, requested.user.id)
        assert (status.error, status.current_item) == (
            "slicer_key_not_allowed",
            "part.gcode",
        )

    def test_offers_no_retry_for_a_key_that_stays_refused(
        self, requested, db_session
    ) -> None:
        requested.send()
        db_session.get_one(ApiKey, requested.key.id).revoked_at = utcnow()
        db_session.commit()

        requested.settle()

        assert jobs.get(requested.queue_job().id).retryable is False

    def test_offers_a_retry_when_someone_can_fix_the_cause(
        self, requested, db_session
    ) -> None:
        requested.send()
        permission = db_session.get_one(PrinterPermission, requested.permission.id)
        permission.role = PrinterRole.VIEW
        db_session.commit()

        requested.settle()

        assert jobs.get(requested.queue_job().id).retryable is True

    def test_a_retry_asks_again(self, requested, db_session) -> None:
        requested.send()
        permission = db_session.get_one(PrinterPermission, requested.permission.id)
        permission.role = PrinterRole.VIEW
        db_session.commit()
        requested.settle()
        permission.role = PrinterRole.PRINT
        db_session.add(permission)
        db_session.commit()

        service.retry(requested.queue_job().id, actor=requested.user)
        requested.settle()

        assert len(requested.prints()) == 1

    def test_a_cancel_withdraws_the_print(self, requested, db_session) -> None:
        upload_job_id = requested.send()

        slicer_queue.definition().cancel(
            db_session, slicer_queue.subject_key(upload_job_id)
        )
        db_session.commit()
        requested.settle()

        assert self._refused(requested, upload_job_id) == "slicer_print_cancelled"

    def test_a_restore_refuses_every_waiting_print(self, requested, db_session) -> None:
        upload_job_id = requested.send()

        restored_jobs.hold_all(db_session)
        db_session.commit()
        requested.settle()

        assert self._refused(requested, upload_job_id) == "slicer_print_restored"
