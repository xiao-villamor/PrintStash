"""The JobEngine validates retained inputs and publishes only private previews.

Saving links exactly one new experimental Revision through the ingestion owner.
The runner is a protocol emulator. No printer connection is configured.
"""

import hashlib
import io
import json
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import timedelta
from pathlib import Path
from threading import Barrier

import pytest
from sqlalchemy import event, update
from sqlmodel import col, select

from app.core.config import _overlay, settings
from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.models import (
    File,
    FileRevisionStatus,
    FileType,
    Job,
    JobKind,
    JobState,
    Metadata,
    Model,
    PrintJob,
    SliceRequest,
    SliceStage,
    StagingLease,
    User,
)
from app.db.session import get_session_factory
from app.modules.ingestion import staging_cleanup
from app.modules.library.commands import update_file_revision
from app.modules.slicing import admission, jobs, provider, revisions, service, staging
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.work import service as work
from app.modules.work.jobs import jobs as job_store
from app.schemas.models import FileRevisionUpdate
from app.schemas.slicing import SliceInput, SubmitSlice
from tests.factories.library import build_design_version
from tests.factories.meshes import box_stl
from tests.factories.slice_requests import mixed_plate
from tests.factories.slicing import CONFIG, RUNNER, slice_plan
from tests.factories.storage import store_owned_bytes


@pytest.fixture
def operator(make_user):
    return make_user(superuser=True)


@pytest.fixture
def plate(db_session, make_file, make_model):
    _overlay.update(slicing_runner=str(RUNNER), slicing_config=str(CONFIG))
    backend = get_backend()
    model = make_model()
    data = box_stl(10, 12, 14)
    key = backend.blob_key(model.slug, 1, "cube.stl")
    store_owned_bytes(db_session, backend, key, data, object_kind="artifact")
    source = make_file(
        model,
        filename="cube.stl",
        path=key,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )
    build_design_version(db_session, model, activate=True)
    return slice_plan(model.id, source.design_version_id, source.id, source.sha256)


def _draft(db_session, operator, plate, engine, key="preview"):
    queued = service.create(db_session, operator, plate, key)
    engine.drain()
    return service.get(db_session, operator, queued.id)


def _revisions(session, model_id):
    return session.exec(
        select(File).where(File.model_id == model_id, File.file_type == FileType.GCODE)
    ).all()


def _preview(session, actor, status):
    chunks, _ = service.open_download(session, actor, status.id)
    return b"".join(chunks)


def _draft_path(session, status):
    lease = session.exec(
        select(StagingLease).where(StagingLease.job_id == status.job_id)
    ).one()
    return Path(lease.path)


def _project(plate, local=None):
    data = plate.model_dump(mode="json", include=set(SliceInput.model_fields))
    config = data["configuration"]
    config["plate_number"] = 4
    config["other_plates"] = [
        {
            "number": 2,
            "settings": {**config["settings"], "wall_loops": 6},
            "objects": [{**config["objects"][0], "x": 900}],
        }
    ]
    if local is not None:
        data["extras"] = [local.model_dump()]
        sibling = config["other_plates"][0]
        sibling["objects"].append({**sibling["objects"][0], "source": 1})
    return data


class TestSliceJob:
    @pytest.mark.parametrize("change", ["position", "settings", "number"])
    def test_rejects_changed_siblings_after_validation(
        self, db_session, operator, plate, change
    ):
        project = _project(plate)
        accepted = admission.validate(
            db_session, operator, SliceInput.model_validate(project)
        )
        sibling = project["configuration"]["other_plates"][0]
        sibling.update(
            {
                "position": {"objects": [{**sibling["objects"][0], "x": 0}]},
                "settings": {"settings": {**sibling["settings"], "wall_loops": 7}},
                "number": {"number": 3},
            }[change]
        )
        request = SubmitSlice(
            input=SliceInput.model_validate(project),
            validation_token=accepted.validation_token,
            idempotency_key="edited",
        )

        with pytest.raises(OperationError, match="slicing_stale"):
            admission.submit(db_session, operator, request)

        assert not db_session.exec(select(SliceRequest.id)).all()
        assert not db_session.exec(
            select(Job.id).where(Job.kind == JobKind.SLICING_SLICE)
        ).all()

    def test_keeps_passive_extras_private_without_running_their_plate(
        self, db_session, operator, plate, work_engine
    ):
        local = staging.stage(operator, "passive.stl", io.BytesIO(box_stl(6, 8, 10)))
        item = SliceInput.model_validate(_project(plate, local))
        accepted = admission.validate(db_session, operator, item)
        request = SubmitSlice(
            input=item,
            validation_token=accepted.validation_token,
            idempotency_key="mixed",
        )

        queued = admission.submit(db_session, operator, request)
        work_engine.drain()
        preview = service.get(db_session, operator, queued.id)

        assert preview.stage == SliceStage.COMPLETED
        assert preview.plan == accepted.plan
        assert preview.result is not None
        assert preview.result.seconds == 1200
        assert db_session.exec(select(SliceRequest.id)).all() == [queued.id]
        assert db_session.exec(
            select(Job.id).where(Job.kind == JobKind.SLICING_SLICE)
        ).all() == [queued.job_id]
        assert _preview(db_session, operator, preview)
        with pytest.raises(OperationError, match="slicing_mixed_sources"):
            revisions.save(db_session, operator, preview.id)
        assert not _revisions(db_session, preview.model_id)

    def test_rejects_another_operators_passive_mesh(
        self, db_session, operator, plate, make_user
    ):
        foreign = staging.stage(
            make_user(), "private.stl", io.BytesIO(box_stl(2, 4, 6))
        )
        item = SliceInput.model_validate(_project(plate, foreign))

        with pytest.raises(OperationError, match="slicing_invalid_source"):
            admission.validate(db_session, operator, item)

        assert not db_session.exec(select(SliceRequest.id)).all()

    def test_completes_into_a_private_preview_before_explicit_save(
        self, db_session, operator, plate, work_engine, monkeypatch
    ):
        queued = service.create(db_session, operator, plate, "plate")
        observed = []
        run = provider.slice_plate

        def watch(*args, progress, **kwargs):
            def observe(stage):
                progress(stage)
                observed.append(service.get(db_session, operator, queued.id).stage)

            observed.append(service.get(db_session, operator, queued.id).stage)
            return run(*args, progress=observe, **kwargs)

        monkeypatch.setattr(provider, "slice_plate", watch)

        work_engine.drain()

        status = service.get(db_session, operator, queued.id)
        assert status.stage == SliceStage.COMPLETED
        assert observed == [
            SliceStage.PREPARING,
            SliceStage.SLICING,
            SliceStage.CHECKING,
        ]
        assert status.plan == plate
        assert status.result is not None
        assert status.result.grams == 10
        assert status.result.seconds == 1200
        assert status.result.layers == 3
        assert status.revision_file_id is None
        data = _preview(db_session, operator, status)
        assert hashlib.sha256(data).hexdigest() == status.result.sha256
        row = db_session.get(SliceRequest, status.id)
        assert json.loads(row.effective_settings_json)["effective"]["wall_loops"] == 2
        assert "effective_settings_json" not in status.model_dump()
        assert db_session.get(Job, status.job_id).state == JobState.COMPLETED
        assert not _revisions(db_session, plate.model_id)
        assert db_session.exec(select(PrintJob)).all() == []

    def test_reopen_keeps_staged_models_until_preview_expiry(
        self, db_session, operator, plate, work_engine
    ):
        source = staging.stage(operator, "body.stl", io.BytesIO(box_stl(5, 6, 8)))
        mixed = mixed_plate(plate, source)

        preview = _draft(db_session, operator, mixed, work_engine)

        request = db_session.get(SliceRequest, preview.id)
        assert (
            db_session.get(StagingLease, source.token).expires_at == request.expires_at
        )

    def test_retains_a_claimed_source_through_late_execution(
        self, db_session, operator, plate, work_engine, monkeypatch
    ):
        source = staging.stage(operator, "body.stl", io.BytesIO(box_stl(5, 6, 8)))
        mixed = mixed_plate(plate, source)
        queued = service.create(db_session, operator, mixed, "delayed")
        db_session.get_one(StagingLease, source.token).expires_at = (
            utcnow() - timedelta(hours=1)
        )
        db_session.commit()
        run = provider.slice_plate

        def finish_late(*args, **kwargs):
            output = run(*args, **kwargs)
            db_session.get_one(StagingLease, source.token).expires_at = (
                utcnow() - timedelta(minutes=1)
            )
            db_session.commit()
            staging_cleanup.prune_expired(db_session)
            db_session.commit()
            return output

        monkeypatch.setattr(provider, "slice_plate", finish_late)

        work_engine.drain()

        result = service.get(db_session, operator, queued.id)
        assert result.stage == SliceStage.COMPLETED
        assert _preview(db_session, operator, result)
        assert staging.resolve(operator, source).read_bytes() == box_stl(5, 6, 8)

    def test_cancelled_queue_cannot_be_resurrected(
        self, db_session, operator, plate, work_engine
    ):
        queued = service.create(db_session, operator, plate, "plate")

        cancelled = service.cancel(db_session, operator, queued.id)
        work_engine.drain()

        assert service.cancel(db_session, operator, queued.id) == cancelled
        assert cancelled.stage == SliceStage.CANCELLED
        assert queued.job_id is not None
        assert db_session.get(Job, queued.job_id).state == JobState.CANCELLED
        with pytest.raises(OperationError, match="job_not_retryable|job_subject_gone"):
            work.retry(queued.job_id, actor=operator)
        assert db_session.exec(select(StagingLease)).all() == []

    def test_cancellation_during_execution_wins_over_late_result(
        self, db_session, operator, plate, work_engine, monkeypatch
    ):
        queued = service.create(db_session, operator, plate, "plate")
        run = provider.slice_plate

        def cancel_before_return(*args, **kwargs):
            result = run(*args, **kwargs)
            service.cancel(db_session, operator, queued.id)
            return result

        monkeypatch.setattr(provider, "slice_plate", cancel_before_return)

        work_engine.drain()

        assert (
            service.get(db_session, operator, queued.id).stage == SliceStage.CANCELLED
        )
        assert db_session.get(Job, queued.job_id).state == JobState.CANCELLED
        assert db_session.exec(select(StagingLease)).all() == []

    def test_expires_only_due_private_results(
        self, db_session, operator, plate, work_engine
    ):
        first = _draft(db_session, operator, plate, work_engine)
        second = _draft(db_session, operator, plate, work_engine, "second")
        old = _draft_path(db_session, first)
        recent = _draft_path(db_session, second)
        db_session.get(SliceRequest, first.id).expires_at = utcnow() - timedelta(
            minutes=1
        )
        db_session.commit()
        source = jobs.ExpirySource()
        (pending,) = source.pending(db_session, now=utcnow(), limit=1)
        cleanup = work.request(
            db_session,
            definition=JobKind.SLICING_CLEANUP,
            subject_key=pending.subject_key,
            owner_user_id=None,
        )
        db_session.commit()

        work.dispatch(cleanup, JobKind.SLICING_CLEANUP)
        work_engine.drain()

        assert db_session.get(Job, cleanup).state == JobState.COMPLETED
        assert not old.exists()
        assert recent.exists()
        assert source.pending(db_session, now=utcnow(), limit=1) == []
        assert service.get(db_session, operator, first.id).stage == SliceStage.EXPIRED
        with pytest.raises(OperationError, match="slicing_expired"):
            service.open_download(db_session, operator, first.id)
        with pytest.raises(OperationError, match="slicing_expired"):
            revisions.save(db_session, operator, first.id)

    def test_rechecks_actor_before_publishing(
        self, db_session, operator, plate, work_engine, monkeypatch
    ):
        run = provider.slice_plate

        def revoke_before_return(*args, **kwargs):
            result = run(*args, **kwargs)
            operator.auth_version += 1
            db_session.commit()
            return result

        monkeypatch.setattr(provider, "slice_plate", revoke_before_return)

        status = _draft(db_session, operator, plate, work_engine)

        assert status.stage == SliceStage.FAILED
        assert status.error == "slicing_stale"
        assert db_session.exec(select(StagingLease)).all() == []

    def test_reports_when_the_workspace_exceeds_storage_capacity(
        self, db_session, operator, plate, work_engine
    ):
        _overlay["storage_min_free_bytes"] = 2**62

        result = _draft(db_session, operator, plate, work_engine)

        assert result.stage == SliceStage.FAILED
        assert result.error == "storage_capacity_exceeded"
        assert not work_engine.step_retries
        assert db_session.exec(select(StagingLease)).all() == []

    def test_retries_startup_failure_only_once(
        self, db_session, operator, plate, work_engine
    ):
        _overlay.update(slicing_runner="", slicing_config="")

        status = _draft(db_session, operator, plate, work_engine)

        assert status.stage == SliceStage.FAILED
        assert status.error == "slicing_unavailable"
        assert [(step, retry) for step, retry, _ in work_engine.step_retries] == [
            ("slicing.slice.run", 1)
        ]
        assert db_session.get(Job, status.job_id).state == JobState.FAILED

    @pytest.mark.parametrize(
        "reason",
        [
            "slicing_timeout",
            "slicing_invalid_plate",
            "slicing_needs_support",
            "slicing_layer_mismatch",
            "slicing_unsupported_color",
            "slicing_spool_changed",
        ],
    )
    def test_stops_after_deterministic_failure(
        self, db_session, operator, plate, work_engine, monkeypatch, reason
    ):
        def refuse(*_args, **_kwargs):
            raise OperationError(reason)

        monkeypatch.setattr(provider, "slice_plate", refuse)

        status = _draft(db_session, operator, plate, work_engine)

        assert status.stage == SliceStage.FAILED
        assert status.error == reason
        assert not work_engine.step_retries
        assert db_session.exec(select(StagingLease)).all() == []

    def test_rejects_output_whose_digest_does_not_match(
        self, db_session, operator, plate, work_engine, monkeypatch
    ):
        run = provider.slice_plate

        def tamper(plan, source, extras, directory, **kwargs):
            result = run(plan, source, extras, directory, **kwargs)
            (directory / "plate.gcode").write_bytes(b"unexpected")
            return result

        monkeypatch.setattr(provider, "slice_plate", tamper)

        status = _draft(db_session, operator, plate, work_engine)

        assert status.stage == SliceStage.FAILED
        assert status.error == "slicing_stale"
        assert db_session.exec(select(StagingLease)).all() == []

    def test_preview_download_keeps_the_received_file_open(
        self, db_session, operator, plate, work_engine, tmp_path
    ):
        preview = _draft(db_session, operator, plate, work_engine)
        path = _draft_path(db_session, preview)
        expected = path.read_bytes()
        foreign = tmp_path / "secret"
        foreign.write_bytes(b"not owned")

        chunks, length = service.open_download(db_session, operator, preview.id)
        path.unlink()
        path.symlink_to(foreign)

        assert b"".join(chunks) == expected
        assert length == len(expected)
        with pytest.raises(OperationError, match="slicing_expired"):
            service.open_download(db_session, operator, preview.id)


@pytest.fixture(params=["project", "legacy"])
def saved_snapshot(db_session, operator, plate, work_engine, request):
    plan = plate
    if request.param == "project":
        project = SliceInput.model_validate(_project(plate))
        plan = admission.validate(db_session, operator, project).plan
    preview = _draft(db_session, operator, plan, work_engine)
    saved = revisions.save(db_session, operator, preview.id)
    if request.param == "legacy":
        row = db_session.get_one(SliceRequest, saved.id)
        raw = json.loads(row.plan_json)
        del raw["configuration"]["plate_number"], raw["configuration"]["other_plates"]
        row.plan_json = json.dumps(raw)
        db_session.commit()
    return plan, saved


class TestSave:
    def test_reopens_only_the_saved_plate_without_restarting_work(
        self, db_session, operator, saved_snapshot
    ):
        plan, saved = saved_snapshot
        _overlay.update(slicing_runner="", slicing_config="")

        current = service.get(db_session, operator, saved.id)

        assert current == saved
        assert current.plan == plan
        assert current.stage == SliceStage.SAVED
        (revision,) = _revisions(db_session, plan.model_id)
        assert current.revision_file_id == revision.id
        assert not revision.is_recommended
        assert db_session.exec(
            select(Job.id).where(Job.kind == JobKind.SLICING_SLICE)
        ).all() == [saved.job_id]

    def test_saves_the_first_revision_without_promoting_it(
        self, db_session, operator, plate, work_engine
    ):
        preview = _draft(db_session, operator, plate, work_engine)
        gcode = _preview(db_session, operator, preview)

        saved = revisions.save(db_session, operator, preview.id, "Try this")

        assert saved == revisions.save(db_session, operator, preview.id, "Again")
        assert saved.stage == SliceStage.SAVED
        assert saved.plan == plate
        assert saved.result is not None
        assert saved.result == preview.result
        (revision,) = _revisions(db_session, plate.model_id)
        assert revision.id == saved.revision_file_id
        assert revision.revision_label == "Try this"
        assert revision.revision_status == FileRevisionStatus.NEEDS_TEST
        assert revision.manual_promotion_only
        assert not revision.is_recommended
        assert revision.model_id == plate.model_id
        assert revision.design_version_id == plate.design_version_id
        assert revision.sha256 == saved.result.sha256
        assert (
            db_session.get(Model, revision.model_id).active_design_version_id
            != revision.design_version_id
        )
        assert Path(revision.path).read_bytes() == gcode
        meta = db_session.exec(
            select(Metadata).where(Metadata.file_id == revision.id)
        ).one()
        assert meta.layer_count == saved.result.layers
        assert meta.estimated_time_s == saved.result.seconds
        assert meta.filament_weight_g == saved.result.grams
        assert db_session.exec(select(PrintJob)).all() == []

    def test_operator_can_choose_the_generated_revision(
        self, db_session, operator, plate, work_engine
    ):
        preview = _draft(db_session, operator, plate, work_engine)
        saved = revisions.save(db_session, operator, preview.id)
        chosen = FileRevisionUpdate(
            is_recommended=True, revision_status=FileRevisionStatus.KNOWN_GOOD
        )

        assert saved.revision_file_id is not None
        update_file_revision(
            plate.model_id, saved.revision_file_id, chosen, operator, db_session
        )

        revision = db_session.get(File, saved.revision_file_id)
        assert revision.is_recommended
        assert revision.revision_status == FileRevisionStatus.KNOWN_GOOD

    def test_reslice_preserves_previous_configuration_for_comparison(
        self, db_session, operator, plate, work_engine
    ):
        first = _draft(db_session, operator, plate, work_engine)
        settings = first.plan.configuration.settings.model_copy(
            update={"wall_loops": 4}
        )
        config = first.plan.configuration.model_copy(update={"settings": settings})
        changed = first.plan.model_copy(update={"configuration": config})
        second = _draft(db_session, operator, changed, work_engine, "changed")

        compared = service.compare(db_session, operator, first.id, second.id)

        assert compared.left.plan == plate
        assert compared.right.plan == changed
        assert compared.changed_settings == ("wall_loops",)
        assert compared.grams_delta == 10
        assert compared.seconds_delta == 1200
        assert not compared.source_changed
        assert compared.left.result is not None
        assert compared.right.result is not None
        assert compared.left.result.sha256 != compared.right.result.sha256

    def test_save_rolls_back_after_source_revocation(
        self, db_session, operator, plate, work_engine
    ):
        preview = _draft(db_session, operator, plate, work_engine)
        owner_id = operator.id

        def revoke(session, _context):
            if any(isinstance(row, File) for row in session.new):
                session.execute(
                    update(User).where(col(User.id) == owner_id).values(is_active=False)
                )

        event.listen(db_session, "after_flush", revoke)

        with pytest.raises(OperationError, match="slicing_stale"):
            revisions.save(db_session, operator, preview.id)

        assert not _revisions(db_session, plate.model_id)
        assert _preview(db_session, operator, preview)

    @pytest.mark.parametrize(
        ("label", "stem"),
        [
            ("3DBenchy.stl", "3DBenchy"),
            ("..\\project\\My Box.STL", "My Box"),
            ("unsafe\nname.stl", "unsafe name"),
            ("x\u202eexe.stl", "x exe"),
            ("project\uff0fpart.stl", "part"),
            ("...stl", "slice"),
            ("支架.stl", "支架"),
            ("a" * 290 + ".stl", "a" * 56),
        ],
        ids=[
            "original",
            "windows",
            "separator",
            "bidi",
            "full-width",
            "empty",
            "unicode",
            "long",
        ],
    )
    def test_names_a_saved_revision_for_its_source(
        self, db_session, operator, plate, work_engine, label, stem
    ):
        source = db_session.get(File, plate.source_file_id)
        source.original_filename = label
        db_session.commit()
        preview = _draft(db_session, operator, plate, work_engine)

        saved = revisions.save(db_session, operator, preview.id)

        revision = db_session.get(File, saved.revision_file_id)
        assert revision.original_filename == f"{stem}-{saved.id[:10]}.gcode"
        assert len(revision.original_filename.encode()) <= 255

    @pytest.mark.usefixtures("threaded_hub_db")
    def test_concurrent_saves_create_one_experimental_revision(
        self, db_session, operator, plate, work_engine
    ):
        preview = _draft(db_session, operator, plate, work_engine)
        operator_id = operator.id
        start = Barrier(2)

        def save():
            with get_session_factory().scoped_session() as session:
                user = session.get_one(User, operator_id)
                start.wait(timeout=10)
                return revisions.save(session, user, preview.id)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(copy_context().run, save)
            second = pool.submit(copy_context().run, save)
            left, right = first.result(timeout=30), second.result(timeout=30)

        assert left == right
        assert left.stage == SliceStage.SAVED
        (revision,) = _revisions(db_session, plate.model_id)
        assert revision.id == left.revision_file_id
        assert revision.manual_promotion_only
        assert not revision.is_recommended
        assert db_session.exec(select(PrintJob)).all() == []

    def test_reopens_a_saved_plan_after_job_retention(
        self, db_session, operator, plate, work_engine
    ):
        preview = _draft(db_session, operator, plate, work_engine)
        saved = revisions.save(db_session, operator, preview.id)
        now = utcnow() + timedelta(days=settings.jobs_retention_days + 1)
        staging_cleanup.prune_expired(db_session, now=now)
        db_session.commit()

        job_store.prune(now=now)

        current = service.get(db_session, operator, saved.id)
        assert current.job_id is None
        assert current.stage == SliceStage.SAVED
        assert current.plan == saved.plan
        assert current.result == saved.result
        assert current.revision_file_id == saved.revision_file_id
        assert db_session.get_one(SliceRequest, saved.id).effective_settings_json
        assert revisions.save(db_session, operator, saved.id) == current

    def test_mixed_plate_allows_export_only(
        self, db_session, operator, plate, work_engine
    ):
        extra = staging.stage(operator, "local.stl", io.BytesIO(box_stl(3, 5, 6)))
        mixed = mixed_plate(plate, extra)

        preview = _draft(db_session, operator, mixed, work_engine)

        assert _preview(db_session, operator, preview)
        with pytest.raises(OperationError, match="slicing_mixed_sources"):
            revisions.save(db_session, operator, preview.id)
        assert not _revisions(db_session, plate.model_id)

    def test_cannot_save_a_replaced_draft(
        self, db_session, operator, plate, work_engine
    ):
        preview = _draft(db_session, operator, plate, work_engine)
        draft = _draft_path(db_session, preview)
        draft.unlink()
        draft.write_bytes(b"replacement")

        with pytest.raises(OperationError, match="slicing_expired"):
            revisions.save(db_session, operator, preview.id)

        assert not _revisions(db_session, plate.model_id)
        assert draft.read_bytes() == b"replacement"

    def test_save_rejects_a_link_swapped_after_lease_acquisition(
        self, db_session, operator, plate, work_engine, monkeypatch, tmp_path
    ):
        preview = _draft(db_session, operator, plate, work_engine)
        copy = staging.gcode
        outside = tmp_path / "other.gcode"
        outside.write_bytes(b"not owned")

        def substitute(path, digest):
            path.unlink()
            path.symlink_to(outside)
            return copy(path, digest)

        monkeypatch.setattr(staging, "gcode", substitute)

        with pytest.raises(OperationError, match="slicing_stale"):
            revisions.save(db_session, operator, preview.id)

        assert not _revisions(db_session, plate.model_id)
        assert outside.read_bytes() == b"not owned"

    def test_stops_advertising_a_changed_revision(
        self, db_session, operator, plate, work_engine
    ):
        preview = _draft(db_session, operator, plate, work_engine)
        saved = revisions.save(db_session, operator, preview.id)
        revision = db_session.get_one(File, saved.revision_file_id)
        revision.sha256 = "f" * 64
        db_session.commit()

        with pytest.raises(OperationError, match="slicing_stale"):
            service.get(db_session, operator, saved.id)

        assert service.list_for_model(db_session, operator, plate.model_id).items == ()
