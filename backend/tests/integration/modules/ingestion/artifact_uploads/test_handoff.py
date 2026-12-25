"""A verified resumable upload becomes an Artifact exactly through its Job.

Finalizing an upload records a queued ``ingestion.artifact_upload`` Job that owns the
verified staged bytes; the Job commits them (a new Model's Artifact, or a revision
of an existing Model) and mirrors its outcome onto the upload session. If this goes
red, a verified upload can be left ``ingesting`` forever, a failed commit can report
success to the client, or the staged bytes can outlive the upload they belonged to.

Cancelling or losing the Job fails an upload that is still ingesting (a lost Job
retryably, since the client can upload again) and never touches a settled one. An
hourly occurrence expires abandoned uploads.
"""

from __future__ import annotations

import errno
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlmodel import Session, select

from app.core.config import settings
from app.db.models import (
    ArtifactUploadSession,
    ArtifactUploadState,
    File,
    FileType,
    Job,
    JobKind,
    JobState,
    Model,
    StagingLease,
    User,
)
from app.db.session import get_session_factory
from app.modules.ingestion import staging_leases
from app.modules.ingestion.artifact_uploads import handoff
from app.modules.ingestion.ingestion import resolve_or_create_model
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_ownership import prepare_file
from app.modules.work import service as work_service
from app.modules.work.contracts import JobOutcome
from app.modules.work.jobs import jobs
from app.modules.work.submission import nudge, submit
from app.runtime.engine.inline import InlineJobEngine
from tests._env import use_local_storage
from tests.factories import build_artifact_upload
from tests.factories.ops import build_job_context
from tests.factories.protocols import MakeJob, MakeModel, MakeUser

RECOVERY, UPLOAD = handoff.definitions()
STL = b"solid handoff\nendsolid handoff\n"
GCODE = b"; handoff revision\nG28\n"


@pytest.fixture
def owner(make_user: MakeUser, tmp_path: Path) -> User:
    use_local_storage(tmp_path)
    return make_user("handoff-owner", superuser=True)


class _Killed(BaseException):
    """The process ends here: no handler of the attempt may run."""


def _verified(
    session: Session,
    make_job: MakeJob,
    owner: User,
    *,
    content: bytes = STL,
    stage: bool = True,
    **upload: object,
) -> tuple[ArtifactUploadSession, str]:
    """An upload whose bytes verified and whose finalize queued the Job."""
    row = build_artifact_upload(
        session, owner, state=ArtifactUploadState.INGESTING, **upload
    )
    job = make_job(
        kind=JobKind.INGESTION_ARTIFACT_UPLOAD,
        owner=owner,
        subject=handoff.subject_key(row.id),
    )
    row.job_id = job.id
    session.add(row)
    session.commit()
    if stage:
        staged = (
            settings.incoming_dir / "artifact-uploads" / row.id / "assembled.upload"
        )
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_bytes(content)
        staging_leases.create_job_lease(
            session,
            job_id=job.id,
            owner_user_id=owner.id,
            path=staged,
            size_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            check_capacity=False,
        )
        session.commit()
    return row, job.id


def _stored(session: Session) -> list[File]:
    digest = hashlib.sha256(STL).hexdigest()
    return list(session.exec(select(File).where(File.sha256 == digest)))


def _killed_before_its_row(session: Session, job_id: str) -> Path:
    """Leave what a process killed between moving the bytes and the File row leaves."""
    lease = staging_leases.job_leases(session, job_id)[0]
    staged, digest = Path(lease.path), lease.sha256
    model, _created = resolve_or_create_model(
        session, dedup_hash=digest, model_name="Interrupted"
    )
    backend = get_backend()
    key = backend.blob_key(model.slug, 1, "interrupted.stl")
    session.commit()
    prepare_file(
        session,
        backend,
        key,
        staged,
        object_kind="artifact",
        sha256=digest,
        move=True,
    )
    session.commit()
    assert not staged.exists()
    return Path(key)


def _settled(session: Session, make_job: MakeJob, owner: User) -> ArtifactUploadSession:
    """An upload whose ingestion already finished."""
    upload, _job_id = _verified(session, make_job, owner)
    upload.state = ArtifactUploadState.COMPLETED
    session.add(upload)
    session.commit()
    return upload


def _run(engine: InlineJobEngine, session: Session) -> None:
    nudge(JobKind.INGESTION_ARTIFACT_UPLOAD)
    engine.drain()
    session.expire_all()


class TestRunVerifiedUploadIngestion:
    def test_commits_a_verified_model_upload_as_an_artifact(
        self,
        db_session: Session,
        make_job: MakeJob,
        owner: User,
        work_engine: InlineJobEngine,
    ) -> None:
        _verified(db_session, make_job, owner, filename="bracket.stl")

        _run(work_engine, db_session)

        artifact = db_session.exec(
            select(File).where(File.original_filename == "bracket.stl")
        ).one()
        assert artifact.sha256 == hashlib.sha256(STL).hexdigest()

    @pytest.mark.parametrize("purpose", ["gcode", "slicer"])
    def test_commits_a_slicer_upload_as_gcode_whatever_its_suffix(
        self,
        db_session: Session,
        make_job: MakeJob,
        owner: User,
        work_engine: InlineJobEngine,
        purpose: str,
    ) -> None:
        _verified(
            db_session,
            make_job,
            owner,
            content=GCODE,
            purpose=purpose,
            filename="plate.upload",
        )

        _run(work_engine, db_session)

        artifact = db_session.exec(
            select(File).where(File.original_filename == "plate.upload")
        ).one()
        assert artifact.file_type == FileType.GCODE

    @pytest.mark.parametrize("empty_quarantine", [False, True])
    def test_completes_the_upload_session(
        self,
        db_session: Session,
        make_job: MakeJob,
        owner: User,
        work_engine: InlineJobEngine,
        empty_quarantine: bool,
    ) -> None:
        upload, job_id = _verified(db_session, make_job, owner)
        directory = settings.incoming_dir / "artifact-uploads" / upload.id
        if empty_quarantine:
            (directory / ".printstash-staging-quarantine").mkdir(mode=0o700)

        _run(work_engine, db_session)

        assert db_session.get(ArtifactUploadSession, upload.id).state == (
            ArtifactUploadState.COMPLETED
        )
        assert db_session.get(Job, job_id).state == JobState.COMPLETED
        assert not directory.exists()

    def test_releases_the_staged_bytes_of_a_completed_upload(
        self,
        db_session: Session,
        make_job: MakeJob,
        owner: User,
        work_engine: InlineJobEngine,
    ) -> None:
        _upload, job_id = _verified(db_session, make_job, owner)

        _run(work_engine, db_session)

        assert (
            db_session.exec(
                select(StagingLease).where(StagingLease.job_id == job_id)
            ).all()
            == []
        )

    def test_attaches_a_revision_upload_to_its_model(
        self,
        db_session: Session,
        make_job: MakeJob,
        make_model: MakeModel,
        owner: User,
        work_engine: InlineJobEngine,
    ) -> None:
        model = make_model("Revised")
        _verified(
            db_session,
            make_job,
            owner,
            content=GCODE,
            purpose="revision",
            target_role="revision",
            target_id=str(model.id),
            filename="revised.gcode",
            request_json='{"revision_label":"faster"}',
        )

        _run(work_engine, db_session)

        revision = db_session.exec(
            select(File).where(
                File.model_id == model.id, File.file_type == FileType.GCODE
            )
        ).one()
        assert revision.revision_label == "faster"

    def test_fails_a_revision_for_a_trashed_model(
        self,
        db_session: Session,
        make_job: MakeJob,
        make_model: MakeModel,
        owner: User,
        work_engine: InlineJobEngine,
    ) -> None:
        model = make_model("Gone", trashed=True)
        _upload, job_id = _verified(
            db_session,
            make_job,
            owner,
            content=GCODE,
            purpose="revision",
            target_role="revision",
            target_id=str(model.id),
            filename="revised.gcode",
        )

        _run(work_engine, db_session)

        status = jobs.get(job_id)
        assert status is not None
        # The Model is gone for good: the precise reason, and no retry.
        assert (status.state, status.error) == ("failed", "model_not_found")

    def test_fails_an_unsupported_purpose_without_a_retry(
        self,
        db_session: Session,
        make_job: MakeJob,
        owner: User,
        work_engine: InlineJobEngine,
    ) -> None:
        upload, _job_id = _verified(
            db_session,
            make_job,
            owner,
            purpose="external_writeback",
            filename="notes.txt",
        )

        _run(work_engine, db_session)

        row = db_session.get(ArtifactUploadSession, upload.id)
        assert (row.state, row.retryable) == (ArtifactUploadState.FAILED, False)

    def test_fails_the_job_when_the_staged_bytes_expired(
        self,
        db_session: Session,
        make_job: MakeJob,
        owner: User,
        work_engine: InlineJobEngine,
    ) -> None:
        _upload, job_id = _verified(db_session, make_job, owner, stage=False)

        _run(work_engine, db_session)

        status = jobs.get(job_id)
        assert status is not None
        assert (status.state, status.error) == ("failed", "staging_expired")

    def test_finishes_an_upload_killed_after_its_bytes_moved(
        self,
        db_session: Session,
        make_job: MakeJob,
        owner: User,
        work_engine: InlineJobEngine,
    ) -> None:
        _upload, job_id = _verified(db_session, make_job, owner)
        _killed_before_its_row(db_session, job_id)

        _run(work_engine, db_session)

        models = db_session.exec(select(Model).where(Model.name == "Interrupted")).all()
        artifact = _stored(db_session)[0]
        assert [model.id for model in models] == [artifact.model_id]
        assert Path(artifact.path).read_bytes() == STL

    @pytest.mark.parametrize("purpose", ["model", "revision"])
    def test_finishes_an_upload_killed_after_its_artifact_committed(
        self,
        db_session: Session,
        make_job: MakeJob,
        make_model: MakeModel,
        owner: User,
        monkeypatch: pytest.MonkeyPatch,
        purpose: str,
    ) -> None:
        revised = make_model("Revised")
        upload, job_id = _verified(
            db_session,
            make_job,
            owner,
            content=GCODE if purpose == "revision" else STL,
            filename="part.gcode" if purpose == "revision" else "part.stl",
            purpose=purpose,
            target_id=str(revised.id) if purpose == "revision" else None,
        )
        upload_id = upload.id
        killed, recovered = build_job_context(job_id), build_job_context(job_id)

        def die(*_args: object, **_kw: object) -> None:
            raise _Killed

        with monkeypatch.context() as ending:
            ending.setattr(type(killed), "settle", die)
            ending.setattr(type(killed), "finish", die)
            with pytest.raises(_Killed):
                handoff.run_verified_upload_ingestion(
                    upload_id=upload_id,
                    job_context=killed,
                    session_factory=get_session_factory(),
                )
        db_session.rollback()
        committed = db_session.exec(
            select(File.id).where(File.original_filename == upload.filename)
        ).all()

        handoff.run_verified_upload_ingestion(
            upload_id=upload_id,
            job_context=recovered,
            session_factory=get_session_factory(),
        )

        db_session.expire_all()
        status = jobs.get(job_id)
        assert status is not None
        assert (status.state, [status.file_id]) == (JobState.COMPLETED, committed)
        assert (
            db_session.exec(
                select(File.id).where(File.original_filename == upload.filename)
            ).all()
            == committed
        )
        row = db_session.get(ArtifactUploadSession, upload_id)
        assert row is not None and row.state == ArtifactUploadState.COMPLETED
        assert staging_leases.job_leases(db_session, job_id) == []

    def test_an_unreadable_store_fails_the_upload_retryably(
        self,
        db_session: Session,
        make_job: MakeJob,
        owner: User,
        work_engine: InlineJobEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        upload, job_id = _verified(db_session, make_job, owner)
        moved = _killed_before_its_row(db_session, job_id)

        def unreadable(*_args: object, **_kw: object) -> None:
            raise OSError(errno.EIO, "Input/output error")

        monkeypatch.setattr(type(get_backend()), "download_to_path", unreadable)

        _run(work_engine, db_session)

        row = db_session.get(ArtifactUploadSession, upload.id)
        assert row is not None
        assert (row.state, row.retryable) == (ArtifactUploadState.FAILED, True)
        assert moved.read_bytes() == STL

    def test_releases_the_staged_bytes_it_brought_back(
        self,
        db_session: Session,
        make_job: MakeJob,
        owner: User,
        work_engine: InlineJobEngine,
    ) -> None:
        _upload, job_id = _verified(db_session, make_job, owner)
        staged = Path(staging_leases.job_leases(db_session, job_id)[0].path)
        _killed_before_its_row(db_session, job_id)

        _run(work_engine, db_session)

        assert staging_leases.job_leases(db_session, job_id) == []
        assert not staged.exists()

    def test_refuses_moved_bytes_that_are_not_the_uploaded_ones(
        self,
        db_session: Session,
        make_job: MakeJob,
        owner: User,
        work_engine: InlineJobEngine,
    ) -> None:
        _upload, job_id = _verified(db_session, make_job, owner)
        moved = _killed_before_its_row(db_session, job_id)
        moved.write_bytes(b"x" * len(STL))

        _run(work_engine, db_session)

        status = jobs.get(job_id)
        assert status is not None
        assert (status.state, status.error) == ("failed", "staging_expired")
        assert _stored(db_session) == []

    def test_ignores_a_session_that_no_longer_owns_ingestion(
        self, db_session: Session, make_job: MakeJob, owner: User
    ) -> None:
        upload, job_id = _verified(db_session, make_job, owner)
        upload.state = ArtifactUploadState.FAILED
        db_session.add(upload)
        db_session.commit()

        handoff.run_verified_upload_ingestion(
            upload_id=upload.id,
            job_context=build_job_context(job_id),
            session_factory=get_session_factory(),
        )

        assert (
            db_session.exec(
                select(File).where(File.original_filename == upload.filename)
            ).all()
            == []
        )


class TestTerminalWrite:
    @pytest.mark.parametrize("event", ["cancel", "failure", "completed"])
    def test_records_the_terminal_instant_once(
        self, db_session: Session, make_job: MakeJob, owner: User, monkeypatch, event
    ) -> None:
        upload, job_id = _verified(
            db_session, make_job, owner, updated_at=datetime(2025, 1, 1), version=4
        )
        subject = handoff.subject_key(upload.id)
        instant = datetime(2026, 3, 5, 6, 7, 8, 999999, tzinfo=UTC)
        monkeypatch.setattr(handoff, "utcnow", lambda: instant)

        if event == "cancel":
            work_service.cancel(job_id, actor=owner)
        elif event == "failure":
            build_job_context(job_id).finish(
                JobOutcome.FAILED, error="boom", retryable=True
            )
        else:
            build_job_context(job_id).settle(JobOutcome.COMPLETED)
        db_session.expire_all()
        row = db_session.get_one(ArtifactUploadSession, upload.id)
        expected = (5, instant.replace(tzinfo=None))
        assert (row.version, row.updated_at) == expected
        saved = (row.state, row.error_code, row.retryable)

        monkeypatch.setattr(handoff, "utcnow", lambda: instant.replace(year=2027))
        UPLOAD.cancel(db_session, subject)
        UPLOAD.on_failure(db_session, subject, "late failure")
        UPLOAD.on_settled(db_session, subject)
        db_session.commit()
        db_session.expire_all()
        row = db_session.get_one(ArtifactUploadSession, upload.id)
        assert (row.version, row.updated_at) == expected
        assert (row.state, row.error_code, row.retryable) == saved


class TestCancel:
    def test_cancelling_the_job_fails_the_upload(
        self, db_session: Session, make_job: MakeJob, owner: User
    ) -> None:
        upload, job_id = _verified(db_session, make_job, owner)

        work_service.cancel(job_id, actor=owner)

        db_session.expire_all()
        row = db_session.get(ArtifactUploadSession, upload.id)
        assert (row.state, row.error_code) == (
            ArtifactUploadState.FAILED,
            "artifact_upload_cancelled",
        )

    def test_cancelling_the_job_marks_it_cancelled(
        self, db_session: Session, make_job: MakeJob, owner: User
    ) -> None:
        _upload, job_id = _verified(db_session, make_job, owner)

        work_service.cancel(job_id, actor=owner)

        status = jobs.get(job_id)
        assert status is not None and status.state == JobState.CANCELLED.value

    def test_a_settled_upload_is_not_touched(
        self, db_session: Session, make_job: MakeJob, owner: User
    ) -> None:
        upload = _settled(db_session, make_job, owner)

        UPLOAD.cancel(db_session, handoff.subject_key(upload.id))
        db_session.commit()

        db_session.expire_all()
        row = db_session.get(ArtifactUploadSession, upload.id)
        assert (row.state, row.error_code) == (ArtifactUploadState.COMPLETED, None)


class TestFailure:
    def test_a_failed_job_fails_the_upload_retryably(
        self, db_session: Session, make_job: MakeJob, owner: User
    ) -> None:
        upload, _job_id = _verified(db_session, make_job, owner)

        build_job_context(_job_id).finish(
            JobOutcome.FAILED, error="boom", retryable=True
        )
        db_session.commit()

        db_session.expire_all()
        row = db_session.get(ArtifactUploadSession, upload.id)
        assert (row.state, row.error_code, row.retryable) == (
            ArtifactUploadState.FAILED,
            "artifact_ingestion_failed",
            True,
        )

    def test_a_lost_job_leaves_a_settled_upload_alone(
        self, db_session: Session, make_job: MakeJob, owner: User
    ) -> None:
        upload = _settled(db_session, make_job, owner)

        UPLOAD.on_failure(db_session, handoff.subject_key(upload.id), "boom")
        db_session.commit()

        db_session.expire_all()
        assert db_session.get(ArtifactUploadSession, upload.id).state == (
            ArtifactUploadState.COMPLETED
        )

    def test_the_job_retry_defers_to_the_client(self, db_session: Session) -> None:
        # The client re-uploads; the Job cannot rebuild bytes it no longer has.
        assert UPLOAD.retry(db_session, handoff.subject_key("gone")) is False


class TestSettled:
    def test_a_committed_upload_is_completed_by_the_jobs_terminal_write(
        self, db_session: Session, make_job: MakeJob, owner: User
    ) -> None:
        upload, job_id = _verified(db_session, make_job, owner)
        version = upload.version

        build_job_context(job_id).settle(JobOutcome.COMPLETED)

        db_session.expire_all()
        row = db_session.get(ArtifactUploadSession, upload.id)
        assert (row.state, row.error_code, row.version) == (
            ArtifactUploadState.COMPLETED,
            None,
            version + 1,
        )

    def test_the_staged_receipt_is_released_by_the_same_write(
        self, db_session: Session, make_job: MakeJob, owner: User
    ) -> None:
        _upload, job_id = _verified(db_session, make_job, owner)

        build_job_context(job_id).settle(JobOutcome.COMPLETED)

        assert (
            db_session.exec(
                select(StagingLease).where(StagingLease.job_id == job_id)
            ).all()
            == []
        )

    def test_a_job_still_running_leaves_the_upload_ingesting(
        self, db_session: Session, make_job: MakeJob, owner: User
    ) -> None:
        upload, job_id = _verified(db_session, make_job, owner)
        build_job_context(job_id)

        UPLOAD.on_settled(db_session, handoff.subject_key(upload.id))
        db_session.commit()

        db_session.expire_all()
        assert db_session.get(ArtifactUploadSession, upload.id).state == (
            ArtifactUploadState.INGESTING
        )

    def test_a_replay_leaves_a_completed_upload_as_it_is(
        self, db_session: Session, make_job: MakeJob, owner: User
    ) -> None:
        upload, job_id = _verified(db_session, make_job, owner)
        build_job_context(job_id).settle(JobOutcome.COMPLETED)
        db_session.expire_all()
        version = db_session.get(ArtifactUploadSession, upload.id).version

        UPLOAD.on_settled(db_session, handoff.subject_key(upload.id))
        db_session.commit()

        db_session.expire_all()
        assert db_session.get(ArtifactUploadSession, upload.id).version == version

    def test_an_upload_that_is_gone_changes_nothing(self, db_session: Session) -> None:
        UPLOAD.on_settled(db_session, handoff.subject_key("gone"))

        assert db_session.exec(select(ArtifactUploadSession)).all() == []


class TestRecovery:
    def test_runs_every_hour(self, db_session: Session) -> None:
        assert RECOVERY.source is not None

        assert RECOVERY.source.cron(db_session) == "55 * * * *"  # type: ignore[attr-defined]

    def test_an_occurrence_records_what_it_reconciled(
        self, db_session: Session, make_job: MakeJob, work_engine: InlineJobEngine
    ) -> None:
        job = make_job(kind=RECOVERY.name, subject=f"{RECOVERY.name}@now")

        submit(job.id)
        work_engine.run_one()

        db_session.expire_all()
        row = db_session.get(Job, job.id)
        assert row is not None and row.state == JobState.COMPLETED
        assert json.loads(row.status_json)["result"]["outcome"] == {
            "reconciled": 0,
            "expired": 0,
            "retained": 0,
        }
