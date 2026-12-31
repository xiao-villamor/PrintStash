"""S3 storage safety reactions are deterministic without opening a socket.

These tests exercise the provider-specific evidence checks with a tiny client
that models S3 responses. The real wire protocol remains covered by the
contract tier.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Callable, Generator, Iterator

import botocore.exceptions
import pytest

import app.modules.storage.storage_backend.s3 as storage_s3
from app.modules.storage.storage_backend.contracts import (
    NativeMultipartHandle,
    NativeMultipartPart,
    ObjectIdentity,
    StagedRemoteObject,
    StorageCapabilities,
    StorageCollisionError,
    StorageConfigurationError,
    StorageTier,
)
from app.modules.storage.storage_backend.s3 import S3StorageBackend


class _MemoryS3Client:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str, str]] = {}
        self.deleted: list[dict[str, str]] = []

    def head_object(self, **kwargs: str) -> dict[str, object]:
        key = kwargs["Key"]
        payload, etag, version_id = self.objects[key]
        requested_version = kwargs.get("VersionId")
        if requested_version is not None and requested_version != version_id:
            import botocore.exceptions

            raise botocore.exceptions.ClientError(
                {"Error": {"Code": "NoSuchVersion"}}, "HeadObject"
            )
        return {
            "ContentLength": len(payload),
            "ETag": etag,
            "VersionId": version_id,
            "Metadata": {"printstash-create-token": "token"},
        }

    def get_object(self, **kwargs: str) -> dict[str, BytesIO]:
        payload, _etag, _version_id = self.objects[kwargs["Key"]]
        return {"Body": BytesIO(payload)}

    def delete_object(self, **kwargs: str) -> None:
        self.deleted.append(kwargs)


def _bare_s3_backend(client: _MemoryS3Client) -> S3StorageBackend:
    backend = object.__new__(S3StorageBackend)
    backend._client = client  # type: ignore[attr-defined]
    backend._bucket = "vault"  # type: ignore[attr-defined]
    return backend


MIB = 1024 * 1024


class TestPartRanges:
    def test_covers_a_small_object_in_one_part(self) -> None:
        assert storage_s3._part_ranges(100, 8 * MIB) == [(0, 99)]

    def test_covers_an_exact_multiple_without_an_empty_tail(self) -> None:
        assert storage_s3._part_ranges(16 * MIB, 8 * MIB) == [
            (0, 8 * MIB - 1),
            (8 * MIB, 16 * MIB - 1),
        ]

    def test_never_uses_parts_below_the_s3_minimum(self) -> None:
        ranges = storage_s3._part_ranges(12 * MIB, MIB)

        assert ranges[0] == (0, 5 * MIB - 1)

    def test_grows_parts_to_stay_within_ten_thousand(self) -> None:
        size = 100 * 1024 * MIB

        assert len(storage_s3._part_ranges(size, 8 * MIB)) <= 10_000

    def test_refuses_an_object_beyond_the_multipart_limit(self) -> None:
        with pytest.raises(ValueError, match="s3_object_too_large"):
            storage_s3._part_ranges(10_000 * 5 * 1024 * MIB + 1, 8 * MIB)


class TestS3Reclaim:
    def test_reclaims_a_matching_unversioned_object(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = _MemoryS3Client()
        payload = b"remote payload"
        client.objects["vault-data/blob.bin"] = (payload, '"etag"', "")
        backend = _bare_s3_backend(client)
        monkeypatch.setattr(backend, "stream_chunks", lambda _key: iter([payload]))

        assert (
            backend.reclaim_unverified(
                "vault-data/blob.bin",
                expected_size=len(payload),
                expected_etag='"etag"',
                expected_sha256=hashlib.sha256(payload).hexdigest(),
            )
            is True
        )
        assert client.deleted == [{"Bucket": "vault", "Key": "vault-data/blob.bin"}]

    def test_preserves_unversioned_object_with_wrong_digest(self) -> None:
        client = _MemoryS3Client()
        payload = b"remote payload"
        key = "vault-data/blob.bin"
        client.objects[key] = (payload, '"etag"', "")

        assert (
            _bare_s3_backend(client).reclaim_unverified(
                key,
                expected_size=len(payload),
                expected_etag='"etag"',
                expected_sha256="0" * 64,
            )
            is False
        )
        assert client.deleted == []

    def test_reclaims_the_named_version(self) -> None:
        client = _MemoryS3Client()
        key = "vault-data/versioned.bin"
        client.objects[key] = (b"versioned", '"etag"', "v1")

        assert (
            _bare_s3_backend(client).reclaim_unverified(
                key,
                expected_size=9,
                expected_etag='"etag"',
                expected_version_id="v1",
            )
            is True
        )
        assert client.deleted == [{"Bucket": "vault", "Key": key, "VersionId": "v1"}]

    def test_treats_a_missing_named_version_as_reclaimed(self) -> None:
        client = _MemoryS3Client()
        key = "vault-data/versioned.bin"
        client.objects[key] = (b"versioned", '"etag"', "v1")

        assert (
            _bare_s3_backend(client).reclaim_unverified(
                key,
                expected_size=9,
                expected_etag='"etag"',
                expected_version_id="old-version",
            )
            is True
        )
        assert client.deleted == []

    def test_rejects_a_key_outside_the_s3_namespace(self) -> None:
        with pytest.raises(StorageCollisionError, match="outside_managed_root"):
            _bare_s3_backend(_MemoryS3Client()).reclaim_unverified(
                "other-prefix/blob.bin", expected_size=0, expected_etag=None
            )


class TestS3Namespace:
    def test_uses_the_configured_normalized_prefix_for_all_keys(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            storage_s3, "settings", type("S", (), {"s3_root": "tenant/vault"})()
        )
        backend = _bare_s3_backend(_MemoryS3Client())

        assert backend._prefix() == "tenant/vault/"
        assert backend.blob_key("model", 1, "part.stl") == (
            "tenant/vault/files/model/v1/part.stl"
        )
        assert backend.namespace_for("tenant/vault/files/model/v1/part.stl") == (
            "vault/tenant/vault/"
        )

    def test_reports_the_managed_namespace_for_a_vault_key(self) -> None:
        backend = _bare_s3_backend(_MemoryS3Client())

        assert (
            backend.namespace_for("vault-data/files/model.stl") == "vault/vault-data/"
        )

    def test_rejects_a_key_before_the_managed_prefix(self) -> None:
        with pytest.raises(StorageCollisionError, match="outside_managed_root"):
            _bare_s3_backend(_MemoryS3Client()).namespace_for(
                "vault-data-old/model.stl"
            )


class TestS3NativeMultipart:
    def test_signs_only_the_scoped_part(self) -> None:
        class _Client:
            def __init__(self) -> None:
                self.calls: list[tuple[str, dict[str, object]]] = []

            def generate_presigned_url(self, operation: str, **kwargs: object) -> str:
                self.calls.append((operation, kwargs))
                return "https://upload.example.test/signed"

        client = _Client()
        backend = _bare_s3_backend(client)  # type: ignore[arg-type]
        backend._capabilities = StorageCapabilities(
            conditional_create=True,
            object_identity=ObjectIdentity.VERSION,
            verified_delete=True,
            conditional_replace=True,
            namespace_ownership=True,
            direct_path=False,
            browser_multipart_upload=True,
            multipart_sha256_checksums=True,
        )
        backend._read_only = False
        handle = NativeMultipartHandle(
            key="vault-data/staging/artifact-uploads/session-1",
            upload_id="native-id",
            ownership_token="token",
        )

        url = backend.sign_native_multipart_part(
            handle,
            part_number=2,
            checksum_sha256="a" * 64,
            expires_seconds=60,
        )

        assert url == "https://upload.example.test/signed"
        operation, kwargs = client.calls[0]
        assert operation == "upload_part"
        assert kwargs["Params"] == {
            "Bucket": "vault",
            "Key": handle.key,
            "UploadId": "native-id",
            "PartNumber": 2,
            "ChecksumSHA256": "qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqo=",
        }

    def test_rejects_a_handle_outside_staging_scope(self) -> None:
        backend = _bare_s3_backend(_MemoryS3Client())
        backend._capabilities = StorageCapabilities(
            True, ObjectIdentity.VERSION, True, True, True, False, True, True
        )
        backend._read_only = False
        handle = NativeMultipartHandle(
            key="vault-data/files/not-staging.stl",
            upload_id="native-id",
            ownership_token="token",
        )

        with pytest.raises(ValueError, match="native_upload_scope_invalid"):
            backend.sign_native_multipart_part(
                handle,
                part_number=1,
                checksum_sha256="a" * 64,
                expires_seconds=60,
            )

    def test_round_trips_native_protocol_with_completion_recovery(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = _NativeCoverageS3Client()
        backend, _client = _memory_s3_backend(monkeypatch, client)
        handle = backend.begin_native_multipart(
            session_id="session-1",
            filename="part.stl",
            media_type="model/stl",
        )
        payloads = (b"abcd", b"efgh")
        client.parts = [
            {
                "PartNumber": number,
                "Size": len(payload),
                "ChecksumSHA256": client.encoded(payload),
                "ETag": f'"part-{number}"',
            }
            for number, payload in enumerate(payloads, start=1)
        ]
        client.completed_payload = b"".join(payloads)

        listed = backend.list_native_multipart_parts(handle)
        receipt = backend.complete_native_multipart(handle, listed)
        monkeypatch.setattr(
            backend, "stream_chunks", lambda _key: iter([client.completed_payload])
        )
        recovered = backend.recover_native_multipart_completion(
            handle,
            expected_size=len(client.completed_payload),
            expected_sha256=hashlib.sha256(client.completed_payload).hexdigest(),
        )
        backend.abort_native_multipart(handle)

        assert listed == [
            NativeMultipartPart(
                number,
                len(payload),
                hashlib.sha256(payload).hexdigest(),
                f'"part-{number}"',
            )
            for number, payload in enumerate(payloads, start=1)
        ]
        assert receipt.size == len(client.completed_payload)
        assert recovered is not None and recovered.token == handle.ownership_token
        assert client.aborted == [handle.upload_id]

    def test_logs_a_completion_probe_that_does_not_answer(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        # "Not recovered" sends the upload back to the user; the log keeps why.
        class Unreachable(_NativeCoverageS3Client):
            def head_object(self, **_kwargs: object) -> dict[str, object]:
                raise ConnectionError("endpoint unreachable")

        backend, _client = _memory_s3_backend(monkeypatch, Unreachable())
        handle = backend.begin_native_multipart(
            session_id="session-1",
            filename="part.stl",
            media_type="model/stl",
        )

        with caplog.at_level(
            "WARNING", logger="app.modules.storage.storage_backend.s3"
        ):
            recovered = backend.recover_native_multipart_completion(
                handle, expected_size=8, expected_sha256=None
            )

        assert recovered is None
        [record] = [
            r
            for r in caplog.records
            if r.name == "app.modules.storage.storage_backend.s3"
        ]
        assert handle.key in record.getMessage()
        assert record.exc_info is not None

    def test_rejects_invalid_native_envelopes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, _client = _memory_s3_backend(monkeypatch, _NativeCoverageS3Client())
        with pytest.raises(ValueError, match="session_invalid"):
            backend.begin_native_multipart(
                session_id="../outside", filename="part.stl", media_type="model/stl"
            )
        with pytest.raises(ValueError, match="checksum_invalid"):
            backend.sign_native_multipart_part(
                NativeMultipartHandle(
                    "vault-data/staging/artifact-uploads/session-1", "upload-1", "token"
                ),
                part_number=1,
                checksum_sha256="invalid",
                expires_seconds=60,
            )


class TestS3ObjectInfo:
    def test_normalizes_an_unquoted_etag(self) -> None:
        class _Client:
            def head_object(self, **_kwargs: str) -> dict[str, object]:
                return {"ContentLength": 4, "ETag": "etag"}

        info = _bare_s3_backend(_Client()).object_info("vault-data/model.stl")  # type: ignore[arg-type]

        assert info is not None
        assert info.size == 4
        assert info.etag == '"etag"'

    def test_reports_a_missing_object_as_none(self) -> None:
        import botocore.exceptions

        class _Client:
            def head_object(self, **_kwargs: str) -> dict[str, object]:
                raise botocore.exceptions.ClientError(
                    {"Error": {"Code": "NoSuchKey"}}, "HeadObject"
                )

        assert _bare_s3_backend(_Client()).object_info("vault-data/missing.stl") is None  # type: ignore[arg-type]


class TestS3CapabilityProbe:
    def test_accepts_conditional_create_when_duplicate_is_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import botocore.exceptions

        class _Client:
            def __init__(self) -> None:
                self.payload = b""

            def put_object(self, **kwargs: object) -> None:
                if self.payload:
                    raise botocore.exceptions.ClientError(
                        {"Error": {"Code": "PreconditionFailed"}}, "PutObject"
                    )
                self.payload = bytes(kwargs["Body"])

            def get_object(self, **_kwargs: object) -> dict[str, BytesIO]:
                return {"Body": BytesIO(self.payload)}

            def delete_object(self, **_kwargs: object) -> None:
                self.payload = b""

        client = _Client()
        backend = _bare_s3_backend(client)  # type: ignore[arg-type]
        monkeypatch.setattr(
            storage_s3, "settings", type("S", (), {"s3_root": "vault-data"})()
        )

        assert backend._probe_conditional_create() is True  # type: ignore[attr-defined]

    def test_rejects_conditional_create_when_duplicate_is_overwritten(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class _Client:
            def __init__(self) -> None:
                self.payload = b""

            def put_object(self, **kwargs: object) -> None:
                body = kwargs["Body"]
                self.payload = bytes(body)

            def get_object(self, **_kwargs: object) -> dict[str, BytesIO]:
                return {"Body": BytesIO(self.payload)}

            def delete_object(self, **_kwargs: object) -> None:
                self.payload = b""

        client = _Client()
        backend = _bare_s3_backend(client)  # type: ignore[arg-type]
        monkeypatch.setattr(
            storage_s3, "settings", type("S", (), {"s3_root": "vault-data"})()
        )

        assert backend._probe_conditional_create() is False  # type: ignore[attr-defined]

    def test_cleans_up_the_exact_probe_version(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import botocore.exceptions

        class _Client:
            def __init__(self) -> None:
                self.payload = b""
                self.deleted: list[dict[str, object]] = []

            def put_object(self, **kwargs: object) -> dict[str, str]:
                if self.payload:
                    raise botocore.exceptions.ClientError(
                        {"Error": {"Code": "PreconditionFailed"}}, "PutObject"
                    )
                self.payload = bytes(kwargs["Body"])
                return {"VersionId": "probe-version"}

            def get_object(self, **_kwargs: object) -> dict[str, BytesIO]:
                return {"Body": BytesIO(self.payload)}

            def delete_object(self, **kwargs: object) -> None:
                self.deleted.append(kwargs)

        client = _Client()
        backend = _bare_s3_backend(client)  # type: ignore[arg-type]
        monkeypatch.setattr(
            storage_s3, "settings", type("S", (), {"s3_root": "vault-data"})()
        )

        backend._probe_conditional_create()  # type: ignore[attr-defined]

        assert len(client.deleted) == 1
        assert client.deleted[0]["Bucket"] == "vault"
        assert str(client.deleted[0]["Key"]).startswith("vault-data/.printstash-probe/")
        assert client.deleted[0]["VersionId"] == "probe-version"

    def test_records_a_versioning_probe_failure_as_guarded(self) -> None:
        class _Client:
            def get_bucket_versioning(self, **_kwargs: str) -> dict[str, object]:
                raise OSError("versioning endpoint unavailable")

        backend = _bare_s3_backend(_Client())  # type: ignore[arg-type]

        backend._probe_capabilities()  # type: ignore[attr-defined]

        assert backend.capabilities.tier is StorageTier.GUARDED
        assert backend.probe_diagnostics == {
            "probed": True,
            "bucket_versioning": "unknown",
            "versioning_error": "OSError",
            "conditional_create": True,
            "browser_multipart_upload": False,
            "server_side_copy": False,
        }


class _CoverageMemoryS3Pager:
    def __init__(self, objects: dict[str, tuple[bytes, dict[str, str], str]]) -> None:
        self.objects = objects

    def paginate(self, **_kwargs: object) -> Iterator[dict[str, object]]:
        yield {
            "Contents": [
                {"Key": key, "Size": len(payload)}
                for key, (payload, _metadata, _etag) in self.objects.items()
            ]
        }


class _CoverageMemoryS3Client:
    def __init__(self, *, versioned: bool = True) -> None:
        self.versioned = versioned
        self.objects: dict[str, tuple[bytes, dict[str, str], str]] = {}
        self.deleted: list[dict[str, object]] = []

    def head_bucket(self, **_kwargs: object) -> dict[str, object]:
        return {}

    def get_bucket_versioning(self, **_kwargs: object) -> dict[str, str]:
        return {"Status": "Enabled" if self.versioned else "Suspended"}

    def put_object(self, **kwargs: object) -> dict[str, str]:
        import botocore.exceptions

        key = str(kwargs["Key"])
        if kwargs.get("IfNoneMatch") == "*" and key in self.objects:
            raise botocore.exceptions.ClientError(
                {"Error": {"Code": "PreconditionFailed"}}, "PutObject"
            )
        if kwargs.get("IfMatch") is not None:
            current_etag = self.objects[key][2]
            if kwargs["IfMatch"] != current_etag:
                raise botocore.exceptions.ClientError(
                    {"Error": {"Code": "PreconditionFailed"}}, "PutObject"
                )
        body = kwargs["Body"]
        payload = body.read() if hasattr(body, "read") else bytes(body)  # type: ignore[arg-type]
        metadata = dict(kwargs.get("Metadata", {}))  # type: ignore[arg-type]
        etag = f'"etag-{len(self.objects) + 1}"'
        self.objects[key] = (payload, metadata, etag)
        response = {"ETag": etag}
        if self.versioned:
            response["VersionId"] = f"v{len(self.objects)}"
        return response

    def head_object(self, **kwargs: object) -> dict[str, object]:
        import botocore.exceptions

        key = str(kwargs["Key"])
        if key not in self.objects:
            raise botocore.exceptions.ClientError(
                {"Error": {"Code": "NoSuchKey"}}, "HeadObject"
            )
        payload, metadata, etag = self.objects[key]
        return {
            "ContentLength": len(payload),
            "Metadata": metadata,
            "ETag": etag,
            "VersionId": "v1" if self.versioned else None,
        }

    def get_object(self, **kwargs: object) -> dict[str, BytesIO]:
        return {"Body": BytesIO(self.objects[str(kwargs["Key"])][0])}

    def delete_object(self, **kwargs: object) -> None:
        self.deleted.append(kwargs)
        self.objects.pop(str(kwargs["Key"]), None)

    def get_bucket_lifecycle_configuration(
        self, **_kwargs: object
    ) -> dict[str, object]:
        return {"Rules": []}

    def get_paginator(self, _name: str) -> _CoverageMemoryS3Pager:
        return _CoverageMemoryS3Pager(self.objects)

    def generate_presigned_url(self, *_args: object, **_kwargs: object) -> str:
        return "https://example.test/download"


class _NativeCoverageS3Client(_CoverageMemoryS3Client):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[dict[str, object]] = []
        self.completed_payload = b""
        self.multipart_metadata: dict[str, str] = {}
        self.aborted: list[str] = []

    @staticmethod
    def encoded(payload: bytes) -> str:
        import base64

        return base64.b64encode(hashlib.sha256(payload).digest()).decode()

    def create_multipart_upload(self, **kwargs: object) -> dict[str, str]:
        self.multipart_metadata = dict(kwargs.get("Metadata", {}))  # type: ignore[arg-type]
        return {"UploadId": "upload-1"}

    def list_parts(self, **kwargs: object) -> dict[str, object]:
        marker = kwargs.get("PartNumberMarker")
        if marker is None and len(self.parts) > 1:
            return {
                "Parts": self.parts[:1],
                "IsTruncated": True,
                "NextPartNumberMarker": 1,
            }
        return {"Parts": self.parts[1:] if marker is not None else self.parts}

    def complete_multipart_upload(self, **kwargs: object) -> dict[str, str]:
        key = str(kwargs["Key"])
        self.objects[key] = (
            self.completed_payload,
            self.multipart_metadata,
            '"completed"',
        )
        return {"ETag": '"completed"', "VersionId": "native-v1"}

    def abort_multipart_upload(self, **kwargs: object) -> None:
        self.aborted.append(str(kwargs["UploadId"]))


def _memory_s3_backend(
    monkeypatch: pytest.MonkeyPatch,
    client: _CoverageMemoryS3Client | None = None,
) -> tuple[S3StorageBackend, _CoverageMemoryS3Client]:

    client = client or _CoverageMemoryS3Client()
    settings = type(
        "S3Settings",
        (),
        {
            "s3_bucket": "vault",
            "s3_region": "us-east-1",
            "s3_access_key": "access",
            "s3_secret_key": "secret",
            "s3_endpoint_url": "https://s3.example.test",
            "s3_root": "vault-data",
            "s3_addressing_style": "auto",
            "storage_provider": "s3",
            "storage_provider_error": "",
            "s3_multipart_threshold_mb": 10,
            "s3_presigned_url_expire_seconds": 60,
        },
    )()
    monkeypatch.setattr(storage_s3, "settings", settings)
    monkeypatch.setattr("boto3.client", lambda **_kwargs: client)
    return S3StorageBackend(check_bucket=False), client


class TestS3ClientConfiguration:
    def test_uses_the_configured_addressing_style(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured: dict[str, object] = {}
        fake = _CoverageMemoryS3Client()
        configured = type(
            "S3Settings",
            (),
            {
                "s3_bucket": "vault",
                "s3_region": "us-east-1",
                "s3_access_key": "access",
                "s3_secret_key": "secret",
                "s3_endpoint_url": "https://minio.example.test",
                "s3_root": "vault-data",
                "s3_addressing_style": "virtual",
                "storage_provider": "s3_self_hosted",
                "storage_provider_error": "",
            },
        )()
        monkeypatch.setattr(storage_s3, "settings", configured)

        def client(**kwargs: object):
            captured.update(kwargs)
            return fake

        monkeypatch.setattr("boto3.client", client)

        S3StorageBackend(check_bucket=False)

        assert captured["region_name"] == "us-east-1"
        assert captured["config"].s3["addressing_style"] == "virtual"


class TestBrowserDownload:
    def test_falls_back_when_cors_policy_is_unreadable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, client = _memory_s3_backend(monkeypatch)

        def unavailable(**_kwargs: object):
            raise PermissionError("get-bucket-cors denied")

        monkeypatch.setattr(client, "get_bucket_cors", unavailable, raising=False)

        result = backend.browser_download(
            "vault-data/part.stl",
            "part.stl",
            "application/sla",
            origin="https://app.test",
        )

        assert result is None

    def test_refuses_a_later_permissive_cors_rule(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, client = _memory_s3_backend(monkeypatch)
        blocked = {
            "AllowedMethods": ["GET"],
            "AllowedOrigins": ["https://app.test"],
            "AllowedHeaders": ["*"],
        }
        policy = {
            "CORSRules": [
                blocked,
                {**blocked, "ExposeHeaders": ["Content-Disposition"]},
            ]
        }
        monkeypatch.setattr(
            client, "get_bucket_cors", lambda **_kwargs: policy, raising=False
        )

        result = backend.browser_download(
            "vault-data/part.stl",
            "part.stl",
            "application/sla",
            origin="https://app.test",
        )

        assert result is None

    def test_falls_back_when_the_signer_fails(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        backend, client = _memory_s3_backend(monkeypatch)
        backend.write_bytes(b"payload", "vault-data/part.stl")

        def unavailable(*_args: object, **_kwargs: object):
            raise RuntimeError("sensitive-signed-query")

        monkeypatch.setattr(client, "generate_presigned_url", unavailable)

        result = backend.browser_download(
            "vault-data/part.stl", "part.stl", "application/sla"
        )

        assert result is None
        assert "sensitive-signed-query" not in caplog.text


class TestStreamRange:
    def test_closes_an_unstarted_body(self):
        body = BytesIO(b"payload")
        result = storage_s3._RangeBody(body, 7)

        result.close()

        assert body.closed is True

    def test_rejects_a_truncated_body(self):
        from app.core.errors import OperationError

        body = BytesIO(b"short")
        result = storage_s3._RangeBody(body, 10)

        with pytest.raises(OperationError, match="storage_range_truncated"):
            b"".join(result)

        assert body.closed is True


class TestS3CompatibilityCoverage:
    def test_derives_all_object_keys(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend, _client = _memory_s3_backend(monkeypatch)

        assert backend.provider_id == "s3"
        assert backend.direct_path("vault-data/file") is None
        assert (
            backend.blob_key("model", 2, "part.stl")
            == "vault-data/files/model/v2/part.stl"
        )
        assert backend.thumbnail_key(1) == "vault-data/thumbs/1.webp"
        assert backend.source_cover_key(2) == "vault-data/source-covers/2.webp"
        assert (
            backend.model_cover_key(2, "chosen.webp")
            == "vault-data/model-covers/2/chosen.webp"
        )
        assert (
            backend.capture_upload_slot_key("slot") == "vault-data/capture-slots/slot"
        )
        assert backend.legacy_thumbnail_key(3) == "vault-data/thumbs/3.png"
        assert backend.stl_cache_key("a" * 64) == f"vault-data/stl-cache/{'a' * 64}.stl"
        assert (
            backend.collection_image_key(4, "hero.webp")
            == "vault-data/collection-images/4/hero.webp"
        )
        assert (
            backend.document_file_key(5, "manual.pdf")
            == "vault-data/documents/5/manual.pdf"
        )
        assert (
            backend.document_image_key(6, "figure.webp")
            == "vault-data/document-images/6/figure.webp"
        )
        assert (
            backend.multipart_model_cover_key(7, "cover.webp")
            == "vault-data/multipart-covers/7/cover.webp"
        )
        assert (
            backend.print_photo_key(8, "photo.jpg")
            == "vault-data/print-photos/8/photo.jpg"
        )
        assert (
            backend.revision_project_key(9, "plate.3mf")
            == "vault-data/revision-projects/9/plate.3mf"
        )

    def test_publishes_a_source_that_only_reads(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, client = _memory_s3_backend(monkeypatch)
        key = "vault-data/files/model/v1/part.stl"

        class ReadOnlySource:
            def __init__(self) -> None:
                self._body = BytesIO(b"payload")

            def read(self, size: int = -1, /) -> bytes:
                return self._body.read(size)

        receipt = backend.create_stream(ReadOnlySource(), key)

        assert receipt.size == 7
        assert client.objects[key][0] == b"payload"

    def test_round_trips_objects(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend, client = _memory_s3_backend(monkeypatch)
        key = "vault-data/files/model/v1/part.stl"
        receipt = backend.create_bytes(b"payload", key)

        assert receipt.size == 7
        assert backend.read_bytes(key) == b"payload"
        assert list(backend.stream_chunks(key, chunk_size=3)) == [b"pay", b"loa", b"d"]
        destination = Path("/tmp") / f"printstash-s3-copy-{receipt.token}"
        try:
            assert backend.download_to_path(key, destination) == destination
            assert destination.read_bytes() == b"payload"
        finally:
            destination.unlink(missing_ok=True)
        assert backend.list_keys() == [key]
        assert list(backend.walk_keys()) == [key]
        assert backend.usage() == {
            "backend": "s3",
            "bucket": "vault",
            "prefix": "vault-data/",
            "object_count": 1,
            "total_size_bytes": 7,
        }
        assert client.objects[key][0] == b"payload"

    def test_replaces_versioned_object(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend, client = _memory_s3_backend(monkeypatch)
        key = "vault-data/files/model/v1/part.stl"
        receipt = backend.create_bytes(b"old", key)
        replacement = backend.replace_bytes(b"new", receipt)
        assert replacement.size == 3
        assert backend.creation_matches(replacement)
        assert backend.reclaim_unverified(
            key,
            expected_size=3,
            expected_etag=replacement.etag,
            expected_version_id="v1",
        )
        assert client.deleted[-1]["VersionId"] == "v1"

    def test_adopts_existing_object_after_hash_proof(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, client = _memory_s3_backend(monkeypatch)
        key = "vault-data/capture-slots/pending"
        payload = b"pending"
        client.objects[key] = (
            payload,
            {"printstash-create-token": "operation"},
            '"etag"',
        )
        receipt = backend.adopt_existing(
            key,
            expected_size=len(payload),
            expected_sha256=hashlib.sha256(payload).hexdigest(),
        )
        assert receipt.token == "operation"
        assert backend.creation_matches(receipt)

    def test_reports_health_probe(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend, _client = _memory_s3_backend(
            monkeypatch, _CoverageMemoryS3Client(versioned=False)
        )
        backend.ensure_setup()
        assert backend.probe_diagnostics["bucket_versioning"] == "suspended"
        assert backend.health_probe()["ok"] is True
        assert backend.capabilities.object_identity.value == "etag"

    def test_marks_an_overwriting_provider_read_only(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class UnsafeClient(_CoverageMemoryS3Client):
            def put_object(self, **kwargs: object) -> dict[str, str]:
                key = str(kwargs["Key"])
                body = kwargs["Body"]
                payload = body.read() if hasattr(body, "read") else bytes(body)  # type: ignore[arg-type]
                self.objects[key] = (payload, {}, '"unsafe"')
                return {"ETag": '"unsafe"'}

        backend, _client = _memory_s3_backend(monkeypatch, UnsafeClient())
        backend.ensure_setup()

        assert backend._read_only is True
        assert backend.probe_diagnostics["read_only"] is True

    def test_requires_a_bucket_setting_before_constructing_s3(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, _client = _memory_s3_backend(monkeypatch)

        storage_s3.settings.s3_bucket = ""
        with pytest.raises(RuntimeError, match="VAULT_S3_BUCKET"):
            S3StorageBackend(check_bucket=False)

    def test_rejects_unconfigured_root(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend, _client = _memory_s3_backend(monkeypatch)
        with pytest.raises(StorageCollisionError, match="outside_managed_root"):
            backend.list_keys("other-root/")
        with pytest.raises(RuntimeError, match="unchecked_storage_move_disabled"):
            backend.move("vault-data/a", "vault-data/b")
        with pytest.raises(RuntimeError, match="unchecked_storage_delete_disabled"):
            backend.delete("vault-data/a")

    def test_rejects_duplicate_create(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend, _client = _memory_s3_backend(monkeypatch)
        key = "vault-data/files/model/v1/part.stl"
        backend.create_bytes(b"payload", key)
        with pytest.raises(StorageCollisionError):
            backend.create_bytes(b"replacement", key)
        backend._read_only = True
        with pytest.raises(StorageConfigurationError, match="remote_storage_read_only"):
            backend.create_bytes(b"another", "vault-data/files/model/v2/part.stl")

    def test_uses_the_single_part_fallback_when_multipart_is_unavailable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, _client = _memory_s3_backend(monkeypatch)
        import botocore.exceptions

        def unsupported_multipart(*_args: object, **_kwargs: object) -> dict[str, str]:
            raise botocore.exceptions.ParamValidationError(
                report="multipart unsupported"
            )

        monkeypatch.setattr(backend, "_multipart_create", unsupported_multipart)

        storage_s3.settings.s3_multipart_threshold_mb = 0
        receipt = backend.create_bytes(b"payload", "vault-data/files/large.bin")
        assert receipt.size == 7

    def test_rejects_a_stale_s3_replacement_proof(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, client = _memory_s3_backend(monkeypatch)
        key = "vault-data/files/model/v1/part.stl"
        receipt = backend.create_bytes(b"old", key)
        client.objects[key] = (b"other", {}, '"different"')

        with pytest.raises(StorageCollisionError):
            backend.replace_bytes(b"new", receipt)

    def test_reports_missing_lifecycle_configuration(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, client = _memory_s3_backend(monkeypatch)
        import botocore.exceptions

        def missing_lifecycle(**_kwargs: object) -> dict[str, object]:
            raise botocore.exceptions.ClientError(
                {"Error": {"Code": "NoSuchLifecycleConfiguration"}},
                "GetBucketLifecycleConfiguration",
            )

        monkeypatch.setattr(
            client, "get_bucket_lifecycle_configuration", missing_lifecycle
        )
        assert backend.destructive_lifecycle_findings() == []

        def unavailable_bucket(**_kwargs: object) -> dict[str, object]:
            raise OSError("endpoint unavailable")

        monkeypatch.setattr(client, "head_bucket", unavailable_bucket)
        assert backend.health_probe()["ok"] is False

    def test_rejects_invalid_s3_root(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend, _client = _memory_s3_backend(monkeypatch)
        with pytest.raises(StorageConfigurationError, match="s3_root_invalid"):
            backend._normalized_root("../unsafe")
        with pytest.raises(FileNotFoundError):
            backend.adopt_existing(
                "vault-data/missing", expected_size=0, expected_sha256="0" * 64
            )

    def test_rejects_s3_reclaim_when_version_evidence_disagrees(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, client = _memory_s3_backend(monkeypatch)
        key = "vault-data/versioned"
        client.objects[key] = (b"payload", {"printstash-create-token": "token"}, "etag")

        assert (
            backend.reclaim_unverified(
                key, expected_size=999, expected_etag='"etag"', expected_version_id="v1"
            )
            is False
        )
        assert (
            backend.reclaim_unverified(
                key, expected_size=7, expected_etag='"other"', expected_version_id="v1"
            )
            is False
        )

        import botocore.exceptions

        def access_denied(**_kwargs: object) -> dict[str, object]:
            raise botocore.exceptions.ClientError(
                {"Error": {"Code": "AccessDenied"}}, "HeadObject"
            )

        monkeypatch.setattr(client, "head_object", access_denied)
        with pytest.raises(botocore.exceptions.ClientError):
            backend.reclaim_unverified(
                key, expected_size=7, expected_etag=None, expected_version_id="v1"
            )

    def test_rejects_s3_reclaim_when_unversioned_evidence_disagrees(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, client = _memory_s3_backend(monkeypatch)
        key = "vault-data/unversioned"
        client.objects[key] = (b"payload", {}, "etag")

        assert (
            backend.reclaim_unverified(key, expected_size=999, expected_etag=None)
            is False
        )
        assert (
            backend.reclaim_unverified(key, expected_size=7, expected_etag='"other"')
            is False
        )
        assert (
            backend.reclaim_unverified(
                key, expected_size=7, expected_etag='"etag"', expected_sha256="0" * 64
            )
            is False
        )
        assert (
            backend.reclaim_unverified(key, expected_size=7, expected_etag='"etag"')
            is True
        )

    def test_handles_missing_s3_lifecycle(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, client = _memory_s3_backend(monkeypatch)
        import botocore.exceptions

        def denied_lifecycle(**_kwargs: object) -> dict[str, object]:
            raise botocore.exceptions.ClientError(
                {"Error": {"Code": "AccessDenied"}},
                "GetBucketLifecycleConfiguration",
            )

        monkeypatch.setattr(
            client, "get_bucket_lifecycle_configuration", denied_lifecycle
        )
        assert backend.destructive_lifecycle_findings() == []

        monkeypatch.setattr(
            client,
            "get_bucket_lifecycle_configuration",
            lambda **_kwargs: {
                "Rules": [
                    {"Status": "Disabled", "Expiration": {"Days": 1}},
                    {"Status": "Enabled", "Filter": {"Prefix": "other/"}},
                ]
            },
        )
        assert backend.destructive_lifecycle_findings() == []

    def test_runs_s3_write_wrapper(self, monkeypatch: pytest.MonkeyPatch) -> None:
        backend, client = _memory_s3_backend(monkeypatch)
        key = "vault-data/wrapped"
        assert backend.write_bytes(b"payload", key) == 7
        client.objects.pop(key)
        monkeypatch.setattr(backend, "object_info", lambda _key: None)
        with pytest.raises(RuntimeError, match="could not verify destination"):
            backend.write_stream(BytesIO(b"payload"), key)

    def test_aborts_multipart_when_abort_cleanup_also_fails(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import tempfile

        backend, client = _memory_s3_backend(monkeypatch)
        monkeypatch.setattr(
            client,
            "create_multipart_upload",
            lambda **_kwargs: {"UploadId": "upload-3"},
            raising=False,
        )
        monkeypatch.setattr(
            client,
            "upload_part",
            lambda **_kwargs: (_ for _ in ()).throw(OSError("part failed")),
            raising=False,
        )
        monkeypatch.setattr(
            client,
            "abort_multipart_upload",
            lambda **_kwargs: (_ for _ in ()).throw(OSError("abort failed")),
            raising=False,
        )
        with tempfile.SpooledTemporaryFile(max_size=1) as source:
            source.write(b"multipart")
            source.seek(0)
            with pytest.raises(OSError, match="part failed"):
                backend._multipart_create(
                    source, size=9, key="vault-data/large", token="token"
                )

    def test_maps_s3_replace_precondition_failure_to_collision(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, client = _memory_s3_backend(monkeypatch)
        key = "vault-data/replace"
        receipt = backend.create_bytes(b"old", key)
        import botocore.exceptions

        def precondition_failed(**_kwargs: object) -> dict[str, str]:
            raise botocore.exceptions.ClientError(
                {"Error": {"Code": "PreconditionFailed"}}, "PutObject"
            )

        monkeypatch.setattr(backend, "creation_matches", lambda _receipt: True)
        monkeypatch.setattr(client, "put_object", precondition_failed)
        with pytest.raises(StorageCollisionError):
            backend.replace_bytes(b"new", receipt)

    def test_preserves_an_unexpected_s3_replace_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, client = _memory_s3_backend(monkeypatch)
        key = "vault-data/replace"
        receipt = backend.create_bytes(b"old", key)
        import botocore.exceptions

        monkeypatch.setattr(backend, "creation_matches", lambda _receipt: True)
        monkeypatch.setattr(
            client,
            "put_object",
            lambda **_kwargs: (_ for _ in ()).throw(
                botocore.exceptions.ClientError(
                    {"Error": {"Code": "AccessDenied"}}, "PutObject"
                )
            ),
        )
        with pytest.raises(botocore.exceptions.ClientError):
            backend.replace_bytes(b"new", receipt)

    def test_reports_s3_replace_verification_failure(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, _client = _memory_s3_backend(monkeypatch)
        key = "vault-data/replace"
        receipt = backend.create_bytes(b"old", key)
        monkeypatch.setattr(backend, "creation_matches", lambda _receipt: True)
        monkeypatch.setattr(backend, "object_info", lambda _key: None)
        with pytest.raises(RuntimeError, match="replace_verification_failed"):
            backend.replace_bytes(b"new", receipt)

    def test_validates_s3_receipt_namespace(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, client = _memory_s3_backend(monkeypatch)
        key = "vault-data/object"
        receipt = backend.create_bytes(b"data", key)
        assert (
            backend.creation_matches(
                receipt.__class__(**{**receipt.__dict__, "namespace": "other/"})
            )
            is False
        )
        client.objects[key] = (b"data", client.objects[key][1], '"changed"')
        assert backend.creation_matches(receipt) is False

    def test_handles_missing_version_during_s3_rollback(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, client = _memory_s3_backend(monkeypatch)
        key = "vault-data/object"
        receipt = backend.create_bytes(b"data", key)
        import botocore.exceptions

        def missing_version(**_kwargs: object) -> dict[str, object]:
            raise botocore.exceptions.ClientError(
                {"Error": {"Code": "NoSuchVersion"}}, "HeadObject"
            )

        monkeypatch.setattr(client, "head_object", missing_version)
        assert backend.rollback_create(receipt) is True

    def test_keeps_an_unversioned_s3_object_when_identity_is_unavailable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, _client = _memory_s3_backend(
            monkeypatch, _CoverageMemoryS3Client(versioned=False)
        )
        key = "vault-data/object"
        receipt = backend.create_bytes(b"data", key)
        assert receipt.version_id is None
        assert backend.rollback_create(receipt) is False

    def test_probes_s3_destructive_access_with_a_versioned_receipt(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, client = _memory_s3_backend(monkeypatch)
        backend.verify_destructive_access(["vault-data/object"])
        assert client.deleted

    def test_uploads_a_local_file_through_the_s3_create_seam(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        backend, _client = _memory_s3_backend(monkeypatch)
        source = tmp_path / "source.bin"
        source.write_bytes(b"payload")
        backend.upload_file(source, "vault-data/uploaded.bin")
        assert backend.read_bytes("vault-data/uploaded.bin") == b"payload"

    def test_completes_a_multipart_upload(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import tempfile

        backend, client = _memory_s3_backend(monkeypatch)
        parts: list[dict[str, object]] = []

        def create_multipart_upload(**_kwargs: object) -> dict[str, str]:
            return {"UploadId": "upload-1"}

        def upload_part(**kwargs: object) -> dict[str, str]:
            parts.append(kwargs)
            return {"ETag": '"part"'}

        def complete_multipart_upload(**kwargs: object) -> dict[str, str]:
            key = str(kwargs["Key"])
            client.objects[key] = (b"multipart", {}, '"multipart"')
            return {"ETag": '"multipart"'}

        monkeypatch.setattr(
            client, "create_multipart_upload", create_multipart_upload, raising=False
        )
        monkeypatch.setattr(client, "upload_part", upload_part, raising=False)
        monkeypatch.setattr(
            client,
            "complete_multipart_upload",
            complete_multipart_upload,
            raising=False,
        )
        with tempfile.SpooledTemporaryFile(max_size=1) as source:
            source.write(b"multipart")
            source.seek(0)
            result = backend._multipart_create(
                source, size=9, key="vault-data/large", token="token"
            )

        assert result["ETag"] == '"multipart"'
        assert len(parts) == 1

    def test_aborts_a_failed_multipart_upload(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import tempfile

        backend, client = _memory_s3_backend(monkeypatch)
        aborted: list[str] = []

        monkeypatch.setattr(
            client,
            "create_multipart_upload",
            lambda **_kwargs: {"UploadId": "upload-2"},
            raising=False,
        )

        def fail_upload(**_kwargs: object) -> dict[str, str]:
            raise OSError("part failed")

        monkeypatch.setattr(client, "upload_part", fail_upload, raising=False)
        monkeypatch.setattr(
            client,
            "abort_multipart_upload",
            lambda **kwargs: aborted.append(str(kwargs["UploadId"])),
            raising=False,
        )
        with tempfile.SpooledTemporaryFile(max_size=1) as source:
            source.write(b"multipart")
            source.seek(0)
            with pytest.raises(OSError, match="part failed"):
                backend._multipart_create(
                    source, size=9, key="vault-data/large", token="token"
                )

        assert aborted == ["upload-2"]


class _StalledCopyClient(_CoverageMemoryS3Client):
    """A store whose part copies never answer within the read timeout."""

    def __init__(self) -> None:
        super().__init__()
        self.aborted: list[str] = []

    def create_multipart_upload(self, **_kwargs: object) -> dict[str, str]:
        return {"UploadId": "copy-1"}

    def upload_part_copy(self, **_kwargs: object) -> dict[str, object]:
        import botocore.exceptions

        raise botocore.exceptions.ReadTimeoutError(endpoint_url="https://s3.test")

    def abort_multipart_upload(self, **kwargs: object) -> None:
        self.aborted.append(str(kwargs["UploadId"]))


def _copyable(backend: S3StorageBackend) -> StagedRemoteObject:
    """A staged upload in *backend*'s own store, pinned by ETag."""
    return StagedRemoteObject(
        key="vault-data/staging/artifact-uploads/session",
        size=9,
        namespace=f"{backend._bucket}/{backend._prefix()}",
        provider_ref=backend.storage_target.target_ref,
        etag='"etag"',
    )


class TestS3CopyIn:
    """Server-side copy is declined, never attempted, outside proven ground."""

    def test_declines_until_the_store_proved_server_side_copy(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, _client = _memory_s3_backend(monkeypatch)

        assert backend.copy_in(_copyable(backend), "vault-data/files/a.stl") is None

    def test_declines_a_source_in_another_namespace(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, _client = _memory_s3_backend(monkeypatch)
        backend._capabilities = replace(backend.capabilities, server_side_copy=True)
        foreign = replace(_copyable(backend), namespace="other-bucket/vault-data/")

        assert backend.copy_in(foreign, "vault-data/files/a.stl") is None

    def test_declines_a_source_behind_another_provider(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend, _client = _memory_s3_backend(monkeypatch)
        backend._capabilities = replace(backend.capabilities, server_side_copy=True)
        foreign = replace(_copyable(backend), provider_ref="s3:another-endpoint")

        assert backend.copy_in(foreign, "vault-data/files/a.stl") is None

    def test_declines_a_source_it_cannot_pin(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Without an ETag the copy could publish bytes that were never hashed.
        backend, _client = _memory_s3_backend(monkeypatch)
        backend._capabilities = replace(backend.capabilities, server_side_copy=True)
        unpinned = replace(_copyable(backend), etag=None)

        assert backend.copy_in(unpinned, "vault-data/files/a.stl") is None

    def test_falls_back_when_a_part_copy_times_out(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A slow store must cost an upload, never the publication.
        backend, _client = _memory_s3_backend(monkeypatch, _StalledCopyClient())
        backend._capabilities = replace(backend.capabilities, server_side_copy=True)

        assert backend.copy_in(_copyable(backend), "vault-data/files/a.stl") is None

    def test_aborts_the_copy_that_timed_out(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = _StalledCopyClient()
        backend, _client = _memory_s3_backend(monkeypatch, client)
        backend._capabilities = replace(backend.capabilities, server_side_copy=True)

        backend.copy_in(_copyable(backend), "vault-data/files/a.stl")

        assert client.aborted == ["copy-1"]

    def test_declines_an_empty_source(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # A copy range cannot address zero bytes; an upload publishes them.
        backend, _client = _memory_s3_backend(monkeypatch)
        backend._capabilities = replace(backend.capabilities, server_side_copy=True)
        empty = replace(_copyable(backend), size=0)

        assert backend.copy_in(empty, "vault-data/files/a.stl") is None


class TestDownloadLifecycle:
    @pytest.mark.parametrize("collision", [False, True])
    def test_closes_download_response(self, tmp_path, monkeypatch, collision):
        backend, client = _memory_s3_backend(monkeypatch)
        body = BytesIO(b"downloaded")
        monkeypatch.setattr(client, "get_object", lambda **_kwargs: {"Body": body})
        destination = tmp_path / "download.stl"
        if collision:
            destination.write_bytes(b"existing")
            with pytest.raises(StorageCollisionError):
                backend.download_to_path("vault-data/source.stl", destination)
        else:
            backend.download_to_path("vault-data/source.stl", destination)
        assert body.closed is True


class _FailingReadClient(_MemoryS3Client):
    """A store that answers every object read with one prepared failure."""

    def __init__(self, failure: Exception) -> None:
        super().__init__()
        self.failure = failure

    def head_object(self, **_kwargs: str) -> dict[str, object]:
        raise self.failure

    def get_object(self, **_kwargs: str) -> dict[str, BytesIO]:
        raise self.failure


class _ReadTimeoutBody(BytesIO):
    """A body whose connection drops after its first bytes arrived."""

    def read(self, size: int | None = -1) -> bytes:
        if self.tell():
            raise botocore.exceptions.ReadTimeoutError(endpoint_url="https://s3.test")
        return super().read(size)


_READ_KEY = "vault-data/files/part.stl"
_TRANSLATING_READS: dict[str, Callable[[S3StorageBackend], object]] = {
    "stat_size": lambda backend: backend.stat_size(_READ_KEY),
    "stream_chunks": lambda backend: list(backend.stream_chunks(_READ_KEY)),
    "stream_range": lambda backend: backend.stream_range(_READ_KEY, 0, 3),
}
_READS: dict[str, Callable[[S3StorageBackend], object]] = {
    **_TRANSLATING_READS,
    "exists": lambda backend: backend.exists(_READ_KEY),
    "object_info": lambda backend: backend.object_info(_READ_KEY),
    "read_bytes": lambda backend: backend.read_bytes(_READ_KEY),
}


class TestReadFailures:
    """Only a store that says the object is gone may be reported as absence."""

    @pytest.mark.parametrize("code", ["404", "NoSuchKey", "NotFound"])
    @pytest.mark.parametrize("read", _TRANSLATING_READS)
    def test_reports_a_missing_object_as_file_not_found(
        self, read: str, code: str
    ) -> None:
        failure = botocore.exceptions.ClientError({"Error": {"Code": code}}, "Read")
        backend = _bare_s3_backend(_FailingReadClient(failure))

        with pytest.raises(FileNotFoundError) as raised:
            _TRANSLATING_READS[read](backend)

        assert raised.value.args == (_READ_KEY,)
        assert raised.value.__cause__ is failure

    @pytest.mark.parametrize(
        "failure",
        [
            pytest.param(
                botocore.exceptions.ClientError(
                    {
                        "Error": {"Code": "InvalidAccessKeyId"},
                        "ResponseMetadata": {"HTTPStatusCode": 403},
                    },
                    "Read",
                ),
                id="rejected-credentials",
            ),
            pytest.param(
                botocore.exceptions.ClientError({}, "Read"),
                id="response-without-error",
            ),
            pytest.param(
                botocore.exceptions.NoCredentialsError(),
                id="no-response-credentials",
            ),
            pytest.param(
                botocore.exceptions.EndpointConnectionError(
                    endpoint_url="https://s3.test"
                ),
                id="no-response-transport",
            ),
        ],
    )
    @pytest.mark.parametrize("read", _READS)
    def test_preserves_a_failure_that_is_not_absence(
        self, read: str, failure: Exception
    ) -> None:
        backend = _bare_s3_backend(_FailingReadClient(failure))

        with pytest.raises(type(failure)) as raised:
            _READS[read](backend)

        assert raised.value is failure


class TestReadLifecycle:
    @staticmethod
    def _backend(
        monkeypatch: pytest.MonkeyPatch, body: BytesIO, **headers: object
    ) -> S3StorageBackend:
        backend, client = _memory_s3_backend(monkeypatch)
        monkeypatch.setattr(
            client, "get_object", lambda **_kwargs: {"Body": body, **headers}
        )
        return backend

    def test_releases_a_fully_streamed_body(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        body = BytesIO(b"payload")

        chunks = list(
            self._backend(monkeypatch, body).stream_chunks(_READ_KEY, chunk_size=4)
        )

        assert chunks == [b"payl", b"oad"]
        assert body.closed is True

    def test_releases_a_body_the_consumer_abandons(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        body = BytesIO(b"payload")
        stream = self._backend(monkeypatch, body).stream_chunks(_READ_KEY, chunk_size=4)

        assert next(stream) == b"payl"
        assert isinstance(stream, Generator)
        stream.close()

        assert body.closed is True

    def test_releases_a_body_whose_connection_drops(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        body = _ReadTimeoutBody(b"payload")
        stream = self._backend(monkeypatch, body).stream_chunks(_READ_KEY, chunk_size=4)

        with pytest.raises(botocore.exceptions.ReadTimeoutError):
            list(stream)

        assert body.closed is True

    def test_streams_exactly_the_requested_range(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        body = BytesIO(b"yloa")
        backend = self._backend(
            monkeypatch, body, ContentRange="bytes 2-5/7", ContentLength=4
        )

        assert b"".join(backend.stream_range(_READ_KEY, 2, 5)) == b"yloa"
        assert body.closed is True

    def test_releases_the_body_of_a_range_the_store_ignored(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.core.errors import OperationError

        body = BytesIO(b"payload")
        backend = self._backend(monkeypatch, body, ContentLength=7)

        with pytest.raises(OperationError, match="storage_range_mismatch"):
            backend.stream_range(_READ_KEY, 2, 5)

        assert body.closed is True
