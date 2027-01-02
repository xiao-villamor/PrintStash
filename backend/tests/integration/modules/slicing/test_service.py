"""Private slicing intent survives transport retries, bounded by live access."""

import io
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import timedelta
from threading import Barrier

import pytest
from sqlalchemy import event
from sqlmodel import select

from app.core.config import _overlay, settings
from app.core.errors import OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    ACTIVE_JOB_STATES,
    CollectionRole,
    Job,
    JobKind,
    JobState,
    PrinterRole,
    SliceRequest,
    SliceStage,
    StagingLease,
    User,
)
from app.db.session import get_session_factory
from app.modules.ingestion import staging_cleanup
from app.modules.slicing import revisions, service, staging
from app.schemas.slicing import SliceInput, SubmitSlice
from tests.factories.meshes import box_stl
from tests.factories.slice_requests import mixed_plate
from tests.factories.slicing import slice_plan


@pytest.fixture
def operator(make_user):
    return make_user(superuser=True)


@pytest.fixture
def source(make_model, make_file):
    return make_file(make_model(), filename="cube.stl", size_bytes=684)


@pytest.fixture
def plan(source):
    return slice_plan(
        source.model_id, source.design_version_id, source.id, source.sha256
    )


def _receipt(plan, key="key"):
    return SubmitSlice(
        input=SliceInput(**plan.model_dump(include=set(SliceInput.model_fields))),
        validation_token="expired",
        idempotency_key=key,
    )


class TestCreate:
    def test_dispatches_only_one_durable_request_per_key(
        self, db_session, operator, plan
    ):
        queued = service.create(db_session, operator, plan, "key")

        repeated = service.create(db_session, operator, plan, "key")

        assert queued == repeated
        assert queued.stage == SliceStage.QUEUED
        assert db_session.exec(select(SliceRequest.id)).all() == [queued.id]
        job = db_session.exec(
            select(Job).where(Job.kind == JobKind.SLICING_SLICE)
        ).one()
        assert job.id == queued.job_id
        assert job.subject_key == queued.id
        assert job.owner_user_id == operator.id
        assert job.state == JobState.QUEUED

    def test_extends_staged_sources_upon_admission(self, db_session, operator, plan):
        source = staging.stage(operator, "extra.stl", io.BytesIO(box_stl(3, 5, 6)))
        lease = db_session.get_one(StagingLease, source.token)
        lease.expires_at = utcnow() + timedelta(seconds=30)
        db_session.commit()
        deadline = utcnow() + timedelta(hours=settings.staging_import_lease_hours)

        service.create(db_session, operator, mixed_plate(plan, source), "accepted")

        db_session.refresh(lease)
        assert ensure_utc(lease.expires_at) >= deadline

    @pytest.mark.parametrize("state", ACTIVE_JOB_STATES, ids=lambda state: state.value)
    def test_reopens_an_expired_source_while_its_job_holds_it(
        self, db_session, operator, plan, state
    ):
        mesh = box_stl(3, 5, 6)
        source = staging.stage(operator, "extra.stl", io.BytesIO(mesh))
        request = service.create(
            db_session, operator, mixed_plate(plan, source), "mixed"
        )
        other = service.create(db_session, operator, plan, "other")
        lease = db_session.get_one(StagingLease, source.token)
        lease.expires_at = utcnow() - timedelta(hours=1)
        db_session.get_one(Job, request.job_id).state = state
        db_session.commit()

        chunks, size = staging.open_source(
            operator, source, active_job_id=request.job_id
        )

        assert b"".join(chunks) == mesh
        assert size == len(mesh)
        with pytest.raises(OperationError, match="slicing_expired"):
            staging.open_source(operator, source, active_job_id=other.job_id)
        with pytest.raises(OperationError, match="slicing_expired"):
            staging.resolve(operator, source)

    def test_expired_claim_is_unavailable_after_cancellation(
        self, db_session, operator, plan
    ):
        source = staging.stage(operator, "extra.stl", io.BytesIO(box_stl(3, 5, 6)))
        request = service.create(
            db_session, operator, mixed_plate(plan, source), "mixed"
        )
        db_session.get_one(StagingLease, source.token).expires_at = (
            utcnow() - timedelta(hours=1)
        )
        db_session.commit()
        service.cancel(db_session, operator, request.id)

        with pytest.raises(OperationError, match="slicing_expired"):
            staging.open_source(operator, source, active_job_id=request.job_id)

        assert (
            service.get(db_session, operator, request.id).stage == SliceStage.CANCELLED
        )

    def test_cleanup_protects_only_the_queued_receipt(self, db_session, operator, plan):
        source = staging.stage(operator, "extra.stl", io.BytesIO(box_stl(3, 5, 6)))
        idle = staging.stage(operator, "other.stl", io.BytesIO(box_stl(2, 4, 6)))
        accepted = staging.resolve(operator, source)
        unused = staging.resolve(operator, idle)
        request = service.create(
            db_session, operator, mixed_plate(plan, source), "queued"
        )
        future = utcnow() + timedelta(hours=settings.staging_import_lease_hours + 2)

        staging_cleanup.prune_expired(db_session, now=future)
        db_session.commit()

        assert accepted.exists()
        assert not unused.exists()
        service.cancel(db_session, operator, request.id)
        staging_cleanup.prune_expired(db_session, now=future)
        db_session.commit()
        assert not accepted.exists()

    def test_refuses_a_changed_plan_under_a_reused_key(
        self, db_session, operator, plan
    ):
        queued = service.create(db_session, operator, plan, "key")
        changed = plan.model_copy(update={"warnings": ("changed",)})

        with pytest.raises(OperationError, match="slicing_stale"):
            service.create(db_session, operator, changed, "key")

        assert service.get(db_session, operator, queued.id).plan == plan

    def test_replays_input_even_after_the_validation_receipt_expires(
        self, db_session, operator, plan
    ):
        queued = service.create(db_session, operator, plan, "key")

        repeated = service.replay(db_session, operator, _receipt(plan))

        assert repeated == queued
        assert service.replay(db_session, operator, _receipt(plan, "new")) is None

    def test_rejects_reuse_of_key_for_different_input(self, db_session, operator, plan):
        service.create(db_session, operator, plan, "key")
        changed = plan.model_copy(update={"source_sha256": "e" * 64})

        with pytest.raises(OperationError, match="slicing_stale"):
            service.replay(db_session, operator, _receipt(changed))

    @pytest.mark.usefixtures("threaded_hub_db")
    @pytest.mark.parametrize(
        ("keys", "busy"),
        [(("same", "same"), 0), (("first", "second"), 1)],
        ids=["retry", "competing"],
    )
    def test_serializes_parallel_requests(self, db_session, operator, plan, keys, busy):
        _overlay["staging_max_active_per_user"] = 1
        operator_id = operator.id
        start = Barrier(2)

        def submit(key):
            with get_session_factory().scoped_session() as session:
                actor = session.get_one(User, operator_id)
                start.wait(timeout=10)
                try:
                    return service.create(session, actor, plan, key).job_id
                except OperationError as exc:
                    return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(copy_context().run, submit, keys[0])
            second = pool.submit(copy_context().run, submit, keys[1])
            accepted = (first.result(timeout=30), second.result(timeout=30))

        row = db_session.exec(select(SliceRequest)).one()
        assert accepted.count("slicing_busy") == busy
        assert accepted.count(row.job_id) == 2 - busy
        assert (
            db_session.exec(
                select(Job.id).where(Job.kind == JobKind.SLICING_SLICE)
            ).one()
            == row.job_id
        )

    def test_bounds_work_in_flight_per_operator(self, db_session, operator, plan):
        _overlay["staging_max_active_per_user"] = 1
        queued = service.create(db_session, operator, plan, "key")

        with pytest.raises(OperationError, match="slicing_busy"):
            service.create(db_session, operator, plan, "new")

        assert db_session.exec(select(SliceRequest.id)).all() == [queued.id]

    def test_rolls_back_the_job_when_intent_fails(self, db_session, operator, plan):
        def fail(_session):
            raise RuntimeError("interrupted")

        event.listen(db_session, "before_commit", fail, once=True)

        with pytest.raises(RuntimeError, match="interrupted"):
            service.create(db_session, operator, plan, "key")

        assert db_session.exec(select(SliceRequest)).all() == []
        assert (
            db_session.exec(select(Job).where(Job.kind == JobKind.SLICING_SLICE)).all()
            == []
        )

    @pytest.mark.parametrize("key", ["", "a" * 37], ids=["empty", "over-limit"])
    def test_validates_idempotency_key_length(self, db_session, operator, plan, key):
        with pytest.raises(OperationError, match="slicing_stale"):
            service.create(db_session, operator, plan, key)

        assert db_session.exec(select(SliceRequest)).all() == []

    def test_bounds_shared_backlog_across_users(
        self, db_session, operator, make_user, plan
    ):
        _overlay["staging_max_pending"] = 1
        other = make_user(superuser=True)
        first = service.create(db_session, operator, plan, "key")

        with pytest.raises(OperationError, match="slicing_busy"):
            service.create(db_session, other, plan, "other")

        assert db_session.exec(select(SliceRequest.id)).all() == [first.id]


class TestHistory:
    def test_limits_model_history_to_current_visible_inputs(
        self,
        db_session,
        operator,
        source,
        make_model,
        make_file,
        make_user,
        make_slice_request,
    ):
        from app.db.models import Model

        model = db_session.get(Model, source.model_id)
        first = make_slice_request(operator, source)
        last = make_slice_request(operator, source, created_at=first.created_at)
        make_slice_request(make_user(superuser=True), source)
        make_slice_request(
            operator, make_file(make_model(), filename="other.stl", size_bytes=134)
        )
        make_slice_request(
            operator, make_file(model, filename="old.stl", size_bytes=134, trashed=True)
        )

        history = service.list_for_model(db_session, operator, source.model_id).items

        assert [row.id for row in history] == [last.id, first.id]
        assert (
            service.list_for_model(db_session, operator, source.model_id, limit=1).items
            == history[:1]
        )

    def test_refuses_changed_sources_after_submission(
        self, db_session, operator, source, make_slice_request
    ):
        row = make_slice_request(operator, source)
        source.sha256 = "f" * 64
        db_session.commit()

        with pytest.raises(OperationError, match="slicing_stale"):
            service.compare(db_session, operator, row.id, row.id)

        assert service.list_for_model(db_session, operator, row.model_id).items == ()

    @pytest.mark.parametrize(
        ("operation", "arity"),
        [
            (service.get, 1),
            (revisions.save, 1),
            (service.cancel, 1),
            (service.open_download, 1),
            (service.compare, 2),
        ],
        ids=["get", "save", "cancel", "download", "compare"],
    )
    def test_refuses_another_users_private_slice(
        self,
        db_session,
        operator,
        source,
        make_user,
        make_slice_request,
        operation,
        arity,
    ):
        row = make_slice_request(operator, source)
        outsider = make_user(superuser=True)
        ids = (row.id,) * arity

        with pytest.raises(OperationError, match="slicing_not_found"):
            operation(db_session, outsider, *ids)

    def test_hides_a_private_printer_snapshot_after_access_is_lost(
        self,
        db_session,
        make_user,
        make_printer,
        make_collection,
        make_model,
        make_file,
        grant_role,
        grant_printer_role,
    ):
        editor = make_user()
        printer = make_printer()
        permission = grant_printer_role(editor, printer, PrinterRole.VIEW)
        collection = make_collection()
        grant_role(editor, collection, CollectionRole.EDIT)
        model = make_model(collection=collection)
        source = make_file(model, filename="cube.stl", size_bytes=134)
        plan = slice_plan(model.id, source.design_version_id, source.id, source.sha256)
        config = plan.configuration.model_copy(update={"printer_id": printer.id})
        selected = plan.model_copy(update={"configuration": config})
        queued = service.create(db_session, editor, selected, "private")
        db_session.delete(permission)
        db_session.commit()

        with pytest.raises(OperationError, match="printer_permission_denied"):
            service.get(db_session, editor, queued.id)

        assert service.list_for_model(db_session, editor, model.id).items == ()
