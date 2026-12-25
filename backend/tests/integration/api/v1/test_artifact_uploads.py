"""Defend the authenticated, provider-neutral resumable upload HTTP protocol.

A failure here means clients may lose resumability, isolation, or ingestion handoff.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import os
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from printstash_core.files import PublicationStrategy
from sqlalchemy import event
from sqlmodel import Session, select
from starlette.requests import Request

import app.modules.storage.storage_backend.runtime as storage_runtime
from app.api.v1 import artifact_uploads as upload_api
from app.db.models import (
    ArtifactUploadPart,
    ArtifactUploadSession,
    ArtifactUploadState,
    AuditLog,
    CollectionPermission,
    CollectionRole,
    File,
    FileRevisionStatus,
    FileType,
    Model,
)
from app.modules.administration import runtime_config
from app.modules.identity import admission
from app.modules.ingestion.artifact_uploads import (
    ArtifactUploadError,
    SqlArtifactUploadManager,
)
from app.modules.ingestion.artifact_uploads.api_chunks import (
    CHUNK_SIZE,
    ApiChunkError,
    ApiChunkUploadAdapter,
)
from app.modules.storage.storage_backend.contracts import (
    CreationReceipt,
    NativeMultipartCapability,
    NativeMultipartHandle,
    NativeMultipartPart,
)
from app.schemas.artifact_uploads import ArtifactUploadCreate
from tests._env import use_local_storage
from tests.factories import content
from tests.integration.api.v1._ingest_assertions import drain_work


def _request(payload: bytes) -> dict[str, object]:
    return {
        "purpose": "model",
        "target_role": "new_model",
        "filename": "cube.stl",
        "media_type": "model/stl",
        "size_bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }


def _put_chunk(
    client: TestClient,
    headers: dict[str, str],
    upload_id: str,
    payload: bytes,
    *,
    sha256: str | None = None,
    index: int = 0,
    offset: int = 0,
):
    return client.put(
        f"/api/v1/artifact-uploads/{upload_id}/chunks/{index}",
        params={
            "offset": offset,
            "length": len(payload),
            "sha256": sha256 or hashlib.sha256(payload).hexdigest(),
        },
        content=payload,
        headers=headers,
    )


class _NativeUploadBackend:
    staging_publication_strategy = PublicationStrategy.AUTO
    storage_target = None

    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self.native_multipart_capability = NativeMultipartCapability(
            part_size=max(1, len(payload) // 2), max_parts=10
        )
        self.remote_parts: list[NativeMultipartPart] = []
        self.signed: list[int] = []
        self.cleaned = False

    def begin_native_multipart(self, *, session_id: str, **_kwargs):
        return NativeMultipartHandle(
            key=f"private/{session_id}",
            upload_id="opaque-native-id",
            ownership_token="owned-token",
        )

    def sign_native_multipart_part(
        self, _handle, *, part_number: int, **_kwargs
    ) -> str:
        self.signed.append(part_number)
        return f"https://upload.example.test/part/{part_number}?signature=redacted"

    def list_native_multipart_parts(self, _handle):
        return self.remote_parts

    def complete_native_multipart(self, handle, _parts):
        return CreationReceipt(
            key=handle.key,
            size=len(self.payload),
            token=handle.ownership_token,
            backend="fake",
            namespace="private",
            etag='"complete"',
            version_id="v1",
        )

    def download_to_path(self, _key: str, destination: Path) -> Path:
        destination.write_bytes(self.payload)
        return destination

    def rollback_create(self, _receipt: CreationReceipt) -> bool:
        self.cleaned = True
        return True

    def abort_native_multipart(self, _handle) -> None:
        self.cleaned = True


class TestArtifactUploads:
    def test_returns_upload_instants(self, client, auth_headers, db_session, tmp_path):
        use_local_storage(tmp_path)
        payload = content.binary_stl()
        created = client.post(
            "/api/v1/artifact-uploads", json=_request(payload), headers=auth_headers
        )
        assert created.status_code == 201
        receipt = created.json()
        upload_id = receipt["id"]
        path = f"/api/v1/artifact-uploads/{upload_id}"
        plan = client.get(f"{path}/plan", headers=auth_headers).json()
        part = _put_chunk(client, auth_headers, upload_id, payload).json()["session"]
        stored = db_session.get(ArtifactUploadSession, upload_id)

        assert stored is not None
        assert plan["expires_at"] == receipt["expires_at"] == part["expires_at"]
        assert part["created_at"] == receipt["created_at"]
        assert datetime.fromisoformat(receipt["updated_at"]).tzinfo == UTC
        for field in ("created_at", "updated_at", "expires_at"):
            assert datetime.fromisoformat(part[field]) == getattr(
                stored, field
            ).replace(tzinfo=UTC)

    @pytest.mark.parametrize(
        ("collection", "enabled", "status", "detail", "reads"),
        [
            ("  ", False, 403, "collection_required", []),
            (
                "unknown",
                False,
                403,
                "collection_permission_denied",
                ["collections", "collections"],
            ),
            (
                "restricted",
                False,
                403,
                "collection_permission_denied",
                ["collections", "grants"],
            ),
            (
                "allowed",
                False,
                400,
                "external_libraries_disabled",
                ["collections", "grants", "system_config"],
            ),
            (
                "allowed",
                True,
                400,
                "library_not_found",
                ["collections", "grants", "system_config", "external_libraries"],
            ),
        ],
    )
    def test_upload_checks_collection_before_library(
        self,
        client,
        db_session,
        make_user,
        make_collection,
        grant_role,
        headers_for,
        sql_statements,
        collection,
        enabled,
        status,
        detail,
        reads,
    ):
        editor = make_user()
        grant_role(editor, make_collection("Restricted"), CollectionRole.VIEW)
        grant_role(editor, make_collection("Allowed"), CollectionRole.EDIT)
        runtime_config.set_external_libraries_enabled(db_session, enabled)
        headers = headers_for(editor)
        request = _request(b"x") | {"collection": collection, "target_library_id": 999}

        with sql_statements.recording():
            response = client.post(
                "/api/v1/artifact-uploads", json=request, headers=headers
            )

        assert (response.status_code, response.json()["detail"]) == (status, detail)
        assert not db_session.exec(select(ArtifactUploadSession)).all()
        assert [
            "grants" if "JOIN collection_permissions" in statement.sql else table
            for statement in sql_statements.statements
            for table in ("collections", "system_config", "external_libraries")
            if f"FROM {table} " in statement.sql
        ] == reads

    @pytest.mark.parametrize("collection", [None, "  ", "brand/new"])
    def test_upload_accepts_superuser_collection_fallback(
        self,
        client,
        auth_headers,
        collection,
        sql_statements,
    ):
        with sql_statements.recording():
            response = client.post(
                "/api/v1/artifact-uploads",
                headers=auth_headers,
                json=_request(b"x") | {"collection": collection},
            )
        assert response.status_code == 201, response.text
        assert not any(
            "FROM external_libraries" in s.sql for s in sql_statements.statements
        )

    @pytest.mark.parametrize(
        ("revoked", "status", "detail"),
        [
            ("collection", 403, "collection_permission_denied"),
            ("library", 400, "library_not_found"),
        ],
    )
    def test_finalize_rechecks_ingest_target(
        self,
        client,
        db_session,
        tmp_path,
        make_user,
        make_collection,
        grant_role,
        headers_for,
        make_external_library,
        revoked,
        status,
        detail,
    ):
        use_local_storage(tmp_path)
        runtime_config.set_external_libraries_enabled(db_session, True)
        library = make_external_library(tmp_path / "nas")
        editor = make_user()
        collection = make_collection("Allowed")
        grant = grant_role(editor, collection, CollectionRole.EDIT)
        headers = headers_for(editor)
        payload = content.gcode()
        request = _request(payload) | {
            "purpose": "gcode",
            "filename": "part.gcode",
            "collection": collection.path,
            "target_library_id": library.id,
        }
        created = client.post("/api/v1/artifact-uploads", json=request, headers=headers)
        assert created.status_code == 201, created.text
        upload_id = created.json()["id"]
        assert _put_chunk(client, headers, upload_id, payload).status_code == 200
        if revoked == "collection":
            db_session.delete(grant)
        else:
            library.enabled = False
        db_session.commit()

        response = client.post(
            f"/api/v1/artifact-uploads/{upload_id}/finalize", headers=headers
        )

        assert (response.status_code, response.json()["detail"]) == (status, detail)
        pending = db_session.get(ArtifactUploadSession, upload_id)
        assert pending is not None
        assert pending.state == ArtifactUploadState.UPLOADING
        assert pending.job_id is None

    def test_preserves_active_upload_verification_during_recovery(
        self, client, auth_headers, tmp_path, monkeypatch
    ):
        from app.modules.ingestion.artifact_uploads import reconcile_artifact_uploads
        from app.modules.ingestion.artifact_uploads.api_chunks import (
            ApiChunkUploadAdapter,
        )

        use_local_storage(tmp_path)
        storage_runtime.get_backend().ensure_setup()
        payload = content.ascii_stl()
        created = client.post(
            "/api/v1/artifact-uploads", json=_request(payload), headers=auth_headers
        )
        assert created.status_code == 201, created.text
        upload_id = created.json()["id"]
        assert _put_chunk(client, auth_headers, upload_id, payload).status_code == 200
        assemble = ApiChunkUploadAdapter.assemble

        def recover_during_verification(adapter, upload):
            reconcile_artifact_uploads()
            return assemble(adapter, upload)

        monkeypatch.setattr(
            ApiChunkUploadAdapter, "assemble", recover_during_verification
        )
        finalized = client.post(
            f"/api/v1/artifact-uploads/{upload_id}/finalize", headers=auth_headers
        )

        assert finalized.status_code == 200, finalized.text
        assert finalized.json()["job_id"] is not None
        assert (
            finalized.json()["verified_sha256"] == hashlib.sha256(payload).hexdigest()
        )

    def test_resumable_upload_without_hardlinks(
        self, client, auth_headers, db_session, tmp_path, monkeypatch
    ):
        def unavailable(*args, **kwargs):
            raise PermissionError(errno.EPERM, "Operation not permitted")

        monkeypatch.setattr(os, "link", unavailable)
        use_local_storage(tmp_path)
        storage_runtime.get_backend().ensure_setup()
        payload = content.ascii_stl()
        created = client.post(
            "/api/v1/artifact-uploads", json=_request(payload), headers=auth_headers
        )
        assert created.status_code == 201, created.text
        upload_id = created.json()["id"]

        uploaded = _put_chunk(client, auth_headers, upload_id, payload)
        assert uploaded.status_code == 200, uploaded.text
        retried = _put_chunk(client, auth_headers, upload_id, payload)
        assert retried.status_code == 200, retried.text
        finalized = client.post(
            f"/api/v1/artifact-uploads/{upload_id}/finalize", headers=auth_headers
        )
        assert finalized.status_code == 200, finalized.text
        drain_work()

        artifact = db_session.exec(
            select(File).where(File.sha256 == hashlib.sha256(payload).hexdigest())
        ).one()
        downloaded = client.get(
            f"/api/v1/files/{artifact.id}/download", headers=auth_headers
        )
        assert downloaded.status_code == 200, downloaded.text
        assert downloaded.content == payload

    def test_resumable_dxf_upload_persists_the_original_bytes(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        tmp_path,
    ) -> None:
        use_local_storage(tmp_path)
        payload = b"0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n"
        request = {
            **_request(payload),
            "filename": "drawing.dxf",
            "media_type": "image/vnd.dxf",
        }
        created = client.post(
            "/api/v1/artifact-uploads", json=request, headers=auth_headers
        )
        assert created.status_code == 201, created.text
        upload_id = created.json()["id"]
        assert _put_chunk(client, auth_headers, upload_id, payload).status_code == 200
        finalized = client.post(
            f"/api/v1/artifact-uploads/{upload_id}/finalize", headers=auth_headers
        )
        assert finalized.status_code == 200, finalized.text
        drain_work()
        artifact = db_session.exec(
            select(File).where(File.sha256 == hashlib.sha256(payload).hexdigest())
        ).one()
        assert artifact.file_type == FileType.DXF
        downloaded = client.get(
            f"/api/v1/files/{artifact.id}/download", headers=auth_headers
        )
        assert downloaded.content == payload

    def test_validates_file_types_for_each_upload_purpose(self) -> None:
        upload_api._validate_purpose_file(
            ArtifactUploadCreate(
                purpose="archive",
                target_role="new_model",
                filename="bundle.zip",
                size_bytes=1,
            )
        )
        upload_api._validate_purpose_file(
            ArtifactUploadCreate(
                purpose="browser_capture",
                target_role="new_model",
                filename="capture.bin",
                size_bytes=1,
            )
        )

        with pytest.raises(HTTPException) as raised:
            upload_api._validate_purpose_file(
                ArtifactUploadCreate(
                    purpose="archive",
                    target_role="new_model",
                    filename="bundle.stl",
                    size_bytes=1,
                )
            )

        assert raised.value.status_code == 400
        assert raised.value.detail == "unsupported_file_type"

    @pytest.mark.parametrize(
        ("error", "status_code"),
        [
            (ArtifactUploadError("artifact_upload_expired"), 410),
            (ArtifactUploadError("staging_capacity_exceeded"), 507),
            (ApiChunkError("artifact_upload_chunk_length_invalid"), 422),
        ],
    )
    def test_maps_protocol_errors_to_stable_http_statuses(
        self, error: Exception, status_code: int
    ) -> None:
        assert upload_api._translate_error(error).status_code == status_code

    def test_rejects_missing_plus_malformed_revision_targets(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        payload = content.gcode()
        base = _request(payload) | {
            "purpose": "revision",
            "filename": "revision.gcode",
        }

        missing = client.post(
            "/api/v1/artifact-uploads",
            json=base,
            headers=auth_headers,
        )
        malformed = client.post(
            "/api/v1/artifact-uploads",
            json=base | {"target_role": "model_revision", "target_id": "not-an-id"},
            headers=auth_headers,
        )

        assert missing.status_code == 422
        assert missing.json()["detail"] == "revision_target_required"
        assert malformed.status_code == 422
        assert malformed.json()["detail"] == "revision_target_invalid"

    def test_missing_plan_plus_native_operations_return_protocol_errors(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        assert (
            client.get(
                "/api/v1/artifact-uploads/missing/plan", headers=auth_headers
            ).status_code
            == 404
        )
        payload = b"proxy-only"
        upload_id = client.post(
            "/api/v1/artifact-uploads", json=_request(payload), headers=auth_headers
        ).json()["id"]
        signed = client.post(
            f"/api/v1/artifact-uploads/{upload_id}/parts/1/sign",
            json={"checksum_sha256": "a" * 64},
            headers=auth_headers,
        )
        recorded = client.post(
            f"/api/v1/artifact-uploads/{upload_id}/parts/1",
            json={
                "size_bytes": len(payload),
                "checksum_sha256": "a" * 64,
                "etag": '"part-1"',
            },
            headers=auth_headers,
        )

        assert signed.status_code == 422
        assert recorded.status_code == 422

    def test_rejects_a_non_numeric_content_length(
        self,
    ) -> None:
        request = Request(
            {"type": "http", "headers": [(b"content-length", b"invalid")]}
        )
        with pytest.raises(HTTPException) as raised:
            asyncio.run(
                upload_api.put_artifact_upload_chunk(
                    "upload-1",
                    0,
                    request,
                    offset=0,
                    length=1,
                    sha256="a" * 64,
                    actor=None,  # type: ignore[arg-type]
                )
            )

        assert raised.value.status_code == 400
        assert raised.value.detail == "content_length_invalid"

    def test_rejects_an_oversized_declared_content_length(self) -> None:
        request = Request(
            {
                "type": "http",
                "headers": [(b"content-length", str(CHUNK_SIZE + 1).encode())],
            }
        )

        with pytest.raises(HTTPException) as raised:
            asyncio.run(
                upload_api.put_artifact_upload_chunk(
                    "upload-1",
                    0,
                    request,
                    offset=0,
                    length=1,
                    sha256="a" * 64,
                    actor=None,  # type: ignore[arg-type]
                )
            )

        assert raised.value.status_code == 413
        assert raised.value.detail == "upload_chunk_too_large"

    def test_rejects_a_stream_that_exceeds_the_chunk_limit(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def receive() -> dict[str, object]:
            return {"type": "http.request", "body": b"too-large", "more_body": False}

        monkeypatch.setattr(upload_api, "CHUNK_SIZE", 1)
        request = Request({"type": "http", "headers": []}, receive)

        with pytest.raises(HTTPException) as raised:
            asyncio.run(
                upload_api.put_artifact_upload_chunk(
                    "upload-1",
                    0,
                    request,
                    offset=0,
                    length=1,
                    sha256="a" * 64,
                    actor=None,  # type: ignore[arg-type]
                )
            )

        assert raised.value.status_code == 413
        assert raised.value.detail == "upload_chunk_too_large"

    def test_create_is_idempotent_for_the_same_client_key(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
    ) -> None:
        headers = auth_headers | {"Idempotency-Key": "artifact-upload:test-key"}
        first = client.post(
            "/api/v1/artifact-uploads", json=_request(b"x"), headers=headers
        )
        second = client.post(
            "/api/v1/artifact-uploads", json=_request(b"x"), headers=headers
        )

        assert first.status_code == second.status_code == 201
        assert first.json()["id"] == second.json()["id"]
        assert len(db_session.exec(select(ArtifactUploadSession)).all()) == 1

    def test_rejects_an_oversized_session_before_accepting_bytes(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        request = _request(b"x") | {"size_bytes": 512 * 1024 * 1024 + 1}

        response = client.post(
            "/api/v1/artifact-uploads", json=request, headers=auth_headers
        )

        assert response.status_code == 413
        assert response.json()["detail"] == "upload_too_large"

    def test_rejects_a_chunk_body_larger_than_the_protocol_bound(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        payload = b"x"
        upload_id = client.post(
            "/api/v1/artifact-uploads", json=_request(payload), headers=auth_headers
        ).json()["id"]

        response = client.put(
            f"/api/v1/artifact-uploads/{upload_id}/chunks/0",
            params={
                "offset": 0,
                "length": 1,
                "sha256": hashlib.sha256(payload).hexdigest(),
            },
            content=payload,
            headers=auth_headers | {"content-length": str(CHUNK_SIZE + 1)},
        )

        assert response.status_code == 413
        assert response.json()["detail"] == "upload_chunk_too_large"

    def test_rate_limits_repeated_session_creation(
        self, client: TestClient, auth_headers: dict[str, str], monkeypatch
    ) -> None:
        now = admission.utcnow()
        monkeypatch.setattr(admission, "utcnow", lambda: now)
        responses = [
            client.post(
                "/api/v1/artifact-uploads", json=_request(b"x"), headers=auth_headers
            )
            for _ in range(upload_api.CREATE_SESSIONS_PER_MINUTE + 1)
        ]

        assert all(response.status_code != 429 for response in responses[:-1])
        assert responses[-1].status_code == 429
        assert responses[-1].json()["detail"] == "rate_limited"

    def test_native_parts_bypass_the_chunk_request_body(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        tmp_path,
        monkeypatch,
    ) -> None:
        use_local_storage(tmp_path)
        payload = content.binary_stl() + b"padding"
        backend = _NativeUploadBackend(payload)
        monkeypatch.setattr(
            "app.modules.ingestion.artifact_uploads.manager.get_backend",
            lambda: backend,
        )
        request = _request(payload)
        created = client.post(
            "/api/v1/artifact-uploads", json=request, headers=auth_headers
        )
        upload_id = created.json()["id"]
        assert created.json()["mode"] == "native_parts"

        part_size = backend.native_multipart_capability.part_size
        chunks = [
            payload[offset : offset + part_size]
            for offset in range(0, len(payload), part_size)
        ]
        for part_number, chunk in enumerate(chunks, start=1):
            checksum = hashlib.sha256(chunk).hexdigest()
            signed = client.post(
                f"/api/v1/artifact-uploads/{upload_id}/parts/{part_number}/sign",
                json={"checksum_sha256": checksum},
                headers=auth_headers,
            )
            assert signed.status_code == 200
            assert signed.headers["cache-control"] == "no-store"
            assert "signature" not in str(created.json()).lower()
            etag = f'"part-{part_number}"'
            backend.remote_parts.append(
                NativeMultipartPart(part_number, len(chunk), checksum, etag)
            )
            recorded = client.post(
                f"/api/v1/artifact-uploads/{upload_id}/parts/{part_number}",
                json={
                    "size_bytes": len(chunk),
                    "checksum_sha256": checksum,
                    "etag": etag,
                },
                headers=auth_headers,
            )
            assert recorded.status_code == 200

        finalized = client.post(
            f"/api/v1/artifact-uploads/{upload_id}/finalize", headers=auth_headers
        )

        assert finalized.status_code == 200
        drain_work()
        completed = client.get(
            f"/api/v1/artifact-uploads/{upload_id}", headers=auth_headers
        ).json()
        assert completed["state"] == "completed"
        assert backend.cleaned is True
        artifact = db_session.exec(
            select(File).where(File.sha256 == hashlib.sha256(payload).hexdigest())
        ).one()
        assert artifact.size_bytes == len(payload)

    def test_provider_neutral_protocol_reaches_ingestion(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        tmp_path,
    ) -> None:
        use_local_storage(tmp_path)
        payload = content.binary_stl()
        created = client.post(
            "/api/v1/artifact-uploads", json=_request(payload), headers=auth_headers
        )
        assert created.status_code == 201
        upload_id = created.json()["id"]
        assert created.json()["mode"] == "simple"

        plan = client.get(
            f"/api/v1/artifact-uploads/{upload_id}/plan", headers=auth_headers
        )
        assert plan.status_code == 200
        assert plan.headers["cache-control"] == "no-store"
        assert plan.json()["mode"] == "simple"
        assert "provider" not in str(plan.json()).lower()

        first = _put_chunk(client, auth_headers, upload_id, payload)
        duplicate = _put_chunk(client, auth_headers, upload_id, payload)
        assert first.status_code == duplicate.status_code == 200
        assert duplicate.json()["session"]["received_bytes"] == len(payload)
        assert len(duplicate.json()["session"]["parts"]) == 1

        status = client.get(
            f"/api/v1/artifact-uploads/{upload_id}", headers=auth_headers
        )
        assert status.headers["cache-control"] == "no-store"
        assert status.json()["received_bytes"] == len(payload)
        assert not {
            "protected_native_id",
            "staging_identity_json",
            "destination_ref",
            "request_json",
        }.intersection(status.json())

        finalized = client.post(
            f"/api/v1/artifact-uploads/{upload_id}/finalize", headers=auth_headers
        )
        assert finalized.status_code == 200
        assert finalized.json()["state"] == "ingesting"
        assert finalized.json()["verified_size"] == len(payload)
        assert (
            finalized.json()["verified_sha256"] == hashlib.sha256(payload).hexdigest()
        )

        path = f"/api/v1/artifact-uploads/{upload_id}"
        cancellation = client.delete(path, headers=auth_headers)
        assert cancellation.status_code == 409
        assert cancellation.json()["detail"] == "artifact_upload_state_conflict"
        assert client.get(path, headers=auth_headers).json() == finalized.json()

        rows = db_session.exec(
            select(ArtifactUploadPart).where(ArtifactUploadPart.session_id == upload_id)
        ).all()
        assert len(rows) == 1
        drain_work()
        completed = client.get(
            f"/api/v1/artifact-uploads/{upload_id}", headers=auth_headers
        )
        assert completed.json()["state"] == "completed"
        repeated = client.post(
            f"/api/v1/artifact-uploads/{upload_id}/finalize", headers=auth_headers
        )
        assert repeated.status_code == 200
        assert repeated.json()["state"] == "completed"
        assert repeated.json()["job_id"] == finalized.json()["job_id"]
        artifact = db_session.exec(
            select(File).where(File.sha256 == hashlib.sha256(payload).hexdigest())
        ).one()
        assert db_session.get(Model, artifact.model_id) is not None
        actions = {
            row.action
            for row in db_session.exec(
                select(AuditLog).where(AuditLog.resource_type == "artifact_upload")
            ).all()
        }
        assert {"artifact_upload.create", "artifact_upload.finalize"} <= actions

    def test_resumes_an_out_of_order_upload_from_the_saved_plan(
        self, client: TestClient, auth_headers: dict[str, str], tmp_path
    ) -> None:
        use_local_storage(tmp_path)
        payload = content.oversized_gcode(min_bytes=CHUNK_SIZE)
        created = client.post(
            "/api/v1/artifact-uploads",
            json=_request(payload) | {"purpose": "gcode", "filename": "resumed.gcode"},
            headers=auth_headers,
        )
        assert created.status_code == 201, created.text
        assert created.json()["mode"] == "api_chunks"
        upload_id = created.json()["id"]
        upload_url = f"/api/v1/artifact-uploads/{upload_id}"
        initial = client.get(f"{upload_url}/plan", headers=auth_headers)
        assert initial.status_code == 200, initial.text
        chunk_size = initial.json()["chunk_size"]
        first, tail = payload[:chunk_size], payload[chunk_size:]
        uploaded = _put_chunk(
            client, auth_headers, upload_id, tail, index=1, offset=chunk_size
        )
        assert uploaded.status_code == 200, uploaded.text

        resumed = client.get(f"{upload_url}/plan", headers=auth_headers)
        assert resumed.status_code == 200, resumed.text
        assert resumed.json()["uploaded_parts"] == [
            {
                "index": 1,
                "offset": chunk_size,
                "size_bytes": len(tail),
                "sha256": hashlib.sha256(tail).hexdigest(),
            }
        ]
        uploaded = _put_chunk(client, auth_headers, upload_id, first)
        assert uploaded.status_code == 200, uploaded.text
        finalized = client.post(f"{upload_url}/finalize", headers=auth_headers)
        assert finalized.status_code == 200, finalized.text
        drain_work()

        job = client.get(
            f"/api/v1/jobs/{finalized.json()['job_id']}", headers=auth_headers
        )
        assert job.status_code == 200, job.text
        assert job.json()["state"] == "completed", job.text
        downloaded = client.get(
            f"/api/v1/files/{job.json()['file_id']}/download", headers=auth_headers
        )
        assert downloaded.status_code == 200, downloaded.text
        assert downloaded.content == payload

    def test_concurrent_duplicate_finalize_returns_the_winners_state(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        tmp_path,
        monkeypatch,
    ) -> None:
        use_local_storage(tmp_path)
        payload = content.binary_stl()
        upload_id = client.post(
            "/api/v1/artifact-uploads", json=_request(payload), headers=auth_headers
        ).json()["id"]
        assert _put_chunk(client, auth_headers, upload_id, payload).status_code == 200
        transition = SqlArtifactUploadManager.transition
        raced = False

        def concurrent_claim(self, upload, target, **changes):
            nonlocal raced
            if target == ArtifactUploadState.INGESTING and not changes and not raced:
                raced = True
                upload.state = ArtifactUploadState.INGESTING
                upload.version += 1
                self.session.add(upload)
                self.session.commit()
                raise ArtifactUploadError("artifact_upload_state_conflict")
            return transition(self, upload, target, **changes)

        monkeypatch.setattr(SqlArtifactUploadManager, "transition", concurrent_claim)

        response = client.post(
            f"/api/v1/artifact-uploads/{upload_id}/finalize", headers=auth_headers
        )

        assert response.status_code == 200
        assert response.json()["state"] == "ingesting"
        assert response.json()["job_id"] is None

    def test_gcode_uses_the_normal_ingestion_pipeline(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        tmp_path,
    ) -> None:
        use_local_storage(tmp_path)
        payload = content.gcode()
        request = _request(payload) | {
            "purpose": "gcode",
            "filename": "calibration.gcode",
        }
        upload_id = client.post(
            "/api/v1/artifact-uploads", json=request, headers=auth_headers
        ).json()["id"]
        assert _put_chunk(client, auth_headers, upload_id, payload).status_code == 200

        response = client.post(
            f"/api/v1/artifact-uploads/{upload_id}/finalize", headers=auth_headers
        )

        assert response.status_code == 200
        drain_work()
        completed = client.get(
            f"/api/v1/artifact-uploads/{upload_id}", headers=auth_headers
        ).json()
        assert completed["state"] == "completed"
        artifact = db_session.exec(
            select(File).where(File.sha256 == hashlib.sha256(payload).hexdigest())
        ).one()
        assert artifact.file_type == FileType.GCODE

    def test_simple_slicer_client_needs_only_canonical_http_state(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        tmp_path,
    ) -> None:
        use_local_storage(tmp_path)
        payload = content.gcode(marker="simple slicer client")
        request = _request(payload) | {
            "purpose": "slicer",
            "filename": "slicer-output.gcode",
        }
        created = client.post(
            "/api/v1/artifact-uploads", json=request, headers=auth_headers
        )
        upload_id = created.json()["id"]

        assert created.status_code == 201
        assert _put_chunk(client, auth_headers, upload_id, payload).status_code == 200
        finalized = client.post(
            f"/api/v1/artifact-uploads/{upload_id}/finalize", headers=auth_headers
        )

        assert finalized.status_code == 200
        assert finalized.json()["job_id"]
        drain_work()
        assert (
            client.get(
                f"/api/v1/artifact-uploads/{upload_id}", headers=auth_headers
            ).json()["state"]
            == "completed"
        )
        assert db_session.exec(
            select(File).where(File.sha256 == hashlib.sha256(payload).hexdigest())
        ).one()

    def test_revision_attaches_to_the_authorized_model(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        make_model,
        tmp_path,
    ) -> None:
        use_local_storage(tmp_path)
        model = make_model(name="Revision target")
        payload = content.gcode(marker="resumable revision")
        request = _request(payload) | {
            "purpose": "revision",
            "target_role": "model_revision",
            "target_id": str(model.id),
            "filename": "revision.gcode",
            "revision_label": "Resumable",
            "revision_status": "needs_test",
        }
        upload_id = client.post(
            "/api/v1/artifact-uploads", json=request, headers=auth_headers
        ).json()["id"]
        assert _put_chunk(client, auth_headers, upload_id, payload).status_code == 200

        response = client.post(
            f"/api/v1/artifact-uploads/{upload_id}/finalize", headers=auth_headers
        )

        assert response.status_code == 200
        drain_work()
        completed = client.get(
            f"/api/v1/artifact-uploads/{upload_id}", headers=auth_headers
        ).json()
        assert completed["state"] == "completed"
        artifact = db_session.exec(
            select(File).where(File.sha256 == hashlib.sha256(payload).hexdigest())
        ).one()
        assert artifact.model_id == model.id
        assert artifact.revision_label == "Resumable"
        assert artifact.revision_status == FileRevisionStatus.NEEDS_TEST

    def test_sliced_archive_upload_persists_embedded_settings(
        self, client, auth_headers, db_session, make_model, tmp_path
    ) -> None:
        from app.db.models import Metadata
        from tests.fixtures.three_mf_projects import build_sliced_project

        use_local_storage(tmp_path)
        model = make_model(name="Sliced revision target")
        payload = build_sliced_project(plate_numbers=(1, 2))
        request = _request(payload) | {
            "purpose": "revision",
            "target_role": "model_revision",
            "target_id": str(model.id),
            "filename": "sliced.gcode.3mf",
        }
        created = client.post(
            "/api/v1/artifact-uploads", json=request, headers=auth_headers
        )
        assert created.status_code == 201, created.text
        upload_id = created.json()["id"]
        assert _put_chunk(client, auth_headers, upload_id, payload).status_code == 200
        response = client.post(
            f"/api/v1/artifact-uploads/{upload_id}/finalize", headers=auth_headers
        )
        assert response.status_code == 200, response.text
        drain_work()
        assert (
            client.get(
                f"/api/v1/artifact-uploads/{upload_id}", headers=auth_headers
            ).json()["state"]
            == "completed"
        )
        artifact = db_session.exec(
            select(File).where(File.sha256 == hashlib.sha256(payload).hexdigest())
        ).one()
        assert artifact.model_id == model.id
        assert artifact.file_type is FileType.GCODE
        assert (
            db_session.exec(
                select(Metadata).where(Metadata.file_id == artifact.id)
            ).one()
            is not None
        )
        plates = client.get(
            f"/api/v1/files/{artifact.id}/gcode-plates", headers=auth_headers
        )
        assert plates.status_code == 200, plates.text
        assert [plate["number"] for plate in plates.json()["plate_metadata"]] == [1, 2]

    def test_plain_3mf_is_not_accepted_as_a_gcode_revision(
        self, client, auth_headers, make_model
    ) -> None:
        model = make_model(name="Plain source target")
        request = _request(b"test") | {
            "purpose": "revision",
            "target_role": "model_revision",
            "target_id": str(model.id),
            "filename": "source.3mf",
        }
        response = client.post(
            "/api/v1/artifact-uploads", json=request, headers=auth_headers
        )
        assert response.status_code == 400
        assert response.json()["detail"] == "unsupported_file_type"

    def test_revision_requires_an_existing_target(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
    ) -> None:
        payload = content.gcode()
        request = _request(payload) | {
            "purpose": "revision",
            "target_role": "model_revision",
            "target_id": "999999",
            "filename": "revision.gcode",
        }

        response = client.post(
            "/api/v1/artifact-uploads", json=request, headers=auth_headers
        )

        assert response.status_code == 404
        assert response.json()["detail"] == "model_not_found"

    def test_hash_mismatch_creates_no_ingestion_job(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        tmp_path,
    ) -> None:
        use_local_storage(tmp_path)
        payload = content.binary_stl()
        request = _request(payload) | {"sha256": "0" * 64}
        upload_id = client.post(
            "/api/v1/artifact-uploads", json=request, headers=auth_headers
        ).json()["id"]
        assert _put_chunk(client, auth_headers, upload_id, payload).status_code == 200

        response = client.post(
            f"/api/v1/artifact-uploads/{upload_id}/finalize", headers=auth_headers
        )

        assert response.status_code == 422
        db_session.expire_all()
        upload = db_session.get(ArtifactUploadSession, upload_id)
        assert upload is not None
        assert str(upload.state) == "failed"
        assert upload.job_id is None
        assert not db_session.exec(
            select(File).where(File.sha256 == hashlib.sha256(payload).hexdigest())
        ).all()

    def test_finalize_rechecks_revision_authorization(
        self,
        client: TestClient,
        db_session: Session,
        make_user,
        make_collection,
        make_model,
        headers_for,
        grant_role,
        tmp_path,
    ) -> None:
        use_local_storage(tmp_path)
        editor = make_user("revoked-upload-editor")
        collection = make_collection("Restricted")
        grant_role(editor, collection, CollectionRole.EDIT)
        model = make_model("Restricted model", collection=collection)
        headers = headers_for(editor)
        payload = content.gcode()
        request = _request(payload) | {
            "purpose": "revision",
            "target_role": "model_revision",
            "target_id": str(model.id),
            "filename": "revision.gcode",
        }
        upload_id = client.post(
            "/api/v1/artifact-uploads", json=request, headers=headers
        ).json()["id"]
        assert _put_chunk(client, headers, upload_id, payload).status_code == 200
        permission = db_session.exec(
            select(CollectionPermission).where(
                CollectionPermission.user_id == editor.id,
                CollectionPermission.collection_id == collection.id,
            )
        ).one()
        db_session.delete(permission)
        db_session.commit()

        response = client.post(
            f"/api/v1/artifact-uploads/{upload_id}/finalize", headers=headers
        )

        assert response.status_code == 403
        assert not db_session.exec(
            select(File).where(File.sha256 == hashlib.sha256(payload).hexdigest())
        ).all()

    def test_unrelated_user_cannot_access_an_upload(
        self,
        client: TestClient,
        user_headers,
    ) -> None:
        owner_headers = user_headers("upload-owner", is_superuser=True)
        other_headers = user_headers("upload-stranger")
        payload = b"private"
        created = client.post(
            "/api/v1/artifact-uploads", json=_request(payload), headers=owner_headers
        )
        upload_id = created.json()["id"]

        assert (
            client.get(
                f"/api/v1/artifact-uploads/{upload_id}", headers=other_headers
            ).status_code
            == 404
        )
        assert _put_chunk(client, other_headers, upload_id, payload).status_code == 404
        assert (
            client.delete(
                f"/api/v1/artifact-uploads/{upload_id}", headers=other_headers
            ).status_code
            == 404
        )

    def test_conflicting_duplicate_preserves_receipt(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
    ) -> None:
        original = b"first"
        replacement = b"other"
        created = client.post(
            "/api/v1/artifact-uploads", json=_request(original), headers=auth_headers
        )
        upload_id = created.json()["id"]
        assert _put_chunk(client, auth_headers, upload_id, original).status_code == 200

        conflict = _put_chunk(client, auth_headers, upload_id, replacement)

        assert conflict.status_code == 409
        status = client.get(
            f"/api/v1/artifact-uploads/{upload_id}", headers=auth_headers
        ).json()
        assert status["received_bytes"] == len(original)
        assert status["parts"][0]["sha256"] == hashlib.sha256(original).hexdigest()

    def test_abort_is_idempotent(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
    ) -> None:
        payload = b"cancel"
        upload_id = client.post(
            "/api/v1/artifact-uploads", json=_request(payload), headers=auth_headers
        ).json()["id"]
        assert _put_chunk(client, auth_headers, upload_id, payload).status_code == 200

        first = client.delete(
            f"/api/v1/artifact-uploads/{upload_id}", headers=auth_headers
        )
        second = client.delete(
            f"/api/v1/artifact-uploads/{upload_id}", headers=auth_headers
        )

        assert first.status_code == second.status_code == 200
        assert second.json()["state"] == "aborted"
        upload = db_session.get(ArtifactUploadSession, upload_id)
        assert upload is not None
        assert db_session.exec(
            select(AuditLog).where(AuditLog.action == "artifact_upload.abort")
        ).first()
        assert not db_session.exec(
            select(ArtifactUploadPart).where(ArtifactUploadPart.session_id == upload_id)
        ).all()

    def test_cancelling_a_finalized_upload_leaves_its_import_running(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        tmp_path,
    ) -> None:
        use_local_storage(tmp_path)
        payload = content.binary_stl()
        upload_url = (
            "/api/v1/artifact-uploads/"
            + client.post(
                "/api/v1/artifact-uploads", json=_request(payload), headers=auth_headers
            ).json()["id"]
        )
        upload_id = upload_url.rsplit("/", 1)[1]
        assert _put_chunk(client, auth_headers, upload_id, payload).status_code == 200
        finalized = client.post(f"{upload_url}/finalize", headers=auth_headers)
        assert finalized.status_code == 200, finalized.text

        cancelled = client.delete(upload_url, headers=auth_headers)

        assert cancelled.status_code == 409, cancelled.text
        assert cancelled.json()["detail"] == "artifact_upload_state_conflict"
        drain_work()
        settled = client.get(upload_url, headers=auth_headers).json()
        assert (settled["state"], settled["job_id"]) == (
            "completed",
            finalized.json()["job_id"],
        )
        digest = hashlib.sha256(payload).hexdigest()
        assert (
            len(db_session.exec(select(File).where(File.sha256 == digest)).all()) == 1
        )

    def test_a_chunk_another_tab_records_first_is_a_state_conflict(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        tmp_path,
        monkeypatch,
    ) -> None:
        use_local_storage(tmp_path)
        payload = content.binary_stl()
        upload_id = client.post(
            "/api/v1/artifact-uploads", json=_request(payload), headers=auth_headers
        ).json()["id"]
        write_chunk = ApiChunkUploadAdapter.write_chunk
        other_tab: list[httpx.Response] = []

        def overtaken(adapter, upload, receipt, body):
            if not other_tab:
                other_tab.append(httpx.Response(102))
                other_tab[0] = _put_chunk(client, auth_headers, upload_id, payload)
            write_chunk(adapter, upload, receipt, body)

        monkeypatch.setattr(ApiChunkUploadAdapter, "write_chunk", overtaken)

        second = _put_chunk(client, auth_headers, upload_id, payload)

        assert other_tab[0].status_code == 200, other_tab[0].text
        assert second.status_code == 409, second.text
        assert second.json()["detail"] == "artifact_upload_state_conflict"
        plan = client.get(
            f"/api/v1/artifact-uploads/{upload_id}/plan", headers=auth_headers
        ).json()
        assert [part["index"] for part in plan["uploaded_parts"]] == [0]

    def test_concurrent_duplicate_abort_returns_the_winners_state(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        tmp_path,
        monkeypatch,
    ) -> None:
        use_local_storage(tmp_path)
        payload = b"cancel-race"
        upload_id = client.post(
            "/api/v1/artifact-uploads", json=_request(payload), headers=auth_headers
        ).json()["id"]
        assert _put_chunk(client, auth_headers, upload_id, payload).status_code == 200
        transition = SqlArtifactUploadManager.transition
        raced = False

        def concurrent_abort(self, upload, target, **changes):
            nonlocal raced
            if target == ArtifactUploadState.ABORTED and not raced:
                raced = True
                upload.state = ArtifactUploadState.ABORTED
                upload.version += 1
                self.session.add(upload)
                self.session.commit()
                raise ArtifactUploadError("artifact_upload_state_conflict")
            return transition(self, upload, target, **changes)

        monkeypatch.setattr(SqlArtifactUploadManager, "transition", concurrent_abort)

        response = client.delete(
            f"/api/v1/artifact-uploads/{upload_id}", headers=auth_headers
        )

        assert response.status_code == 200
        assert response.json()["state"] == "aborted"


class TestChunkExecution:
    @pytest.mark.asyncio
    async def test_keeps_loop_responsive_during_chunk_publication(
        self, app, db_session, auth_headers, loop_handshake
    ):
        payload = content.ascii_stl()
        wait_for_loop, observations = loop_handshake
        engine = db_session.get_bind()

        def delayed_query(connection, cursor, statement, parameters, context, many):
            if "artifact_upload_sessions" in statement.lower() and not observations:
                wait_for_loop()

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            created = await client.post(
                "/api/v1/artifact-uploads", json=_request(payload), headers=auth_headers
            )
            assert created.status_code == 201, created.text
            upload_id = created.json()["id"]
            event.listen(engine, "before_cursor_execute", delayed_query)
            try:
                uploaded = await client.put(
                    f"/api/v1/artifact-uploads/{upload_id}/chunks/0",
                    params={
                        "offset": 0,
                        "length": len(payload),
                        "sha256": hashlib.sha256(payload).hexdigest(),
                    },
                    headers=auth_headers,
                    content=payload,
                )
            finally:
                event.remove(engine, "before_cursor_execute", delayed_query)

        assert uploaded.status_code == 200, uploaded.text
        assert uploaded.json()["part"]["size_bytes"] == len(payload)
        assert observations == [True]


class TestCommandOwnership:
    @pytest.mark.asyncio
    async def test_closes_authentication_before_receiving_chunk_body(
        self, app, db_session, auth_headers
    ):
        from app.db.session import get_session_factory, override_session_factory
        from tests.fakes.thread_sessions import ThreadBoundSessionFactory

        payload = content.ascii_stl()
        factory = ThreadBoundSessionFactory(db_session.get_bind())
        previous = get_session_factory()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            created = await client.post(
                "/api/v1/artifact-uploads", json=_request(payload), headers=auth_headers
            )
            upload_id = created.json()["id"]

            async def body():
                assert factory.opened_count > 0
                assert factory.active_count == 0
                yield payload

            override_session_factory(factory)
            try:
                response = await client.put(
                    f"/api/v1/artifact-uploads/{upload_id}/chunks/0",
                    params={
                        "offset": 0,
                        "length": len(payload),
                        "sha256": hashlib.sha256(payload).hexdigest(),
                    },
                    headers=auth_headers,
                    content=body(),
                )
            finally:
                override_session_factory(previous)

        assert response.status_code == 200, response.text
        assert response.json()["part"]["sha256"] == hashlib.sha256(payload).hexdigest()
        assert factory.active_count == 0
        db_session.expire_all()
        assert db_session.get(ArtifactUploadSession, upload_id).received_bytes == len(
            payload
        )

    @pytest.mark.asyncio
    async def test_creation_keeps_loop_responsive(
        self, app, db_session, auth_headers, loop_handshake
    ):
        payload = content.ascii_stl()
        wait_for_loop, observations = loop_handshake
        engine = db_session.get_bind()

        def delayed_query(connection, cursor, statement, parameters, context, many):
            if "artifact_upload_sessions" in statement.lower() and not observations:
                wait_for_loop()

        event.listen(engine, "before_cursor_execute", delayed_query)
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post(
                    "/api/v1/artifact-uploads",
                    json=_request(payload),
                    headers=auth_headers,
                )
        finally:
            event.remove(engine, "before_cursor_execute", delayed_query)

        assert response.status_code == 201, response.text
        assert observations == [True]
        assert db_session.get(ArtifactUploadSession, response.json()["id"]) is not None

    @pytest.mark.asyncio
    async def test_cancelled_body_preserves_empty_receipts(
        self, app, db_session, auth_headers, local_storage
    ):
        import anyio

        from app.core.config import settings
        from app.db.session import get_session_factory, override_session_factory
        from tests.fakes.thread_sessions import ThreadBoundSessionFactory

        payload = content.ascii_stl()
        factory = ThreadBoundSessionFactory(db_session.get_bind())
        previous = get_session_factory()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            created = await client.post(
                "/api/v1/artifact-uploads", json=_request(payload), headers=auth_headers
            )
            assert created.status_code == 201, created.text
            upload_id = created.json()["id"]
            before_paths = set(settings.staging_dir.rglob("*"))

            async def body():
                yield payload[:10]
                assert factory.opened_count > 0
                assert factory.active_count == 0
                scope.cancel()
                await anyio.sleep(0)
                raise AssertionError("cancelled request body must not continue")

            override_session_factory(factory)
            try:
                with anyio.CancelScope() as scope:
                    await client.put(
                        f"/api/v1/artifact-uploads/{upload_id}/chunks/0",
                        params={
                            "offset": 0,
                            "length": len(payload),
                            "sha256": hashlib.sha256(payload).hexdigest(),
                        },
                        headers=auth_headers,
                        content=body(),
                    )
            finally:
                override_session_factory(previous)

        assert scope.cancelled_caught
        assert factory.active_count == 0
        assert set(settings.staging_dir.rglob("*")) == before_paths
        db_session.expire_all()
        assert db_session.get(ArtifactUploadSession, upload_id).received_bytes == 0
        assert (
            db_session.exec(
                select(ArtifactUploadPart).where(
                    ArtifactUploadPart.session_id == upload_id
                )
            ).all()
            == []
        )

    def test_payload_override_preserves_upload_authentication(
        self, app, client, make_user
    ):
        from app.core.security import get_token_payload

        owner = make_user(superuser=True)
        payload = content.ascii_stl()
        app.dependency_overrides[get_token_payload] = lambda: {
            "sub": str(owner.id),
            "auth_version": owner.auth_version,
            "scope": "read",
        }
        try:
            response = client.post("/api/v1/artifact-uploads", json=_request(payload))
        finally:
            del app.dependency_overrides[get_token_payload]

        assert response.status_code == 201, response.text
        assert response.json()["size_bytes"] == len(payload)

    @pytest.mark.asyncio
    async def test_revoked_token_cannot_publish_received_chunk(
        self, app, db_session, auth_headers
    ):
        from app.modules.identity import auth

        payload = content.ascii_stl()
        token = auth_headers["Authorization"].removeprefix("Bearer ")
        claims = auth.verify_access_token(token)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            created = await client.post(
                "/api/v1/artifact-uploads", json=_request(payload), headers=auth_headers
            )
            upload_id = created.json()["id"]

            async def body():
                from app.db.models import User

                user = db_session.get(User, int(claims["sub"]))
                auth.invalidate_user_sessions(db_session, user)
                db_session.commit()
                yield payload

            response = await client.put(
                f"/api/v1/artifact-uploads/{upload_id}/chunks/0",
                params={
                    "offset": 0,
                    "length": len(payload),
                    "sha256": hashlib.sha256(payload).hexdigest(),
                },
                headers=auth_headers,
                content=body(),
            )

        assert response.status_code == 401, response.text
        assert response.json()["detail"] == "not_authenticated"
        db_session.expire_all()
        assert db_session.get(ArtifactUploadSession, upload_id).received_bytes == 0
        assert (
            db_session.exec(
                select(ArtifactUploadPart).where(
                    ArtifactUploadPart.session_id == upload_id
                )
            ).all()
            == []
        )
