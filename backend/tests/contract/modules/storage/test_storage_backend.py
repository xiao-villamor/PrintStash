"""S3StorageBackend exercised against a real object store (SeaweedFS).

The unit tests cover our reaction to an S3 client that misbehaves on cue. What
they cannot cover is the protocol: conditional writes, version ids, ETag
semantics and the exact shape of a `ClientError` are properties of the store, and
a stub that returns what we expect proves only that we expect it.

The endpoint is a SeaweedFS container started for the run — the only path, so
this file runs everywhere or the session stops saying why. See
``tests/containers.py``.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import tempfile
import tracemalloc
import uuid
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Callable, Iterator

import boto3
import botocore.exceptions
import pytest
from PIL import Image
from sqlmodel import Session

from app.core.config import _overlay, settings
from app.db.models import LibrarySourceKind, StorageConnection
from app.modules.media.thumbnail_publication import point_at, publish_thumbnail
from app.modules.sources.library_source import source_from_connection
from app.modules.storage.storage_backend import s3 as s3_module
from app.modules.storage.storage_backend.contracts import (
    NativeMultipartPart,
    StagedRemoteObject,
    StorageCollisionError,
    StorageConfigurationError,
)
from app.modules.storage.storage_backend.s3 import S3StorageBackend
from tests.containers import S3_ACCESS_KEY, S3_SECRET_KEY, s3_endpoint
from tests.factories import build_file, build_model

# The `s3` marker is what tells conftest.py this file needs a real endpoint, so
# the prerequisite is stated once for every resource-gated file rather than
# re-implemented per file.
pytestmark = pytest.mark.s3


@pytest.fixture
def s3_backend() -> Iterator[S3StorageBackend]:
    bucket = f"printstash-test-{uuid.uuid4().hex[:12]}"
    test_client = boto3.client(
        "s3",
        endpoint_url=s3_endpoint(),
        region_name="us-east-1",
        aws_access_key_id=S3_ACCESS_KEY,
        aws_secret_access_key=S3_SECRET_KEY,
    )
    # Bucket administration belongs to test infrastructure. Production setup
    # only verifies the operator-provisioned namespace.
    test_client.create_bucket(Bucket=bucket)
    _overlay.update(
        {
            "s3_bucket": bucket,
            "s3_endpoint_url": s3_endpoint(),
            "s3_region": "us-east-1",
            "s3_access_key": S3_ACCESS_KEY,
            "s3_secret_key": S3_SECRET_KEY,
        }
    )
    backend = S3StorageBackend()
    try:
        yield backend
    finally:
        for key in backend.list_keys():
            backend._client.delete_object(Bucket=bucket, Key=key)
        for field in (
            "s3_bucket",
            "s3_endpoint_url",
            "s3_region",
            "s3_access_key",
            "s3_secret_key",
        ):
            _overlay.pop(field, None)


@pytest.fixture
def versioned_s3_backend(s3_backend: S3StorageBackend) -> S3StorageBackend:
    """The same backend against a bucket with object versioning enabled.

    This is the configuration PrintStash's delete path actually supports, and the
    distinction is load-bearing rather than incidental. `rollback_create` refuses
    to delete an object it cannot name by immutable version id, so on a bucket
    without versioning *every* rollback fails closed — which means
    `verify_destructive_access` raises and no purge can run at all. Both halves are
    real deployments, so both are tested: this fixture for the supported one, and
    `TestUnversionedBucket` for what an operator hits without it.
    """
    s3_backend._client.put_bucket_versioning(
        Bucket=s3_backend._bucket,
        VersioningConfiguration={"Status": "Enabled"},
    )
    return s3_backend


class TestCaptureUploadSlotKey:
    def test_capture_upload_slot_key_uses_s3_prefix(self, s3_backend: S3StorageBackend):
        assert s3_backend.capture_upload_slot_key("slot-1").endswith(
            "capture-slots/slot-1"
        )


class TestNativeMultipartCompatibility:
    def test_advertises_native_mode_only_after_checksum_probe(
        self, s3_backend: S3StorageBackend
    ) -> None:
        s3_backend._probe_capabilities()

        assert (s3_backend.native_multipart_capability is not None) is bool(
            s3_backend.probe_diagnostics["browser_multipart_upload"]
        )

    def test_round_trips_native_parts_when_supported(
        self, s3_backend: S3StorageBackend
    ) -> None:
        s3_backend._probe_capabilities()
        capability = s3_backend.native_multipart_capability
        if capability is None:
            assert s3_backend.probe_diagnostics["browser_multipart_upload"] is False
            return
        assert capability is not None
        payloads = [b"a" * (5 * 1024 * 1024), b"last native part"]
        handle = s3_backend.begin_native_multipart(
            session_id=uuid.uuid4().hex,
            filename="artifact.stl",
            media_type="model/stl",
        )
        expected: list[NativeMultipartPart] = []
        for part_number, payload in enumerate(payloads, start=1):
            checksum = hashlib.sha256(payload).hexdigest()
            uploaded = s3_backend._client.upload_part(
                Bucket=s3_backend._bucket,
                Key=handle.key,
                UploadId=handle.upload_id,
                PartNumber=part_number,
                Body=payload,
                ChecksumSHA256=base64.b64encode(bytes.fromhex(checksum)).decode(),
            )
            expected.append(
                NativeMultipartPart(
                    part_number=part_number,
                    size_bytes=len(payload),
                    checksum_sha256=checksum,
                    etag=str(uploaded["ETag"]),
                )
            )

        listed = s3_backend.list_native_multipart_parts(handle)
        receipt = s3_backend.complete_native_multipart(handle, listed)

        assert listed == expected
        assert receipt.size == sum(map(len, payloads))
        assert s3_backend.read_bytes(receipt.key) == b"".join(payloads)

    def test_aborts_the_exact_native_operation(
        self, s3_backend: S3StorageBackend
    ) -> None:
        s3_backend._probe_capabilities()
        if s3_backend.native_multipart_capability is None:
            assert s3_backend.probe_diagnostics["browser_multipart_upload"] is False
            return
        handle = s3_backend.begin_native_multipart(
            session_id=uuid.uuid4().hex,
            filename="artifact.stl",
            media_type="model/stl",
        )

        s3_backend.abort_native_multipart(handle)

        with pytest.raises(botocore.exceptions.ClientError):
            s3_backend._client.list_parts(
                Bucket=s3_backend._bucket,
                Key=handle.key,
                UploadId=handle.upload_id,
            )


class TestExists:
    def test_exists_false_on_missing_key(self, s3_backend: S3StorageBackend):
        assert not s3_backend.exists("vault-data/models/never-written.txt")

    def test_exists_raises_on_non_404_client_error(self, s3_backend: S3StorageBackend):
        """A credential/permission failure must surface, not be swallowed as 'missing'."""
        import botocore.exceptions

        original_head_object = s3_backend._client.head_object

        def _forbidden(**kwargs: object) -> object:
            raise botocore.exceptions.ClientError(
                {"Error": {"Code": "403", "Message": "Forbidden"}}, "HeadObject"
            )

        s3_backend._client.head_object = _forbidden
        try:
            with pytest.raises(botocore.exceptions.ClientError):
                s3_backend.exists("vault-data/models/anything.txt")
        finally:
            s3_backend._client.head_object = original_head_object


class TestProductionS3LibrarySource:
    def test_real_s3_compatible_object_is_materializable(
        self, s3_backend: S3StorageBackend
    ) -> None:
        key = "library-source/models/contract.gcode"
        payload = b"G1 X10 Y10\n"
        s3_backend._client.put_object(Bucket=s3_backend._bucket, Key=key, Body=payload)
        source = source_from_connection(
            StorageConnection(
                id=1,
                name="Production S3",
                kind=LibrarySourceKind.S3,
                config_json=json.dumps(
                    {
                        "bucket": s3_backend._bucket,
                        "root": "library-source",
                        "endpoint_url": s3_endpoint(),
                        "region": "us-east-1",
                        "addressing_style": "path",
                    }
                ),
                secret_json=json.dumps(
                    {"access_key": S3_ACCESS_KEY, "secret_key": S3_SECRET_KEY}
                ),
            )
        )

        page = source.list_page("models", cursor=None, limit=1000)

        assert [entry.key for entry in page.entries] == ["models/contract.gcode"]
        assert page.complete is True
        with source.materialize("models/contract.gcode") as content:
            assert content.path.read_bytes() == payload


class TestWriteStream:
    def test_write_stream_above_multipart_threshold_round_trips(
        self, s3_backend: S3StorageBackend, tmp_path: Path
    ):
        # Force the multipart path (default threshold is 50MB) with a small payload.
        _overlay["s3_multipart_threshold_mb"] = 1
        try:
            payload = os.urandom(2 * 1024 * 1024)
            src = tmp_path / "big.bin"
            src.write_bytes(payload)
            key = "vault-data/models/multipart.bin"

            with src.open("rb") as f:
                size = s3_backend.write_stream(f, key)

            assert size == len(payload)
            assert s3_backend.stat_size(key) == len(payload)
            assert s3_backend.read_bytes(key) == payload
        finally:
            _overlay.pop("s3_multipart_threshold_mb", None)

    def test_round_trips_bytes(self, s3_backend: S3StorageBackend):
        key = "vault-data/models/round-trip.txt"
        assert not s3_backend.exists(key)

        s3_backend.write_bytes(b"hello s3", key)

        assert s3_backend.exists(key)
        assert s3_backend.stat_size(key) == len(b"hello s3")
        assert s3_backend.read_bytes(key) == b"hello s3"
        info = s3_backend.object_info(key)
        assert info is not None
        assert info.size == len(b"hello s3")
        assert info.etag


class TestThumbnailLifecycle:
    def test_s3_thumbnail_lifecycle_is_consistent(
        self, s3_backend: S3StorageBackend, db_session: Session
    ) -> None:
        model = build_model(db_session)
        file_row = build_file(
            db_session,
            model,
            filename="part.stl",
            sha256="a" * 64,
        )
        image = io.BytesIO()
        Image.new("RGBA", (80, 60), (80, 140, 220, 255)).save(image, format="WEBP")
        encoded = image.getvalue()

        first = publish_thumbnail(
            db_session, s3_backend, file_row, encoded, recipe_tag="mesh:1"
        )
        point_at(db_session, file_row, first.key)
        db_session.commit()
        assert file_row.thumbnail_path == first.key
        assert s3_backend.read_bytes(first.key).startswith(b"RIFF")

        # Re-publishing identical bytes meets the store's conditional write and
        # resolves to the same object rather than failing or duplicating it.
        again = publish_thumbnail(
            db_session, s3_backend, file_row, encoded, recipe_tag="mesh:1"
        )
        assert again.key == first.key

        file_row.sha256 = "b" * 64
        db_session.add(file_row)
        db_session.commit()
        second = publish_thumbnail(
            db_session, s3_backend, file_row, encoded, recipe_tag="mesh:1"
        )
        point_at(db_session, file_row, second.key)
        db_session.commit()

        # New content gets a new immutable object; the one a reader may still
        # be serving is never overwritten.
        assert file_row.thumbnail_path == second.key != first.key
        assert s3_backend.exists(second.key)
        assert s3_backend.read_bytes(first.key) == encoded


class TestMove:
    def test_an_unchecked_move_is_refused_with_the_source_intact(
        self, s3_backend: S3StorageBackend
    ):
        s3_backend.write_bytes(b"move me", "vault-data/models/move-src.txt")

        with pytest.raises(RuntimeError, match="unchecked_storage_move_disabled"):
            s3_backend.move(
                "vault-data/models/move-src.txt", "vault-data/models/move-dest.txt"
            )

        assert s3_backend.read_bytes("vault-data/models/move-src.txt") == b"move me"
        assert not s3_backend.exists("vault-data/models/move-dest.txt")


class TestStreamChunks:
    def test_stream_chunks_reassembles_full_content(self, s3_backend: S3StorageBackend):
        payload = b"x" * 5000
        s3_backend.write_bytes(payload, "vault-data/models/chunked.bin")

        chunks = list(
            s3_backend.stream_chunks("vault-data/models/chunked.bin", chunk_size=1024)
        )

        assert len(chunks) == 5  # 4 full 1024-byte chunks + one 904-byte remainder
        assert b"".join(chunks) == payload


class TestDownloadToPath:
    def test_upload_file_then_download_to_path(
        self, s3_backend: S3StorageBackend, tmp_path: Path
    ):
        src = tmp_path / "source.bin"
        src.write_bytes(b"payload bytes")
        key = "vault-data/models/uploaded.bin"

        s3_backend.upload_file(src, key)
        assert s3_backend.exists(key)

        dest = tmp_path / "downloaded.bin"
        s3_backend.download_to_path(key, dest)
        assert dest.read_bytes() == b"payload bytes"


class TestUploadFile:
    def test_upload_file_above_multipart_threshold_round_trips(
        self, s3_backend: S3StorageBackend, tmp_path: Path
    ):
        _overlay["s3_multipart_threshold_mb"] = 1
        try:
            payload = os.urandom(2 * 1024 * 1024)
            src = tmp_path / "big-upload.bin"
            src.write_bytes(payload)
            key = "vault-data/models/multipart-upload.bin"

            s3_backend.upload_file(src, key)

            assert s3_backend.read_bytes(key) == payload
        finally:
            _overlay.pop("s3_multipart_threshold_mb", None)

    def test_uploads_a_staged_file_without_spooling_a_copy(
        self,
        s3_backend: S3StorageBackend,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # A spool above its memory limit rolls over into the temp dir; with
        # that dir unwritable, only an upload straight from the file succeeds.
        unwritable = tmp_path / "no-temp"
        unwritable.mkdir(mode=0o500)
        monkeypatch.setattr(tempfile, "tempdir", str(unwritable))
        monkeypatch.setitem(_overlay, "s3_multipart_threshold_mb", 1)
        payload = os.urandom(3 * 1024 * 1024)
        src = tmp_path / "staged.bin"
        src.write_bytes(payload)
        key = "vault-data/models/unspooled.bin"

        s3_backend.upload_file(src, key)

        assert s3_backend.read_bytes(key) == payload

    def test_uploads_a_many_part_staged_file_intact(
        self,
        s3_backend: S3StorageBackend,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Parts upload in parallel from their own offsets; order must survive.
        monkeypatch.setitem(_overlay, "s3_multipart_threshold_mb", 1)
        payload = os.urandom(3 * 8 * 1024 * 1024 + 123)
        src = tmp_path / "many-parts.bin"
        src.write_bytes(payload)
        key = "vault-data/models/many-parts.bin"

        s3_backend.upload_file(src, key)

        assert s3_backend.read_bytes(key) == payload


class TestEnsureSetup:
    def test_fails_actionably_for_a_missing_bucket(
        self, s3_backend: S3StorageBackend
    ) -> None:
        real_bucket = s3_backend._bucket
        s3_backend._bucket = f"does-not-exist-{uuid.uuid4().hex[:12]}"
        try:
            with pytest.raises(StorageConfigurationError, match="create it with"):
                s3_backend.ensure_setup()
        finally:
            s3_backend._bucket = real_bucket

    def test_never_creates_a_bucket(
        self, s3_backend: S3StorageBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _unexpected_create(**_kwargs: object) -> None:
            pytest.fail("production storage setup attempted to create the S3 bucket")

        monkeypatch.setattr(s3_backend._client, "create_bucket", _unexpected_create)

        s3_backend.ensure_setup()

    def test_ensure_setup_never_mutates_bucket_lifecycle_automatically(
        self,
        s3_backend: S3StorageBackend,
    ):
        _overlay["s3_lifecycle_expiration_days"] = 30
        try:
            s3_backend.ensure_setup()  # must not raise against a real S3-compatible bucket

            import botocore.exceptions

            with pytest.raises(botocore.exceptions.ClientError):
                s3_backend._client.get_bucket_lifecycle_configuration(
                    Bucket=s3_backend._bucket
                )
        finally:
            _overlay.pop("s3_lifecycle_expiration_days", None)


class TestDelete:
    def test_delete_removes_object(self, s3_backend: S3StorageBackend):
        key = "vault-data/models/to-delete.txt"
        receipt = s3_backend.create_bytes(b"gone soon", key)
        assert s3_backend.exists(key)

        if receipt.version_id:
            assert s3_backend.rollback_create(receipt) is True
            assert not s3_backend.exists(key)
        else:
            # Compatible stores without immutable VersionId cannot authorize an
            # exact delete. Preserve the bytes and leave the outbox intent blocked.
            assert s3_backend.rollback_create(receipt) is False
            assert s3_backend.exists(key)

    def test_unchecked_delete_is_disabled(self, s3_backend: S3StorageBackend):
        with pytest.raises(RuntimeError, match="unchecked_storage_delete_disabled"):
            s3_backend.delete("vault-data/models/never-existed.txt")


def _seed_two_objects(backend: S3StorageBackend) -> None:
    """Two objects of known, different sizes under one prefix.

    Different sizes so a `total_size_bytes` that summed the wrong thing — a count,
    or one object twice — could not accidentally match.
    """
    backend.write_bytes(b"a", "vault-data/models/list-1.txt")
    backend.write_bytes(b"bb", "vault-data/models/list-2.txt")


def _managed_key(backend: S3StorageBackend, suffix: str) -> str:
    """Build an arbitrary test key inside the backend's captured root."""
    return f"{backend._prefix()}{suffix}"


class TestListKeys:
    def test_list_keys_agrees_with_walk_keys(self, s3_backend: S3StorageBackend):
        _seed_two_objects(s3_backend)

        listed = s3_backend.list_keys(prefix="vault-data/models/")
        walked = list(s3_backend.walk_keys(prefix="vault-data/models/"))

        assert (
            set(listed)
            == set(walked)
            == {"vault-data/models/list-1.txt", "vault-data/models/list-2.txt"}
        )

    def test_usage_reports_the_object_count_with_its_total_size(
        self, s3_backend: S3StorageBackend
    ):
        _seed_two_objects(s3_backend)

        usage = s3_backend.usage(prefix="vault-data/models/")

        assert usage["backend"] == "s3"
        assert usage["object_count"] == 2
        assert usage["total_size_bytes"] == 3


class TestHealthProbe:
    def test_health_probe_reports_ok_for_reachable_bucket(
        self, s3_backend: S3StorageBackend
    ):
        probe = s3_backend.health_probe()
        assert probe["backend"] == "s3"
        assert probe["ok"] is True
        assert probe["bucket"] == s3_backend._bucket
        assert probe["endpoint"] == s3_endpoint()
        assert probe["capabilities"] == s3_backend.capabilities.as_dict()
        assert probe["diagnostics"] == s3_backend.probe_diagnostics

    def test_health_probe_reports_error_for_missing_bucket(
        self, s3_backend: S3StorageBackend
    ):
        real_bucket = s3_backend._bucket
        s3_backend._bucket = f"does-not-exist-{uuid.uuid4().hex[:12]}"
        try:
            probe = s3_backend.health_probe()
            assert probe["ok"] is False
            assert probe["backend"] == "s3"
            assert "error" in probe
        finally:
            # The fixture's teardown lists/deletes against s3_backend._bucket —
            # leaving it pointed at a bucket that was never created would break
            # that cleanup, not this test.
            s3_backend._bucket = real_bucket


class TestMoveIn:
    def test_move_in_consumes_the_staged_file(
        self, s3_backend: S3StorageBackend, tmp_path: Path
    ):
        staged = tmp_path / "staged.bin"
        staged.write_bytes(b"staged content")
        key = "vault-data/models/moved.bin"

        s3_backend.move_in(staged, key)

        assert s3_backend.exists(key)
        assert s3_backend.read_bytes(key) == b"staged content"
        assert not staged.exists()


@pytest.fixture
def copying_backend(s3_backend: S3StorageBackend) -> S3StorageBackend:
    """The backend after its startup probe, which gates server-side copy."""
    s3_backend.ensure_setup()
    return s3_backend


def _staged_upload(backend: S3StorageBackend, payload: bytes) -> StagedRemoteObject:
    """An object in the store's upload staging area, as a finished upload is."""
    receipt = backend.create_bytes(
        payload, f"{backend._prefix()}staging/artifact-uploads/{uuid.uuid4().hex}"
    )
    return StagedRemoteObject(
        key=receipt.key,
        size=receipt.size,
        namespace=receipt.namespace,
        provider_ref=backend.storage_target.target_ref,
        etag=receipt.etag,
        version_id=receipt.version_id,
    )


class TestServerSideCopy:
    """A finished upload reaches its final key without passing through the app.

    Each refusal here is what makes the copy as safe as an upload: a changed
    source must never be published, and an existing object never replaced.
    """

    def test_advertises_server_side_copy_once_proven(
        self, copying_backend: S3StorageBackend
    ) -> None:
        assert copying_backend.capabilities.server_side_copy is True

    def test_publishes_the_exact_bytes_at_the_destination(
        self, copying_backend: S3StorageBackend
    ) -> None:
        payload = os.urandom(64 * 1024)
        source = _staged_upload(copying_backend, payload)
        key = _managed_key(copying_backend, "copied.bin")

        copying_backend.copy_in(source, key)

        assert copying_backend.read_bytes(key) == payload

    def test_returns_a_receipt_that_proves_the_created_object(
        self, copying_backend: S3StorageBackend
    ) -> None:
        source = _staged_upload(copying_backend, b"proof")

        receipt = copying_backend.copy_in(
            source, _managed_key(copying_backend, "proof.bin")
        )

        assert receipt is not None
        assert copying_backend.creation_matches(receipt)

    def test_copies_a_large_object_in_several_parts(
        self, copying_backend: S3StorageBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The smallest part S3 allows, so an 11 MiB object needs three.
        monkeypatch.setattr(s3_module, "_COPY_PART_SIZE", 5 * 1024 * 1024)
        payload = os.urandom(11 * 1024 * 1024)
        source = _staged_upload(copying_backend, payload)
        key = _managed_key(copying_backend, "parts.bin")

        copying_backend.copy_in(source, key)

        assert copying_backend.read_bytes(key) == payload

    def test_refuses_to_replace_an_existing_object(
        self, copying_backend: S3StorageBackend
    ) -> None:
        source = _staged_upload(copying_backend, b"new")
        key = _managed_key(copying_backend, "occupied.bin")
        copying_backend.create_bytes(b"owned", key)

        with pytest.raises(StorageCollisionError):
            copying_backend.copy_in(source, key)

        assert copying_backend.read_bytes(key) == b"owned"

    def test_declines_a_source_that_changed_after_it_was_verified(
        self, copying_backend: S3StorageBackend
    ) -> None:
        # Its ETag no longer matches, so the caller uploads the verified copy.
        source = _staged_upload(copying_backend, b"hashed bytes")
        copying_backend._client.put_object(
            Bucket=copying_backend._bucket, Key=source.key, Body=b"swapped bytes"
        )

        receipt = copying_backend.copy_in(
            source, _managed_key(copying_backend, "stale.bin")
        )

        assert receipt is None

    def test_publishes_nothing_from_a_changed_source(
        self, copying_backend: S3StorageBackend
    ) -> None:
        source = _staged_upload(copying_backend, b"hashed bytes")
        copying_backend._client.put_object(
            Bucket=copying_backend._bucket, Key=source.key, Body=b"swapped bytes"
        )
        key = _managed_key(copying_backend, "stale.bin")

        copying_backend.copy_in(source, key)

        assert not copying_backend.exists(key)

    def test_declines_a_source_in_another_bucket(
        self, copying_backend: S3StorageBackend
    ) -> None:
        source = _staged_upload(copying_backend, b"elsewhere")
        foreign = replace(
            source, namespace=f"another-bucket/{copying_backend._prefix()}"
        )

        receipt = copying_backend.copy_in(
            foreign, _managed_key(copying_backend, "foreign.bin")
        )

        assert receipt is None


class TestKeyDerivation:
    """Where every kind of object lands under the configured prefix.

    These look trivial and are the most consequential methods on the class: the
    key *is* the object's identity, and every audit, GC sweep and ownership check
    finds an object by deriving the same key again. A prefix that drops off one of
    them writes objects the audit cannot see, which reads as missing data rather
    than as a naming bug — and it stays invisible until somebody enables S3.
    """

    def test_reports_no_local_path_for_any_key(
        self, s3_backend: S3StorageBackend
    ) -> None:
        # Callers branch on this to choose between a filesystem operation and an
        # API call. A path returned here sends a local `open()` at an object store.
        assert s3_backend.direct_path("anything") is None

    def test_derives_an_artifact_key_that_carries_its_revision(
        self, s3_backend: S3StorageBackend
    ) -> None:
        key = s3_backend.blob_key("bracket", 2, "part.stl")

        # The version in the path is what lets two revisions of one model coexist.
        assert key == f"{s3_backend._prefix()}files/bracket/v2/part.stl"

    @pytest.mark.parametrize(
        ("derive", "expected"),
        [
            (lambda b: b.thumbnail_key(7), "thumbs/7.webp"),
            (
                lambda b: b.thumbnail_variant_key(7, "a" * 64, "recipe-v1"),
                "thumbs/7-aaaaaaaaaaaa-recipe-v1.webp",
            ),
            (lambda b: b.legacy_thumbnail_key(7), "thumbs/7.png"),
            (lambda b: b.source_cover_key(9), "source-covers/9.webp"),
            (lambda b: b.capture_upload_slot_key("abc"), "capture-slots/abc"),
            (lambda b: b.stl_cache_key("a" * 64), f"stl-cache/{'a' * 64}.stl"),
            (
                lambda b: b.collection_image_key(3, "hero.webp"),
                "collection-images/3/hero.webp",
            ),
            (lambda b: b.document_file_key(4, "manual.pdf"), "documents/4/manual.pdf"),
            (
                lambda b: b.document_image_key(4, "fig.webp"),
                "document-images/4/fig.webp",
            ),
            (
                lambda b: b.multipart_model_cover_key(5, "cover.webp"),
                "multipart-covers/5/cover.webp",
            ),
            (lambda b: b.print_photo_key(6, "photo.jpg"), "print-photos/6/photo.jpg"),
            (
                lambda b: b.revision_project_key(9, "plate.3mf"),
                "revision-projects/9/plate.3mf",
            ),
        ],
    )
    def test_puts_every_object_kind_in_its_own_namespace(
        self,
        s3_backend: S3StorageBackend,
        derive: Callable[[S3StorageBackend], str],
        expected: str,
    ) -> None:
        # Separate namespaces are what make a prefix-scoped sweep possible: GC
        # walks `thumbs/` without touching `files/`, so two kinds sharing a prefix
        # means one sweep deletes the other's objects.
        assert derive(s3_backend) == f"{s3_backend._prefix()}{expected}"

    def test_keeps_the_legacy_thumbnail_key_distinct_from_the_current_one(
        self, s3_backend: S3StorageBackend
    ) -> None:
        # Same id, two extensions. They must not collide, or the repair job that
        # regenerates a `.webp` overwrites the `.png` it is migrating from.
        assert s3_backend.thumbnail_key(7) != s3_backend.legacy_thumbnail_key(7)

    def test_reads_a_literal_legacy_vault_data_object(
        self, s3_backend: S3StorageBackend
    ) -> None:
        """A v0.12 object remains readable before any migration rewrites it."""
        key = "vault-data/files/legacy-model/v1/part.stl"
        payload = b"released-v0.12.1-bytes"
        s3_backend._client.put_object(Bucket=s3_backend._bucket, Key=key, Body=payload)

        assert s3_backend.read_bytes(key) == payload
        assert s3_backend.stat_size(key) == len(payload)

    def test_composes_legacy_s3_config_on_the_literal_vault_data_prefix(
        self, s3_backend: S3StorageBackend
    ) -> None:
        """The pre-0.13 absent-root setting must remain readable in place."""
        _overlay.pop("s3_root", None)
        legacy = S3StorageBackend()
        key = "vault-data/files/released-v0.12.1/v1/part.stl"
        payload = b"legacy-s3-object"
        legacy._client.put_object(Bucket=legacy._bucket, Key=key, Body=payload)

        assert legacy._prefix() == "vault-data/"
        assert legacy.blob_key("released-v0.12.1", 1, "part.stl") == key
        assert legacy.read_bytes(key) == payload
        assert key in legacy.list_keys()
        assert all(item.startswith("vault-data/") for item in legacy.list_keys())

    def test_isolates_two_typed_roots_in_one_s3_bucket(
        self,
        s3_backend: S3StorageBackend,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Two installations sharing a bucket cannot list or read each other."""
        bucket = s3_backend._bucket
        endpoint = str(settings.s3_endpoint_url or "")
        base = {
            "s3_bucket": bucket,
            "s3_endpoint_url": endpoint,
            "s3_region": "us-east-1",
            "s3_access_key": S3_ACCESS_KEY,
            "s3_secret_key": S3_SECRET_KEY,
        }
        try:
            s3_backend._client.put_bucket_versioning(
                Bucket=bucket,
                VersioningConfiguration={"Status": "Enabled"},
            )
            _overlay.update({**base, "s3_root": "installation-a"})
            first = S3StorageBackend()
            _overlay["s3_root"] = "installation-b"
            second = S3StorageBackend()
            first_key = first.blob_key("shared", 1, "a.stl")
            second_key = second.blob_key("shared", 1, "b.stl")
            first_receipt = first.create_bytes(b"a", first_key)
            second_receipt = second.create_bytes(b"b", second_key)

            assert first_key in first.list_keys()
            assert second_key not in first.list_keys()
            assert second_key in second.list_keys()
            assert first_key not in second.list_keys()
            assert first.read_bytes(first_key) == b"a"
            assert second.read_bytes(second_key) == b"b"
            assert first.stat_size(first_key) == 1
            assert second.stat_size(second_key) == 1
            own_key = first.blob_key("own", 1, "owned.stl")
            first.create_bytes(b"own", own_key)
            assert first.read_bytes(own_key) == b"own"

            with pytest.raises(StorageCollisionError):
                first.read_bytes(second_key)
            with pytest.raises(StorageCollisionError):
                first.object_info(second_key)
            with pytest.raises(StorageCollisionError):
                first.stat_size(second_key)
            with pytest.raises(StorageCollisionError):
                first.create_bytes(b"intrusion", second_key)
            with pytest.raises(StorageCollisionError):
                first.reclaim_unverified(
                    second_key,
                    expected_size=1,
                    expected_etag=None,
                )
            with pytest.raises(StorageCollisionError):
                first.browser_download(second_key, "foreign.stl", "application/sla")
            with pytest.raises(StorageCollisionError):
                list(first.walk_keys(second._prefix()))
            with pytest.raises(StorageCollisionError):
                first.usage(second._prefix())
            with pytest.raises(StorageCollisionError):
                list(first.stream_chunks(second_key))
            with pytest.raises(StorageCollisionError):
                first.download_to_path(second_key, tmp_path / "foreign.bin")
            with pytest.raises(StorageCollisionError):
                first.adopt_existing(
                    second_key,
                    expected_size=1,
                    expected_sha256=hashlib.sha256(b"b").hexdigest(),
                )
            with pytest.raises(StorageCollisionError):
                first.replace_stream(BytesIO(b"intrusion"), second_receipt)

            original_head = first._client.head_object

            def _unexpected_head(**_kwargs: object) -> object:
                pytest.fail("foreign rollback inspected the remote object")

            monkeypatch.setattr(first._client, "head_object", _unexpected_head)
            with pytest.raises(StorageCollisionError):
                first.rollback_create(second_receipt)
            assert second.read_bytes(second_key) == b"b"

            # Own-root versioned operations remain fully usable after the
            # cross-root rejection checks.
            monkeypatch.setattr(first._client, "head_object", original_head)
            assert first.rollback_create(first_receipt) is True
            assert first.object_info(first_key) is None
        finally:
            _overlay.pop("s3_root", None)


class TestConstruction:
    def test_refuses_to_build_without_a_bucket(self) -> None:
        _overlay.update(
            {
                "s3_endpoint_url": s3_endpoint(),
                "s3_region": "us-east-1",
                "s3_access_key": S3_ACCESS_KEY,
                "s3_secret_key": S3_SECRET_KEY,
            }
        )
        _overlay.pop("s3_bucket", None)
        try:
            # Failing at construction is the point: a bucket-less client builds
            # fine and then addresses every object at `s3://None/...`, which
            # surfaces as a permission error far from the missing setting.
            with pytest.raises(RuntimeError, match="VAULT_S3_BUCKET is required"):
                S3StorageBackend()
        finally:
            for field in (
                "s3_endpoint_url",
                "s3_region",
                "s3_access_key",
                "s3_secret_key",
            ):
                _overlay.pop(field, None)


class TestRollbackCreate:
    def test_removes_the_exact_version_the_receipt_names(
        self, versioned_s3_backend: S3StorageBackend
    ) -> None:
        receipt = versioned_s3_backend.create_bytes(
            b"mine", _managed_key(versioned_s3_backend, "rollback-happy.bin")
        )

        assert versioned_s3_backend.rollback_create(receipt) is True
        assert versioned_s3_backend.object_info(receipt.key) is None

    def test_treats_an_object_that_is_already_gone_as_rolled_back(
        self, versioned_s3_backend: S3StorageBackend
    ) -> None:
        receipt = versioned_s3_backend.create_bytes(
            b"gone", _managed_key(versioned_s3_backend, "rollback-absent.bin")
        )
        versioned_s3_backend.rollback_create(receipt)

        # Idempotent on purpose: a rollback that ran, crashed before recording,
        # and ran again must not report failure and leave the caller retrying
        # forever against an object nobody has.
        assert versioned_s3_backend.rollback_create(receipt) is True

    def test_removes_only_its_own_version_when_another_writer_added_one(
        self, versioned_s3_backend: S3StorageBackend
    ) -> None:
        receipt = versioned_s3_backend.create_bytes(
            b"mine", _managed_key(versioned_s3_backend, "rollback-replaced.bin")
        )
        versioned_s3_backend._client.put_object(
            Bucket=versioned_s3_backend._bucket,
            Key=receipt.key,
            Body=b"theirs",
            Metadata={"printstash-create-token": "somebody-else"},
        )

        assert versioned_s3_backend.rollback_create(receipt) is True

        # This is what versioning buys. The rollback names its own version, so the
        # other writer's version survives untouched — where a delete by key would
        # have destroyed a write this caller never made. The current version is
        # still theirs.
        assert versioned_s3_backend.read_bytes(receipt.key) == b"theirs"


class TestUnversionedBucket:
    """What an operator gets on a bucket without object versioning.

    Not a hypothetical: it is the default for a new bucket on most stores, and on
    SeaweedFS's `mini` mode. `create_bytes` there returns a receipt with no version
    id, and `rollback_create` will not delete an object it cannot name immutably —
    so it fails closed, and `verify_destructive_access` refuses to let any purge
    start.

    That is the safe direction, and it is also a configuration in which PrintStash
    can never reclaim storage. These two tests exist so the behaviour is a stated
    constraint rather than something discovered from a support thread; the
    operator-facing half (telling them to enable versioning) is not implemented.
    """

    def test_writes_a_receipt_with_no_version_identity(
        self, s3_backend: S3StorageBackend
    ) -> None:
        receipt = s3_backend.create_bytes(
            b"payload", _managed_key(s3_backend, "unversioned.bin")
        )

        assert receipt.version_id is None

    def test_refuses_to_delete_an_object_it_cannot_name_immutably(
        self, s3_backend: S3StorageBackend
    ) -> None:
        receipt = s3_backend.create_bytes(
            b"payload", _managed_key(s3_backend, "unversioned-rollback.bin")
        )

        # Fails closed. Deleting by key alone would remove whatever is at that key
        # now, which after a concurrent write is somebody else's object.
        assert s3_backend.rollback_create(receipt) is False
        assert s3_backend.read_bytes(receipt.key) == b"payload"

    def test_blocks_a_purge_from_starting_at_all(
        self, s3_backend: S3StorageBackend
    ) -> None:
        receipt = s3_backend.create_bytes(
            b"real", _managed_key(s3_backend, "unversioned-target.bin")
        )

        # The probe cannot clean itself up, so the purge refuses to proceed. An
        # installation on a non-versioned bucket therefore never reclaims storage —
        # the trade PrintStash makes for never deleting the wrong bytes.
        with pytest.raises(RuntimeError, match="storage_delete_probe_cleanup"):
            s3_backend.verify_destructive_access([receipt.key])


class TestAdoptExisting:
    def test_recovers_a_publication_that_crashed_before_its_receipt(
        self, s3_backend: S3StorageBackend
    ) -> None:
        data = b"published-but-unrecorded"
        original = s3_backend.create_bytes(
            data, _managed_key(s3_backend, "adopt-me.bin")
        )

        adopted = s3_backend.adopt_existing(
            original.key,
            expected_size=len(data),
            expected_sha256=hashlib.sha256(data).hexdigest(),
        )

        # The restart path: the bytes reached S3 and the process died before
        # writing the row. Adoption is what lets the object be owned afterwards
        # instead of leaking forever.
        assert adopted.key == original.key
        assert adopted.token == original.token

    def test_hashes_a_large_object_in_bounded_memory(
        self, s3_backend: S3StorageBackend
    ) -> None:
        # Adoption runs on restart, when the object can be any size.
        data = os.urandom(24 * 1024 * 1024)
        original = s3_backend.create_bytes(data, _managed_key(s3_backend, "big.bin"))
        tracemalloc.start()
        try:
            s3_backend.adopt_existing(
                original.key,
                expected_size=len(data),
                expected_sha256=hashlib.sha256(data).hexdigest(),
            )
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        assert peak < 8 * 1024 * 1024

    def test_reports_a_key_that_was_never_published(
        self, s3_backend: S3StorageBackend
    ) -> None:
        with pytest.raises(FileNotFoundError):
            s3_backend.adopt_existing(
                _managed_key(s3_backend, "adopt-missing.bin"),
                expected_size=1,
                expected_sha256="0" * 64,
            )

    def test_refuses_an_object_whose_size_disagrees(
        self, s3_backend: S3StorageBackend
    ) -> None:
        receipt = s3_backend.create_bytes(
            b"four", _managed_key(s3_backend, "adopt-size.bin")
        )

        # Adopting on key alone would claim ownership of whatever happens to sit
        # there, which on a shared bucket is somebody else's object.
        with pytest.raises(StorageCollisionError):
            s3_backend.adopt_existing(
                receipt.key, expected_size=999, expected_sha256="0" * 64
            )

    def test_refuses_an_object_whose_bytes_disagree(
        self, s3_backend: S3StorageBackend
    ) -> None:
        data = b"actual-content"
        receipt = s3_backend.create_bytes(
            data, _managed_key(s3_backend, "adopt-digest.bin")
        )

        # Same length, different content — the case a size check alone accepts.
        with pytest.raises(StorageCollisionError):
            s3_backend.adopt_existing(
                receipt.key,
                expected_size=len(data),
                expected_sha256=hashlib.sha256(b"x" * len(data)).hexdigest(),
            )


class TestReplaceStream:
    def test_replaces_the_bytes_behind_a_current_receipt(
        self, s3_backend: S3StorageBackend
    ) -> None:
        receipt = s3_backend.create_bytes(
            b"first", _managed_key(s3_backend, "replace-me.bin")
        )

        replaced = s3_backend.replace_stream(BytesIO(b"second"), receipt)

        assert s3_backend.read_bytes(receipt.key) == b"second"
        assert replaced.token != receipt.token

    def test_refuses_to_replace_through_a_receipt_that_is_no_longer_current(
        self, s3_backend: S3StorageBackend
    ) -> None:
        receipt = s3_backend.create_bytes(
            b"first", _managed_key(s3_backend, "replace-stale.bin")
        )
        s3_backend.replace_stream(BytesIO(b"second"), receipt)

        # The stale receipt still names the right key. Honouring it would let a
        # slow writer overwrite a newer version it never read.
        with pytest.raises(StorageCollisionError):
            s3_backend.replace_stream(BytesIO(b"third"), receipt)
        assert s3_backend.read_bytes(receipt.key) == b"second"


class TestVerifyDestructiveAccess:
    def test_asks_for_nothing_when_there_is_nothing_to_delete(
        self, s3_backend: S3StorageBackend
    ) -> None:
        # Called on every purge, including ones with an empty candidate list. A
        # probe object written for a no-op delete is a leak per sweep.
        assert s3_backend.verify_destructive_access([]) is None

    def test_proves_it_can_delete_before_deleting_anything(
        self, versioned_s3_backend: S3StorageBackend
    ) -> None:
        receipt = versioned_s3_backend.create_bytes(
            b"real", _managed_key(versioned_s3_backend, "probe-target.bin")
        )

        versioned_s3_backend.verify_destructive_access([receipt.key])

        # The probe writes and removes its own object rather than testing against
        # the caller's, and it leaves nothing behind — a stranded probe would be
        # counted by the next audit as an unowned object.
        assert not [
            key for key in versioned_s3_backend.list_keys() if "delete-probes" in key
        ]


class TestDestructiveLifecycleFindings:
    def test_reports_nothing_for_a_bucket_with_no_expiry_rules(
        self, s3_backend: S3StorageBackend
    ) -> None:
        # An expiry rule over the vault prefix silently deletes a user's models on
        # the object store's own schedule, which no amount of PrintStash-side
        # retention can prevent. A fresh bucket has none, and the check must say so
        # rather than raising on a store with no lifecycle API at all.
        assert s3_backend.destructive_lifecycle_findings() == []


class TestToolpathStorage:
    def test_s3_toolpath_retains_original(self, s3_backend, db_session, monkeypatch):
        from app.modules.media import toolpath
        from app.modules.storage import artifact_content

        content = b"G90\nG1 X10 Y10 E1\n"
        key = "vault-data/models/toolpath-reference.gcode"
        s3_backend.write_bytes(content, key)
        artifact = build_file(
            db_session, build_model(db_session), path=key, size_bytes=len(content)
        )
        monkeypatch.setattr(artifact_content, "get_backend", lambda: s3_backend)
        assert toolpath.read_ascii(artifact) == content
        assert s3_backend.read_bytes(key) == content


class TestModelCoverStorage:
    def test_round_trips_a_chosen_cover(self, versioned_s3_backend):
        key = versioned_s3_backend.model_cover_key(7, "snapshot.webp")
        receipt = versioned_s3_backend.create_bytes(b"chosen-cover", key)

        assert versioned_s3_backend.read_bytes(key) == b"chosen-cover"
        assert versioned_s3_backend.rollback_create(receipt) is True
        assert not versioned_s3_backend.exists(key)


class TestPreviewBundleStorage:
    def test_publishes_range_addressed_preview_images(
        self, versioned_s3_backend, db_session, monkeypatch
    ):
        monkeypatch.setattr(settings.frozen, "derivatives_previews_enabled", True)
        import trimesh

        from app.api.preview_response import preview_response
        from app.db.models import (
            DerivativeKind,
            DerivativeState,
            FileType,
        )
        from app.modules.derivatives import previews
        from app.modules.library.model_views.previews import resolve, summaries
        from app.modules.storage.storage_backend.runtime import (
            bind_backend,
            get_backend,
        )

        original_backend = get_backend()
        backend = versioned_s3_backend
        bind_backend(backend)
        try:
            data = trimesh.creation.box().export(file_type="stl")
            key = backend.blob_key("preview-test", 1, "cube.stl")
            backend.write_bytes(data, key)
            model = build_model(db_session)
            file = build_file(
                db_session,
                model,
                filename="cube.stl",
                file_type=FileType.STL,
                path=key,
                size_bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
            )
            assert (
                previews.derive(file.id).kinds[DerivativeKind.PREVIEWS]
                is DerivativeState.READY
            )
            summary = summaries(db_session, [model])[file.model_id]
            row, manifest = resolve(
                db_session,
                file.model_id,
                summary.published.manifest_url.rsplit("/", 1)[1],
            )
            for view in manifest.views:
                response = preview_response(row, manifest, view.id)
                assert hashlib.sha256(response.body).hexdigest() == view.sha256
                assert len(response.body) == view.size
        finally:
            bind_backend(original_backend)
