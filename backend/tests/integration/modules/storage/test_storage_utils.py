"""Backup and audit must retain saved collection images even in the trash."""

import pytest
from pydantic import ValidationError
from sqlmodel import Session

from app.db.models import DerivativeKind, File
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_utils import OwnedBlob, ownership_snapshot


class TestOwnershipSnapshot:
    @pytest.mark.parametrize("trashed", [False, True], ids=["live", "trash"])
    def test_retains_the_saved_image_key(self, db_session, make_collection, trashed):
        name = "a" * 64 + ".webp"
        folder = make_collection(
            cover_selection={"kind": "image", "filename": name}, trashed=trashed
        )
        backend = get_backend()

        snapshot = ownership_snapshot(db_session, discover=False, backend=backend)

        assert snapshot.embedded == [
            OwnedBlob(
                key=backend.collection_image_key(folder.id, name),
                resource_type="collection_image",
                resource_id=folder.id,
                display_name=name,
            )
        ]

    @pytest.mark.parametrize(
        "selection",
        [None, {"kind": "models", "model_ids": [1]}],
        ids=["absent", "models"],
    )
    def test_claims_no_image_for_non_image_covers(
        self, db_session, make_collection, selection
    ):
        make_collection(cover_selection=selection)

        snapshot = ownership_snapshot(db_session, discover=False)

        assert snapshot.embedded == []

    def test_rejects_a_malformed_saved_image(self, db_session, make_collection):
        make_collection(cover_selection={"kind": "image", "filename": "../bad.png"})

        with pytest.raises(ValidationError):
            ownership_snapshot(db_session, discover=False)

    def test_claims_every_key_of_an_artifact(
        self, db_session, make_model, make_file, make_derivative
    ):
        backend = get_backend()
        generation = backend.thumbnail_key(0).replace("0.webp", "g/one.webp")
        toolpath = backend.thumbnail_key(0).replace("0.webp", "g/one.bin")
        row = make_file(
            make_model(),
            path=backend.blob_key("m", 1, "a.gcode"),
            filename="a.gcode",
            size_bytes=12,
            sha256="a" * 64,
            thumbnail_path=generation,
        )
        make_derivative(row, DerivativeKind.THUMBNAIL, storage_key=generation)
        make_derivative(
            row, DerivativeKind.TOOLPATH, recipe_version=1, storage_key=toolpath
        )
        make_derivative(row, DerivativeKind.METADATA)

        snapshot = ownership_snapshot(db_session, discover=False)

        def derived(key: str, resource_type: str) -> OwnedBlob:
            return OwnedBlob(
                key=key,
                resource_type=resource_type,
                resource_id=row.id,
                display_name="a.gcode",
            )

        assert snapshot.external == []
        assert snapshot.primary == [
            OwnedBlob(
                key=row.path,
                resource_type="file",
                resource_id=row.id,
                expected_size=12,
                expected_sha256="a" * 64,
                display_name="a.gcode",
            )
        ]
        assert snapshot.derived == [
            derived(generation, "thumbnail"),
            derived(backend.thumbnail_key(row.id), "legacy_webp_thumbnail"),
            derived(toolpath, "artifact_derivative"),
            derived(backend.legacy_thumbnail_key(row.id), "legacy_thumbnail"),
            derived(backend.stl_cache_key("a" * 64), "stl_cache"),
        ]

    @pytest.mark.parametrize("trashed", [False, True], ids=["live", "trash"])
    def test_keeps_a_source_artifact_out_of_the_vault_group(
        self, db_session, make_model, make_file, trashed
    ):
        row = make_file(make_model(), external=True, trashed=trashed)

        snapshot = ownership_snapshot(db_session, discover=False)

        assert [blob.key for blob in snapshot.external] == [row.path]
        assert snapshot.primary == []

    def test_reads_a_change_another_session_committed(
        self, db_session, make_model, make_file
    ):
        row = make_file(make_model(), size_bytes=1)
        with Session(db_session.get_bind()) as other:
            changed = other.get(File, row.id)
            changed.size_bytes = 2
            other.add(changed)
            other.commit()

        snapshot = ownership_snapshot(db_session, discover=False)

        assert snapshot.primary[0].expected_size == 2
