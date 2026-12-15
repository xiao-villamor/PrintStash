"""Trashing a G-code Revision fences out a capture that would pin it.

Capture reads the File with KEY SHARE, which a soft delete's non-key UPDATE does
not block. On PostgreSQL a read that then queues behind the trash's later File
lock still returns the row as it was before the update. Every soft-delete entry
point must take the exclusive File lock before its write, so the queued capture
rereads the trashed File and marks its attempt for review instead of pending.
"""

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic

import pytest
from sqlalchemy import Engine, text
from sqlmodel import Session, SQLModel, select

from app.api.v1.admin import admin_delete_resource
from app.db.models import PrintJob, PrintJobState, User
from app.db.models.production_attempts import (
    MaterialExtractionState,
    ProductionAttempt,
)
from app.db.session import create_engine
from app.db.url import normalize_database_url
from app.modules.library.revisions import remove_revision
from app.modules.printing import production_attempts
from app.modules.printing.expenses import late_material
from tests.containers import fresh_postgres_database
from tests.factories.identity import build_user
from tests.factories.library import build_file, build_model
from tests.factories.printers import build_print_job

Trash = Callable[[Session, User, int, int], object]


def _trash_revision(session: Session, actor: User, model_id: int, file_id: int):
    return remove_revision(session, actor, model_id, file_id)


def _trash_from_admin(session: Session, _actor: User, _model_id: int, file_id: int):
    return admin_delete_resource(
        "files", file_id, hard=False, confirm_storage_risk=False, session=session
    )


@pytest.fixture
def fence_engine() -> Iterator[Engine]:
    engine = create_engine(normalize_database_url(fresh_postgres_database("fence")))
    try:
        SQLModel.metadata.create_all(engine)
        yield engine
    finally:
        engine.dispose()


def _wait_for_lock_waiter(engine: Engine) -> None:
    deadline = monotonic() + 15
    with engine.connect() as probe:
        while not probe.execute(
            text(
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE wait_event_type = 'Lock' AND datname = current_database()"
            )
        ).scalar_one():
            assert monotonic() < deadline, "capture never queued on the File"


@pytest.mark.postgres
class TestCaptureQueuedBehindTrash:
    @pytest.mark.parametrize(
        "trash",
        [
            pytest.param(_trash_revision, id="revision"),
            pytest.param(_trash_from_admin, id="admin"),
        ],
    )
    def test_queued_capture_is_reviewed(
        self,
        fence_engine: Engine,
        monkeypatch: pytest.MonkeyPatch,
        trash: Trash,
    ) -> None:
        with Session(fence_engine) as session:
            actor_id = build_user(session, superuser=True).id
            artifact = build_file(session, build_model(session), filename="part.gcode")
            job = build_print_job(
                session, artifact, state=PrintJobState.COMPLETED, source="manual"
            )
            model_id, file_id, job_id = artifact.model_id, artifact.id, job.id
            session.commit()
        assert file_id is not None and job_id is not None

        locked = Event()
        review = late_material.revision_unavailable

        def review_after_capture_queues(session: Session, *args, **kwargs) -> None:
            # The trash holds its File lock here. Release the capture, then
            # review only once its File read is queued behind that lock.
            locked.set()
            _wait_for_lock_waiter(fence_engine)
            review(session, *args, **kwargs)

        monkeypatch.setattr(
            late_material, "revision_unavailable", review_after_capture_queues
        )

        def remove() -> None:
            with Session(fence_engine) as session:
                actor = session.get(User, actor_id)
                assert actor is not None
                trash(session, actor, model_id, file_id)

        def observe() -> None:
            assert locked.wait(timeout=15)
            with Session(fence_engine) as session:
                run = session.get(PrintJob, job_id)
                assert run is not None
                production_attempts.record(session, run)
                session.commit()

        with ThreadPoolExecutor(max_workers=2) as pool:
            for operation in [pool.submit(remove), pool.submit(observe)]:
                operation.result(timeout=30)

        with Session(fence_engine) as session:
            attempt = session.exec(select(ProductionAttempt)).one()
            assert attempt.material_extraction_state is MaterialExtractionState.REVIEW
            assert attempt.gcode_material_evidence == {
                "review_reason": "revision_unavailable"
            }
