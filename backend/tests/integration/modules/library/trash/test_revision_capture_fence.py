"""Trashing a G-code Revision fences out a capture that would pin it.

Capture reads the File with KEY SHARE, which a soft delete's non-key UPDATE does
not block. On PostgreSQL a read that then queues behind the trash's later File
lock still returns the row as it was before the update. Every soft-delete entry
point must take the exclusive File lock before its write, so the queued capture
rereads the trashed File and marks its attempt for review instead of pending.
"""

import json
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic

import pytest
from sqlalchemy import Engine, text
from sqlmodel import Session, SQLModel, select

from app.api.v1.admin import admin_delete_resource
from app.core.errors import OperationError
from app.db.models import (
    AuditLog,
    File,
    Model,
    PrintJob,
    PrintJobState,
    User,
    VaultAuditFinding,
    VaultAuditFindingState,
)
from app.db.models.production_attempts import (
    MaterialExtractionState,
    ProductionAttempt,
)
from app.db.session import create_engine
from app.db.url import normalize_database_url
from app.modules.administration.vault_audit import repair_finding
from app.modules.library.commands import update_file_revision
from app.modules.library.revisions import SQLRevisionUnitOfWork, remove_revision
from app.modules.library.trash import (
    PurgeConflictError,
    hard_delete_file,
    restore_resource,
)
from app.modules.printing import production_attempts
from app.modules.printing.expenses import late_material
from app.schemas.models import FileRevisionUpdate
from tests.containers import fresh_postgres_database
from tests.factories.identity import build_user
from tests.factories.library import build_file, build_model
from tests.factories.ops import build_audit_finding, build_audit_run
from tests.factories.printers import build_print_job

Trash = Callable[[Session, User, int, int], object]


def _trash_revision(session: Session, actor: User, model_id: int, file_id: int):
    return remove_revision(session, actor, model_id, file_id)


def _trash_from_admin(session: Session, actor: User, _model_id: int, file_id: int):
    return admin_delete_resource(
        "files",
        file_id,
        hard=False,
        confirm_storage_risk=False,
        current_user=actor,
        session=session,
    )


@pytest.fixture
def fence_engine() -> Iterator[Engine]:
    engine = create_engine(normalize_database_url(fresh_postgres_database("fence")))
    try:
        SQLModel.metadata.create_all(engine)
        yield engine
    finally:
        engine.dispose()


def _wait_for_lock_waiter(engine: Engine, owner: Session) -> None:
    blocker = owner.connection().exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
    deadline = monotonic() + 15
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as probe:
        while not probe.execute(
            text(
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE wait_event_type = 'Lock' AND datname = current_database()"
                " AND :blocker = ANY(pg_blocking_pids(pid))"
            ),
            {"blocker": blocker},
        ).scalar_one():
            assert monotonic() < deadline, "no waiter blocked by the Revision writer"


@pytest.mark.postgres
class TestRevisionEdit:
    @pytest.mark.parametrize("revoke", [False, True])
    def test_repair_rechecks_after_waiting_for_the_editor(self, fence_engine, revoke):
        with Session(fence_engine) as seed:
            actor = build_user(seed, superuser=True)
            model = build_model(seed)
            choice = build_file(seed, model)
            other = build_file(seed, model)
            finding = build_audit_finding(
                seed,
                build_audit_run(seed, actor),
                code="recommended_revision_missing",
                resource_type="model",
                repair_action="restore_recommended_revision",
                details_json=json.dumps({"model_id": model.id}),
            )
            actor_id, model_id, finding_id = actor.id, model.id, finding.id
            choice_id, other_id = choice.id, other.id

        def repair():
            with Session(fence_engine) as session:
                repair_finding(session, finding_id, actor_id)

        with ThreadPoolExecutor(max_workers=1) as pool, Session(fence_engine) as owner:
            assert owner.get(Model, model_id, with_for_update=True) is not None
            operation = pool.submit(repair)
            _wait_for_lock_waiter(fence_engine, owner)
            actor = owner.get(User, actor_id)
            if revoke:
                actor.is_superuser = False
                owner.commit()
                with pytest.raises(OperationError, match="admin_required"):
                    operation.result(timeout=30)
            else:
                update_file_revision(
                    model_id,
                    choice_id,
                    FileRevisionUpdate(is_recommended=True),
                    actor,
                    owner,
                )
                operation.result(timeout=30)

        with Session(fence_engine) as check:
            assert check.get(File, choice_id).is_recommended is (not revoke)
            assert not check.get(File, other_id).is_recommended
            expected = (
                VaultAuditFindingState.OPEN
                if revoke
                else VaultAuditFindingState.RESOLVED
            )
            assert check.get(VaultAuditFinding, finding_id).state == expected
            assert check.exec(
                select(AuditLog.actor_id).where(AuditLog.action == "audit.repair")
            ).all() == ([] if revoke else [actor_id])

    @pytest.fixture
    def pending_promotion(self, fence_engine: Engine):
        with Session(fence_engine) as session:
            actor_id = build_user(session, superuser=True).id
            model = build_model(session)
            first_id = build_file(session, model, recommended=True).id
            target_id = build_file(session, model).id
            model_id = model.id
            session.commit()

        def promote():
            with Session(fence_engine) as editor:
                editor.connection().exec_driver_sql("SET LOCAL lock_timeout = '20s'")
                actor = editor.get(User, actor_id)
                assert actor is not None
                update_file_revision(
                    model_id,
                    target_id,
                    FileRevisionUpdate(is_recommended=True, revision_notes="pending"),
                    actor,
                    editor,
                )

        return actor_id, model_id, first_id, target_id, promote

    @pytest.mark.parametrize(
        ("field", "reason"),
        [
            ("is_active", "collection_permission_denied"),
            ("is_superuser", "root_collection_admin_required"),
        ],
    )
    def test_promotion_rechecks_authority_after_waiting(
        self, fence_engine: Engine, pending_promotion, field: str, reason: str
    ):
        actor_id, model_id, first_id, target_id, promote = pending_promotion
        with ThreadPoolExecutor(max_workers=1) as pool, Session(fence_engine) as owner:
            assert owner.get(Model, model_id, with_for_update=True) is not None
            edit = pool.submit(promote)
            _wait_for_lock_waiter(fence_engine, owner)
            account = owner.get(User, actor_id)
            assert account is not None
            setattr(account, field, False)
            owner.commit()
            with pytest.raises(OperationError, match=reason):
                edit.result(timeout=30)

        with Session(fence_engine) as check:
            assert {
                row.id: (row.is_recommended, row.revision_notes)
                for row in check.exec(select(File))
            } == {first_id: (True, None), target_id: (False, None)}

    def test_promotion_waiting_for_delete_rechecks_the_target(
        self, fence_engine: Engine, pending_promotion
    ):
        actor_id, model_id, first_id, target_id, promote = pending_promotion
        with ThreadPoolExecutor(max_workers=1) as pool, Session(fence_engine) as writer:
            actor = writer.get(User, actor_id)
            assert actor is not None
            with SQLRevisionUnitOfWork(writer, actor) as unit:
                unit.apply(unit.load(model_id).deletion(target_id))
                edit = pool.submit(promote)
                _wait_for_lock_waiter(fence_engine, writer)
                unit.commit()
            with pytest.raises(OperationError, match="file_not_found"):
                edit.result(timeout=30)

        with Session(fence_engine) as check:
            assert {
                row.id: (row.deleted_at is None, row.is_recommended)
                for row in check.exec(select(File))
            } == {first_id: (True, True), target_id: (False, False)}


@pytest.mark.postgres
class TestConcurrentAdminDelete:
    def test_purge_yields_to_the_recommendation_writer(self, fence_engine: Engine):
        with Session(fence_engine) as session:
            model = build_model(session)
            build_file(session, model, recommended=True)
            newest_id = build_file(session, model).id
            model_id = model.id
            session.commit()

        with Session(fence_engine) as writer, Session(fence_engine) as purge:
            writer.exec(
                select(Model).where(Model.id == model_id).with_for_update()
            ).one()
            candidate = purge.get(File, newest_id)
            assert candidate is not None
            purge.connection().exec_driver_sql("SET LOCAL lock_timeout = '2s'")
            with pytest.raises(PurgeConflictError, match="storage_cleanup_blocked"):
                hard_delete_file(purge, candidate, prepared_deletions=[])
            purge.rollback()

        with Session(fence_engine) as session:
            assert session.get(File, newest_id) is not None

    def test_reviews_the_revision_once(self, fence_engine: Engine, monkeypatch):
        with Session(fence_engine) as session:
            actor_id = build_user(session, superuser=True).id
            model = build_model(session)
            first = build_file(session, model, recommended=True)
            second = build_file(session, model)
            first_id, second_id, model_id = first.id, second.id, first.model_id
            session.commit()

        started = Event()
        reviewed = []
        review = late_material.revision_unavailable

        def wait_for_second_delete(session, *args, **kwargs):
            reviewed.append(session)
            if not started.is_set():
                started.set()
                _wait_for_lock_waiter(fence_engine, session)
            review(session, *args, **kwargs)

        monkeypatch.setattr(
            late_material, "revision_unavailable", wait_for_second_delete
        )

        def remove():
            with Session(fence_engine) as session:
                actor = session.get(User, actor_id)
                assert actor is not None
                return _trash_from_admin(session, actor, model_id, first_id).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            first_request = pool.submit(remove)
            assert started.wait(timeout=15)
            second_request = pool.submit(remove)
            assert first_request.result(timeout=30) == 204
            assert second_request.result(timeout=30) == 204

        assert len(reviewed) == 1
        with Session(fence_engine) as session:
            rows = session.exec(select(File)).all()
            assert {
                row.id: (row.deleted_at is None, row.is_recommended) for row in rows
            } == {first_id: (False, False), second_id: (True, True)}


@pytest.mark.postgres
class TestRevisionRestore:
    def test_serializes_restoration_for_one_model(self, fence_engine: Engine):
        with Session(fence_engine) as session:
            model = build_model(session)
            first = build_file(session, model, trashed=True)
            second = build_file(session, model, trashed=True)
            first_id, second_id = first.id, second.id
            session.commit()

        def restore_second():
            with Session(fence_engine) as other:
                row = other.get(File, second_id)
                assert row is not None
                restore_resource(other, row)

        with ThreadPoolExecutor(max_workers=1) as pool:
            with Session(fence_engine) as session:
                row = session.get(File, first_id)
                assert row is not None
                restore_resource(session, row, commit=False)
                pending = pool.submit(restore_second)
                _wait_for_lock_waiter(fence_engine, session)
                session.commit()
            pending.result(timeout=30)

        with Session(fence_engine) as session:
            rows = session.exec(select(File)).all()
            assert {
                row.id: row.is_recommended for row in rows if row.deleted_at is None
            } == {
                first_id: True,
                second_id: False,
            }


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
            _wait_for_lock_waiter(fence_engine, session)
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
