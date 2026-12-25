"""Defend durable upload-manager compare-and-set transitions.

A failure here means concurrent workers could overwrite newer upload state.
"""

import json
from dataclasses import replace
from datetime import timedelta

import pytest
from printstash_core.files import PublicationStrategy
from sqlalchemy import update
from sqlmodel import Session

from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import ArtifactUploadSession, ArtifactUploadState, JobKind, JobState
from app.modules.ingestion.artifact_uploads import (
    ArtifactUploadError,
    NativeMultipartError,
    SqlArtifactUploadManager,
    UploadRequest,
)
from app.modules.ingestion.artifact_uploads import manager as manager_module
from app.modules.ingestion.artifact_uploads.api_chunks import CHUNK_SIZE
from app.modules.ingestion.artifact_uploads.contracts import ChunkReceipt
from app.modules.ingestion.staging_leases import create_job_lease
from app.modules.storage.storage_backend.contracts import (
    NativeMultipartCapability,
    NativeMultipartHandle,
    NativeMultipartPart,
)
from app.modules.storage.storage_backend.runtime import StorageBackendNotBound
from tests.factories import build_job


class _NativeBackend:
    staging_publication_strategy = PublicationStrategy.AUTO
    storage_target = None

    def __init__(self, *, fail_begin: bool = False) -> None:
        self.fail_begin = fail_begin
        self.native_multipart_capability = NativeMultipartCapability(
            part_size=4, max_parts=10
        )
        self.handles: list[NativeMultipartHandle] = []
        self.remote_parts: list[NativeMultipartPart] = []
        self.completed = False

    def begin_native_multipart(self, *, session_id: str, **_kwargs):
        if self.fail_begin:
            raise RuntimeError("checksum unsupported")
        handle = NativeMultipartHandle(
            key=f"private/{session_id}",
            upload_id="provider-secret-id",
            ownership_token="owned-token",
        )
        self.handles.append(handle)
        return handle

    def list_native_multipart_parts(self, _handle):
        return self.remote_parts

    def complete_native_multipart(self, _handle, _parts):
        self.completed = True
        raise AssertionError("mismatched receipts must not be completed")


def _upload_request() -> UploadRequest:
    return UploadRequest(
        purpose="model",
        target_role="new_model",
        target_id=None,
        filename="part.stl",
        media_type="model/stl",
        size_bytes=8,
        client_sha256=None,
        options={},
    )


class TestSqlArtifactUploadManager:
    def test_resumes_the_highest_id_among_tied_matching_sessions(
        self, db_session: Session, make_user, make_artifact_upload, tmp_path
    ) -> None:
        owner = make_user("tied-resume-owner")
        request = replace(_upload_request(), options={"_idempotency_key": "resume"})
        tied = utcnow()
        for upload_id in ("upload-tie-f", "upload-tie-0"):
            make_artifact_upload(
                owner,
                id=upload_id,
                declared_size=request.size_bytes,
                request_json=json.dumps(
                    request.options, sort_keys=True, separators=(",", ":")
                ),
                created_at=tied,
            )
        manager = SqlArtifactUploadManager(db_session, staging_root=tmp_path)

        resumed = manager.create(request, owner)

        assert resumed.id == "upload-tie-f"

    def test_starts_a_new_session_once_the_matching_one_expired(
        self, db_session: Session, make_user, make_artifact_upload, tmp_path
    ) -> None:
        owner = make_user("expired-resume-owner")
        request = replace(_upload_request(), options={"_idempotency_key": "resume"})
        expired = make_artifact_upload(
            owner,
            declared_size=request.size_bytes,
            request_json=json.dumps(
                request.options, sort_keys=True, separators=(",", ":")
            ),
            expires_at=utcnow() - timedelta(seconds=1),
        )
        manager = SqlArtifactUploadManager(db_session, staging_root=tmp_path)

        started = manager.create(request, owner)

        assert started.id != expired.id
        assert manager.plan(started.id, owner).mode == "simple"

    def test_offers_only_api_uploads_before_storage_is_bound(
        self, db_session: Session, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def unbound():
            raise StorageBackendNotBound("storage_backend_not_bound")

        monkeypatch.setattr(manager_module, "get_backend", unbound)

        manager = SqlArtifactUploadManager(db_session, staging_root=tmp_path)

        assert manager.native_adapter is None
        assert manager.api_adapter.root == tmp_path

    def test_propagates_a_storage_failure_other_than_an_unbound_backend(
        self, db_session: Session, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken():
            raise RuntimeError("storage adapter failed to open")

        monkeypatch.setattr(manager_module, "get_backend", broken)

        with pytest.raises(RuntimeError, match="storage adapter failed to open"):
            SqlArtifactUploadManager(db_session, staging_root=tmp_path)

    def test_rejects_inactive_sessions_at_every_transfer_boundary(
        self, db_session: Session, make_user, make_artifact_upload, tmp_path
    ) -> None:
        owner = make_user("inactive-upload-owner")
        manager = SqlArtifactUploadManager(db_session, staging_root=tmp_path)
        expired = make_artifact_upload(
            owner,
            expires_at=utcnow() - timedelta(seconds=1),
        )
        with pytest.raises(ArtifactUploadError, match="artifact_upload_expired"):
            manager.plan(expired.id, owner)

        completed = make_artifact_upload(
            owner,
            state=ArtifactUploadState.COMPLETED,
        )
        with pytest.raises(ArtifactUploadError, match="state_conflict"):
            manager.plan(completed.id, owner)
        with pytest.raises(ArtifactUploadError, match="state_conflict"):
            manager.abort(completed.id, owner)

    @pytest.mark.parametrize("stale", [False, True])
    def test_abort_preserves_staging_during_ingestion(
        self,
        db_session: Session,
        make_user,
        make_artifact_upload,
        make_artifact_upload_part,
        tmp_path,
        stale: bool,
    ) -> None:
        owner = make_user("ingesting-owner")
        initial = (
            ArtifactUploadState.VERIFYING if stale else ArtifactUploadState.INGESTING
        )
        upload = make_artifact_upload(owner, state=initial)
        receipt = make_artifact_upload_part(upload)
        manager = SqlArtifactUploadManager(db_session, staging_root=tmp_path)
        directory = manager.api_adapter.session_directory(upload.id)
        directory.mkdir(parents=True)
        assembled = directory / "assembled.upload"
        assembled.write_bytes(b"part")
        version = upload.version
        if stale:
            version += 1
            db_session.execute(
                update(ArtifactUploadSession)
                .where(ArtifactUploadSession.id == upload.id)
                .values(state=ArtifactUploadState.INGESTING.value, version=version)
                .execution_options(synchronize_session=False)
            )
            assert upload.state == ArtifactUploadState.VERIFYING

        with pytest.raises(ArtifactUploadError) as refusal:
            manager.abort(upload.id, owner)

        assert assembled.read_bytes() == b"part"
        assert str(refusal.value) == "artifact_upload_state_conflict"
        db_session.refresh(upload)
        assert (upload.state, upload.version) == (
            ArtifactUploadState.INGESTING,
            version,
        )
        assert manager.parts(upload) == [receipt]

    def test_abort_respects_an_active_operation(
        self,
        db_session: Session,
        make_user,
        make_artifact_upload,
        make_artifact_upload_part,
        tmp_path,
    ) -> None:
        owner = make_user("uploading-owner")
        upload = make_artifact_upload(owner, state=ArtifactUploadState.UPLOADING)
        receipt = make_artifact_upload_part(upload)
        manager = SqlArtifactUploadManager(db_session, staging_root=tmp_path)
        with manager.operation(upload.id) as acquired:
            assert acquired
            chunk = manager.api_adapter.session_directory(upload.id) / "00000000.chunk"
            chunk.write_bytes(b"part")
            with pytest.raises(
                ArtifactUploadError, match="artifact_upload_state_conflict"
            ):
                manager.abort(upload.id, owner)
            assert chunk.read_bytes() == b"part"
            assert manager.parts(upload) == [receipt]

        assert manager.abort(upload.id, owner).state == ArtifactUploadState.ABORTED
        assert not chunk.exists()
        assert not manager.parts(upload)

    def test_failed_abort_claim_preserves_bytes(
        self,
        db_session: Session,
        make_user,
        make_artifact_upload,
        make_artifact_upload_part,
        tmp_path,
        monkeypatch,
    ) -> None:
        owner = make_user("failed-claim")
        upload = make_artifact_upload(owner, state=ArtifactUploadState.UPLOADING)
        part = make_artifact_upload_part(upload)
        manager = SqlArtifactUploadManager(db_session, staging_root=tmp_path)
        chunk = (
            manager.api_adapter.session_directory(upload.id, create=True)
            / "00000000.chunk"
        )
        chunk.write_bytes(b"part")

        def unavailable():
            raise RuntimeError("interrupted commit")

        with monkeypatch.context() as patch:
            patch.setattr(db_session, "commit", unavailable)
            with pytest.raises(RuntimeError, match="interrupted commit"):
                manager.abort(upload.id, owner)
        db_session.rollback()

        assert upload.state == ArtifactUploadState.UPLOADING
        assert manager.parts(upload) == [part]
        assert chunk.read_bytes() == b"part"

    def test_can_finish_an_interrupted_abort(
        self,
        db_session: Session,
        make_user,
        make_artifact_upload,
        make_artifact_upload_part,
        tmp_path,
    ) -> None:
        owner = make_user("interrupted-abort")
        upload = make_artifact_upload(owner, state=ArtifactUploadState.UPLOADING)
        make_artifact_upload_part(upload)
        manager = SqlArtifactUploadManager(db_session, staging_root=tmp_path)
        directory = manager.api_adapter.session_directory(upload.id, create=True)
        (directory / "00000000.chunk").write_bytes(b"part")
        unknown = directory / "foreign"
        unknown.write_bytes(b"keep")

        with pytest.raises(OSError):
            manager.abort(upload.id, owner)

        db_session.rollback()
        with pytest.raises(ArtifactUploadError, match="state_conflict"):
            manager.plan(upload.id, owner)
        assert unknown.read_bytes() == b"keep"
        unknown.unlink()
        assert manager.abort(upload.id, owner).state == ArtifactUploadState.ABORTED
        assert not manager.parts(upload)
        assert not directory.exists()

    def test_rejects_transfer_mode_plus_state_conflicts(
        self, db_session: Session, make_user, make_artifact_upload, tmp_path
    ) -> None:
        owner = make_user("transfer-guard-owner")
        manager = SqlArtifactUploadManager(
            db_session,
            staging_root=tmp_path,
            backend=_NativeBackend(),  # type: ignore[arg-type]
        )
        receipt = ChunkReceipt(index=0, offset=0, size_bytes=4, sha256="a" * 64)
        native = make_artifact_upload(owner, adapter_id="native_parts")
        with pytest.raises(ArtifactUploadError, match="mode_conflict"):
            manager.record_chunk(native.id, receipt, b"data", owner)

        verifying = make_artifact_upload(
            owner,
            state=ArtifactUploadState.VERIFYING,
            adapter_id="api_chunks",
        )
        with pytest.raises(ArtifactUploadError, match="state_conflict"):
            manager.record_chunk(verifying.id, receipt, b"data", owner)

        native_verifying = make_artifact_upload(
            owner,
            state=ArtifactUploadState.VERIFYING,
            adapter_id="native_parts",
        )
        with pytest.raises(ArtifactUploadError, match="state_conflict"):
            manager.sign_native_part(
                native_verifying.id,
                part_number=1,
                checksum_sha256="a" * 64,
                actor=owner,
            )
        with pytest.raises(ArtifactUploadError, match="state_conflict"):
            manager.record_native_part(
                native_verifying.id,
                part_number=1,
                size_bytes=4,
                checksum_sha256="a" * 64,
                etag='"part-1"',
                actor=owner,
            )

    def test_rejects_a_conflicting_native_receipt_retry(
        self, db_session: Session, make_user, tmp_path
    ) -> None:
        backend = _NativeBackend()
        manager = SqlArtifactUploadManager(
            db_session,
            staging_root=tmp_path,
            backend=backend,  # type: ignore[arg-type]
        )
        owner = make_user("native-retry-owner")
        upload = manager.create(_upload_request(), owner)
        manager.record_native_part(
            upload.id,
            part_number=1,
            size_bytes=4,
            checksum_sha256="a" * 64,
            etag='"first"',
            actor=owner,
        )

        with pytest.raises(ArtifactUploadError, match="chunk_conflict"):
            manager.record_native_part(
                upload.id,
                part_number=1,
                size_bytes=4,
                checksum_sha256="a" * 64,
                etag='"second"',
                actor=owner,
            )

    def test_refuses_a_native_plan_after_capability_disappears(
        self, db_session: Session, make_user, tmp_path
    ) -> None:
        backend = _NativeBackend()
        manager = SqlArtifactUploadManager(
            db_session,
            staging_root=tmp_path,
            backend=backend,  # type: ignore[arg-type]
        )
        owner = make_user("native-capability-owner")
        upload = manager.create(_upload_request(), owner)
        backend.native_multipart_capability = None

        with pytest.raises(ArtifactUploadError, match="capability_unavailable"):
            manager.plan(upload.id, owner)

    def test_a_retryable_failure_can_request_a_fresh_plan(
        self, db_session: Session, make_user, make_artifact_upload, tmp_path
    ) -> None:
        owner = make_user("retry-owner")
        upload = make_artifact_upload(
            owner,
            state=ArtifactUploadState.FAILED,
            retryable=True,
            adapter_id="api_chunks",
        )

        plan = SqlArtifactUploadManager(db_session, staging_root=tmp_path).plan(
            upload.id, owner
        )

        db_session.refresh(upload)
        assert plan.mode == "api_chunks"
        assert upload.state == ArtifactUploadState.UPLOADING

    def test_reserves_worst_case_api_staging_before_accepting_bytes(
        self, db_session: Session, make_user, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setitem(_overlay, "staging_max_gb", 1)
        monkeypatch.setitem(_overlay, "max_upload_mb", 700)
        request = UploadRequest(
            purpose="model",
            target_role="new_model",
            target_id=None,
            filename="large.stl",
            media_type="model/stl",
            size_bytes=600 * 1024 * 1024,
            client_sha256=None,
            options={},
        )

        with pytest.raises(ArtifactUploadError, match="staging_capacity_exceeded"):
            SqlArtifactUploadManager(db_session, staging_root=tmp_path).create(
                request, make_user("capacity-owner")
            )

    @pytest.mark.parametrize(
        ("state", "admitted"), [(JobState.FAILED, True), (JobState.QUEUED, False)]
    )
    def test_only_an_import_in_flight_holds_an_upload_slot(
        self,
        db_session: Session,
        make_user,
        tmp_path,
        monkeypatch,
        state: JobState,
        admitted: bool,
    ) -> None:
        monkeypatch.setitem(_overlay, "staging_max_active_per_user", 1)
        monkeypatch.setitem(_overlay, "staging_max_pending", 1)
        monkeypatch.setitem(_overlay, "staging_min_free_gb", 0)
        owner = make_user("slot-owner")
        staged = tmp_path / "earlier.stl"
        staged.write_bytes(b"staged")
        job = build_job(
            db_session, kind=JobKind.INGESTION_UPLOAD, owner=owner, state=state
        )
        create_job_lease(
            db_session,
            job_id=job.id,
            owner_user_id=owner.id,
            path=staged,
            size_bytes=6,
            sha256="a" * 64,
        )
        db_session.commit()
        manager = SqlArtifactUploadManager(db_session, staging_root=tmp_path)

        if admitted:
            assert manager.create(_upload_request(), owner).id
        else:
            with pytest.raises(ArtifactUploadError, match="staging_capacity_exceeded"):
                manager.create(_upload_request(), owner)

    def test_rejects_concurrent_finalize_claim(
        self, db_session: Session, make_user, make_artifact_upload, tmp_path
    ) -> None:
        owner = make_user("finalize-owner")
        upload = make_artifact_upload(
            owner,
            state=ArtifactUploadState.VERIFYING,
            error_code="artifact_upload_verification_active",
        )

        with pytest.raises(ArtifactUploadError, match="state_conflict"):
            SqlArtifactUploadManager(db_session, staging_root=tmp_path).finalize(
                upload.id, owner
            )

    def test_selects_native_mode_by_capability(
        self, db_session: Session, make_user, tmp_path
    ) -> None:
        backend = _NativeBackend()
        manager = SqlArtifactUploadManager(
            db_session,
            staging_root=tmp_path,
            backend=backend,  # type: ignore[arg-type]
        )
        owner = make_user("native-owner")

        upload = manager.create(_upload_request(), owner)

        assert upload.adapter_id == "native_parts"
        assert upload.protected_native_id is not None
        assert "provider-secret-id" not in upload.protected_native_id
        assert manager.plan(upload.id, owner).mode == "native_parts"

    def test_external_writeback_uses_the_resumable_api_family(
        self, db_session: Session, make_user, tmp_path
    ) -> None:
        manager = SqlArtifactUploadManager(
            db_session,
            staging_root=tmp_path,
            backend=_NativeBackend(),  # type: ignore[arg-type]
        )
        owner = make_user("writeback-owner")
        request = UploadRequest(
            purpose="external_writeback",
            target_role="external_library",
            target_id="7",
            filename="part.stl",
            media_type="model/stl",
            size_bytes=CHUNK_SIZE + 1,
            client_sha256=None,
            options={"target_library_id": 7},
        )

        upload = manager.create(request, owner)

        assert upload.adapter_id == "api_chunks"
        assert manager.plan(upload.id, owner).mode == "api_chunks"

    def test_falls_back_when_native_initiation_lacks_guarantees(
        self, db_session: Session, make_user, tmp_path
    ) -> None:
        manager = SqlArtifactUploadManager(
            db_session,
            staging_root=tmp_path,
            backend=_NativeBackend(fail_begin=True),  # type: ignore[arg-type]
        )
        owner = make_user("fallback-owner")

        upload = manager.create(_upload_request(), owner)

        assert upload.adapter_id == "simple"
        assert manager.plan(upload.id, owner).mode == "simple"

    def test_refuses_native_completion_when_provider_receipts_disagree(
        self, db_session: Session, make_user, tmp_path
    ) -> None:
        backend = _NativeBackend()
        manager = SqlArtifactUploadManager(
            db_session,
            staging_root=tmp_path,
            backend=backend,  # type: ignore[arg-type]
        )
        owner = make_user("receipt-owner")
        upload = manager.create(_upload_request(), owner)
        for part_number in (1, 2):
            manager.record_native_part(
                upload.id,
                part_number=part_number,
                size_bytes=4,
                checksum_sha256=str(part_number) * 64,
                etag=f'"durable-{part_number}"',
                actor=owner,
            )
        backend.remote_parts = [
            NativeMultipartPart(1, 4, "1" * 64, '"different"'),
            NativeMultipartPart(2, 4, "2" * 64, '"durable-2"'),
        ]

        with pytest.raises(
            NativeMultipartError, match="native_upload_receipts_mismatch"
        ):
            manager.finalize(upload.id, owner)

        assert backend.completed is False
        db_session.refresh(upload)
        assert upload.state == ArtifactUploadState.FAILED

    def test_rejects_a_stale_state_version(
        self,
        db_session: Session,
        make_user,
        make_artifact_upload,
    ) -> None:
        upload = make_artifact_upload(make_user("cas-owner"))
        db_session.expunge(upload)
        stale = upload
        db_session.execute(
            update(ArtifactUploadSession)
            .where(ArtifactUploadSession.id == upload.id)
            .values(state=ArtifactUploadState.UPLOADING.value, version=1)
        )
        db_session.commit()

        with pytest.raises(ArtifactUploadError, match="state_conflict"):
            SqlArtifactUploadManager(db_session).transition(
                stale, ArtifactUploadState.ABORTED
            )

        current = db_session.get(ArtifactUploadSession, stale.id)
        assert current is not None
        assert current.state == ArtifactUploadState.UPLOADING
        assert current.version == 1
