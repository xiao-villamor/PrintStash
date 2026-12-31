"""The inventory totals every owner the ownership census knows, once per object.

The census decides what backups copy and what an audit calls unowned. The
inventory reports on the same objects, so its totals are pinned here on a Vault
that holds each kind of owner, evidence and misplaced key.
"""

from __future__ import annotations

import os
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    SENTINEL_FILE_HASH,
    DerivativeKind,
    DocumentKind,
    File,
    FileType,
    StorageObjectState,
)
from app.modules.storage.storage_backend.contracts import StorageBackend
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_inventory import StorageInventory, inventory
from app.modules.storage.storage_ownership import provider_ref_for_backend
from app.modules.storage.storage_utils import ownership_snapshot
from tests import factories
from tests._statements import StatementLog
from tests.factories.storage import store_owned_bytes

HASH_A = "a" * 64


@dataclass(frozen=True)
class MixedVault:
    backend: StorageBackend
    outside: Path


def _publish(session: Session, backend: StorageBackend, key: str, size: int, kind: str):
    return store_owned_bytes(session, backend, key, b"x" * size, object_kind=kind)


def _artifacts(session: Session, backend: StorageBackend, outside: Path) -> None:
    model = factories.build_model(session)
    plain = factories.build_stored_file(session, backend, model, data=b"p" * 100)
    _publish(session, backend, backend.thumbnail_key(plain.id), 7, "thumbnail")
    _publish(session, backend, backend.stl_cache_key(plain.sha256), 9, "stl_cache")

    generation = backend.thumbnail_key(0).replace("0.webp", "generations/one.webp")
    toolpath = backend.thumbnail_key(0).replace("0.webp", "generations/one.gcode")
    unrecorded = backend.thumbnail_key(0).replace("0.webp", "generations/two.gcode")
    sliced = factories.build_stored_file(
        session,
        backend,
        model,
        file_type=FileType.GCODE,
        data=b"g" * 200,
        thumbnail_path=generation,
    )
    _publish(session, backend, generation, 11, "thumbnail")
    _publish(session, backend, toolpath, 13, "toolpath")
    for recipe, key in enumerate((generation, toolpath, unrecorded), start=1):
        factories.build_derivative(
            session,
            sliced,
            DerivativeKind.THUMBNAIL,
            recipe_version=recipe,
            storage_key=key,
        )

    factories.build_unowned_file(session, backend, model, data=b"u" * 50)
    factories.build_file(session, model, path=plain.path, size_bytes=100, sha256=HASH_A)
    factories.build_file(
        session,
        model,
        path="/dev/null",
        size_bytes=0,
        sha256=SENTINEL_FILE_HASH,
    )

    trashed = factories.build_model(session, trashed=True)
    factories.build_stored_file(session, backend, trashed, data=b"t" * 30)
    factories.build_stored_file(
        session, backend, model, data=b"d" * 20, deleted_at=utcnow()
    )

    library = factories.build_external_library(session, outside, name="NAS")
    factories.build_file(
        session,
        model,
        path=str(outside / "external.stl"),
        size_bytes=4000,
        external=True,
        external_library_id=library.id,
    )


def _documents(session: Session, backend: StorageBackend) -> None:
    manual = factories.build_document(
        session, kind=DocumentKind.PDF, filename="manual.pdf", size_bytes=60
    )
    _publish(
        session,
        backend,
        backend.document_file_key(manual.id, "manual.pdf"),
        60,
        "document",
    )
    note = factories.build_document(session)
    note.body = (
        f"![a](/documents/{note.id}/images/a.png)"
        f"![b](/documents/{note.id}/images/b.png)"
        "![other](/documents/999/images/c.png)"
    )
    session.add(note)
    session.commit()
    _publish(
        session, backend, backend.document_image_key(note.id, "a.png"), 15, "document"
    )


def _covers(session: Session, backend: StorageBackend) -> None:
    cover = "c" * 64 + ".webp"
    folder = factories.build_collection(
        session, cover_selection={"kind": "image", "filename": cover}
    )
    folder.readme = f"![r](/collections/{folder.id}/images/readme.png)"
    session.add(folder)
    session.commit()
    _publish(
        session, backend, backend.collection_image_key(folder.id, cover), 17, "image"
    )
    model = factories.build_model(session)
    factories.build_model_cover(session, model, size_bytes=19)
    factories.build_multipart_model(
        session, cover_filename="set.webp", cover_size_bytes=23
    )
    source = factories.build_provenance_source(session, model)
    factories.build_cover(
        session,
        source,
        storage_key=backend.source_cover_key(source.id),
        size_bytes=29,
    )


def _photos(session: Session) -> None:
    printed = session.exec(select(File)).first()
    assert printed is not None
    job = factories.build_print_job(session, printed)
    factories.build_print_photo(session, job, size_bytes=47)
    factories.build_revision_project(session, printed, size_bytes=53)


def _evidence_without_an_owner(session: Session, backend: StorageBackend) -> None:
    backend.create_bytes(b"orphan", backend.blob_key("orphan", 1, "never-recorded.stl"))
    _publish(session, backend, backend.blob_key("left", 1, "left.stl"), 31, "artifact")
    factories.build_owned_storage_object(
        session, key="legacy.stl", namespace="legacy", size_bytes=37
    )
    factories.build_owned_storage_object(
        session, key="unsized.stl", namespace="legacy", size_bytes=None
    )
    factories.build_owned_storage_object(
        session, key="backup.tar", object_kind="backup_archive", size_bytes=41
    )
    factories.build_owned_storage_object(
        session, key="retired.stl", state=StorageObjectState.RETIRING, size_bytes=5000
    )
    for name, status in (("queued", "pending"), ("gone", "completed")):
        receipt = backend.create_bytes(b"q" * 43, backend.stl_cache_key(name))
        factories.build_storage_delete_intent(session, backend, receipt, status=status)


@pytest.fixture
def mixed_vault(db_session: Session, local_storage: Path, tmp_path: Path) -> MixedVault:
    outside = tmp_path / "nas"
    outside.mkdir()
    (outside / "external.stl").write_bytes(b"e" * 4000)
    backend = get_backend()
    _artifacts(db_session, backend, outside)
    _documents(db_session, backend)
    _covers(db_session, backend)
    _photos(db_session)
    _evidence_without_an_owner(db_session, backend)
    return MixedVault(backend=backend, outside=outside)


def _buckets(current: StorageInventory) -> dict[tuple[str, str], tuple[int, int, int]]:
    return {
        (row.category, row.lifecycle): (
            row.count,
            row.logical_bytes,
            row.external_bytes,
        )
        for row in current.buckets
    }


class TestMixedVaultInventory:
    def test_totals_each_category_in_a_stable_order(self, db_session, mixed_vault):
        assert list(_buckets(inventory(db_session)).items()) == [
            (("gcode", "live"), (3, 4300, 4000)),
            (("stl", "live"), (2, 150, 0)),
            (("stl", "trash"), (2, 50, 0)),
            (("document", "owned"), (1, 60, 0)),
            (("model_source_cover", "owned"), (1, 29, 0)),
            (("model_cover", "owned"), (1, 19, 0)),
            (("multipart_model_cover", "owned"), (1, 23, 0)),
            (("print_photo", "owned"), (1, 47, 0)),
            (("revision_project", "owned"), (1, 53, 0)),
            (("thumbnail", "owned"), (7, 18, 0)),
            (("legacy_thumbnail", "owned"), (7, 0, 0)),
            (("stl_cache", "owned"), (7, 9, 0)),
            (("legacy_webp_thumbnail", "owned"), (1, 0, 0)),
            (("artifact_derivative", "owned"), (2, 13, 0)),
            (("document_image", "owned"), (2, 15, 0)),
            (("collection_image", "owned"), (2, 17, 0)),
            (("staging", "temporary"), (0, 0, 0)),
            (("backups", "replica"), (1, 41, 0)),
        ]

    def test_reports_the_same_totals_on_every_field(self, db_session, mixed_vault):
        current = inventory(db_session)

        assert current.model_dump(
            exclude={"generated_at", "target_ref", "buckets", "volumes", "locations"}
        ) == {
            "schema_version": 1,
            "logical_bytes": 4803,
            "external_referenced_bytes": 4000,
            "unique_owned_bytes": 855,
            "unknown_object_count": 23,
            "temporary_bytes": 0,
            "backup_bytes": 41,
            "measured_provider_bytes": None,
            "measured_at": None,
            "method": "database ownership census",
            "confidence": "known sizes only",
            "provider_capacity": {
                "status": "unknown",
                "total_bytes": None,
                "used_bytes": None,
                "available_bytes": None,
                "quota_bytes": None,
                "measured_at": None,
                "method": "unsupported",
                "reliability": "unknown",
                "error": None,
            },
            "latest_audit": None,
        }
        assert [
            (place.kind, place.count, place.logical_bytes, place.unknown_size_count)
            for place in current.locations
        ] == [("vault", 0, 855, 23), ("library", 1, 4000, 0)]

    def test_counts_what_the_ownership_census_claims(self, db_session, mixed_vault):
        snapshot = ownership_snapshot(db_session, discover=False)
        claimed = Counter(
            blob.resource_type
            for blob in snapshot.primary + snapshot.derived + snapshot.embedded
            if blob.resource_type != "file"
        )

        counted = {
            row.category: row.count
            for row in inventory(db_session).buckets
            if row.lifecycle == "owned"
        }

        assert counted == claimed

    def test_reports_an_upload_only_after_it_commits(
        self, db_session, mixed_vault, make_model
    ):
        before = inventory(db_session).unique_owned_bytes

        factories.build_stored_file(
            db_session, mixed_vault.backend, make_model(), data=b"n" * 500
        )

        assert inventory(db_session).unique_owned_bytes == before + 500


class TestLinkedKeys:
    """A link decides where bytes really are, so it decides whether they count."""

    @pytest.fixture
    def place(self, local_storage: Path, tmp_path: Path):
        backend = get_backend()
        data = Path(backend.blob_key("m", 1, "a.stl")).parent.parent.parent
        outside = tmp_path / "nas"
        (outside / "v1").mkdir(parents=True)
        (outside / "v1" / "a.stl").write_bytes(b"x" * 64)
        kept = data / "kept" / "v1"
        kept.mkdir(parents=True)
        (kept / "a.stl").write_bytes(b"x" * 64)
        (kept / "escape.stl").symlink_to(outside / "v1" / "a.stl")
        (kept / "inside.stl").symlink_to(kept / "a.stl")
        (data / "escape").symlink_to(outside)
        (data / "inside").symlink_to(data / "kept")
        return {
            "plain": kept / "a.stl",
            "link-to-managed-file": kept / "inside.stl",
            "link-to-managed-folder": data / "inside" / "v1" / "a.stl",
            "link-to-outside-file": kept / "escape.stl",
            "link-to-outside-folder": data / "escape" / "v1" / "a.stl",
            "outside": outside / "v1" / "a.stl",
            "dotted-out": data / ".." / "nas" / "v1" / "a.stl",
        }

    @pytest.mark.parametrize(
        ("where", "owned"),
        [
            pytest.param("plain", 64, id="plain"),
            pytest.param("link-to-managed-file", 64, id="link-to-managed-file"),
            pytest.param("link-to-managed-folder", 64, id="link-to-managed-folder"),
            pytest.param("link-to-outside-file", 0, id="link-to-outside-file"),
            pytest.param("link-to-outside-folder", 0, id="link-to-outside-folder"),
            pytest.param("outside", 0, id="outside"),
            pytest.param("dotted-out", 0, id="dotted-out"),
        ],
    )
    def test_owns_only_bytes_inside_a_managed_root(
        self, db_session, make_model, make_file, place, where, owned
    ):
        make_file(make_model(), path=str(place[where]), size_bytes=64)

        assert inventory(db_session).unique_owned_bytes == owned

    def test_matches_a_receipt_through_the_root_the_link_reaches(
        self, db_session, make_model, make_file, make_owned_storage_object, place
    ):
        backend = get_backend()
        thumbs = Path(backend.thumbnail_key(1)).parent
        link = place["plain"].parent / "thumbs"
        link.symlink_to(thumbs)
        key = str(link / "one.webp")
        (thumbs / "one.webp").write_bytes(b"x" * 5)
        namespace = backend.namespace_for(key)
        make_owned_storage_object(
            key=key,
            namespace=namespace,
            provider_ref=provider_ref_for_backend(backend, namespace=namespace),
            size_bytes=5,
        )
        make_file(make_model(), thumbnail_path=key)

        assert namespace.startswith("thumb:")
        assert _buckets(inventory(db_session))["thumbnail", "owned"] == (1, 5, 0)


class TestObjectStorageCensus:
    def test_sizes_only_keys_under_the_vault_prefix(
        self, db_session, make_model, make_file, make_owned_storage_object, monkeypatch
    ):
        from app.core.config import _overlay
        from app.modules.storage.storage_backend import runtime
        from app.modules.storage.storage_backend.s3 import S3StorageBackend

        monkeypatch.setitem(_overlay, "s3_bucket", "inventory-test")
        monkeypatch.setitem(_overlay, "s3_access_key", "test-access")
        monkeypatch.setitem(_overlay, "s3_secret_key", "test-secret")
        backend = S3StorageBackend(check_bucket=False)
        monkeypatch.setattr(runtime, "_backend", backend)
        artifact = make_file(
            make_model(), path=backend.blob_key("m", 1, "a.stl"), size_bytes=64
        )
        make_file(make_model(), path="elsewhere/a.stl", size_bytes=128)
        key = backend.thumbnail_key(artifact.id)
        namespace = backend.namespace_for(key)
        make_owned_storage_object(
            backend="s3",
            key=key,
            namespace=namespace,
            provider_ref=provider_ref_for_backend(backend, namespace=namespace),
            size_bytes=5,
        )

        current = inventory(db_session)

        assert current.unique_owned_bytes == 69
        assert current.unknown_object_count == 6
        assert _buckets(current)["thumbnail", "owned"] == (2, 5, 0)


class TestCensusCost:
    @staticmethod
    def _grow(session: Session, backend: StorageBackend, artifacts: int) -> None:
        for _ in range(artifacts):
            row = factories.build_stored_file(
                session, backend, factories.build_model(session)
            )
            _publish(session, backend, backend.thumbnail_key(row.id), 7, "thumbnail")

    def test_looks_up_few_paths_per_artifact(
        self, db_session, local_storage, monkeypatch
    ):
        backend = get_backend()
        self._grow(db_session, backend, 5)
        lookups: list[str] = []
        lstat = os.lstat

        def counted(path, **options):
            lookups.append(str(path))
            return lstat(path, **options)

        def measure() -> int:
            lookups.clear()
            with monkeypatch.context() as patch:
                patch.setattr(os, "lstat", counted)
                inventory(db_session)
            return len(lookups)

        few = measure()
        self._grow(db_session, backend, 20)
        keys, directories = 4, 2

        assert (measure() - few) / 20 <= keys + directories

    def test_runs_the_same_statements_for_a_larger_library(
        self, db_session, local_storage
    ):
        backend = get_backend()
        self._grow(db_session, backend, 2)
        log = StatementLog()
        with log.recording():
            inventory(db_session)
        few = log.count
        self._grow(db_session, backend, 20)

        with log.recording():
            inventory(db_session)

        assert log.count == few

    def test_runs_little_code_per_artifact(self, db_session, local_storage):
        backend = get_backend()
        self._grow(db_session, backend, 5)
        db_session.expunge_all()

        def measure() -> int:
            calls = 0

            def count(_frame, event, _argument):
                nonlocal calls
                calls += event == "call"

            previous = sys.getprofile()
            sys.setprofile(count)
            try:
                inventory(db_session)
            finally:
                sys.setprofile(previous)
            db_session.expunge_all()
            return calls

        measure()
        few = measure()
        self._grow(db_session, backend, 20)
        db_session.expunge_all()

        assert (measure() - few) / 20 <= 250
