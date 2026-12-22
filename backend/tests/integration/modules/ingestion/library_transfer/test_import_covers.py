"""Every source image of an archive is restored at its own position.

A source can carry a gallery. An import that restored only the main image, or changed
the order, would lose part of what the person exported.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from sqlmodel import Session, delete, select

from app.db.models import (
    ArtifactProvenanceLink,
    File,
    ModelProvenanceSource,
    User,
)
from app.modules.ingestion.library_transfer import (
    library_export,
    library_import,
)
from app.modules.library import provenance, source_covers
from app.modules.storage.storage_backend.runtime import get_backend
from app.schemas.provenance import CaptureManifestV2
from tests.factories.capture import capture_source
from tests.integration.modules.ingestion.library_transfer._archives import (
    rewrite_manifest,
    seed_library,
)


def _seed_covered_library(
    db_session: Session, tmp_path: Path, colors: tuple[str, ...]
) -> tuple[User, File, ModelProvenanceSource, list[bytes]]:
    """Seed one Artifact whose source has an image per color, and return their bytes."""
    user, model, file_row = seed_library(db_session, tmp_path)
    manifest = CaptureManifestV2.from_dict(
        {
            "schema_version": 2,
            "kind": "model_files",
            "source": capture_source(),
            "files": [
                {
                    "id": "part",
                    "name": "cube.stl",
                    "file_type": "stl",
                    "size": file_row.size_bytes,
                }
            ],
            "selected_ids": ["part"],
        }
    )
    provenance.attach_existing_artifact(
        db_session,
        file_row,
        provenance.ProvenanceContext(
            manifest=manifest,
            source_file_id="part",
            source_filename="cube.stl",
            blob_sha256=file_row.sha256,
        ),
    )
    db_session.commit()
    source = db_session.exec(
        select(ModelProvenanceSource).where(ModelProvenanceSource.model_id == model.id)
    ).one()
    expected = []
    for position, color in enumerate(colors):
        buffer = io.BytesIO()
        Image.new("RGB", (16, 16), color).save(buffer, "PNG")
        write = source_covers.put(
            db_session,
            get_backend(),
            provenance_source_id=source.id,
            actor_id=user.id,
            data=buffer.getvalue(),
            content_type="image/png",
            position=position,
        )
        db_session.commit()
        expected.append(get_backend().read_bytes(write.cover.storage_key))
    return user, file_row, source, expected


def _export_for_new_model(db_session: Session, user: User) -> Path:
    """Export the library as an archive of a Model that this one does not have.

    An Artifact link belongs to one file, so the original gives its link up.
    """
    archive = library_export.create_archive(db_session, user)
    rewrite_manifest(archive, _as_new_model, strip_provenance=False)
    db_session.exec(delete(ArtifactProvenanceLink))
    db_session.commit()
    return archive


def _as_new_model(manifest: dict) -> None:
    manifest["models"][0]["hash"] = "e" * 64


def _fail_to_adopt(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("adoption failed")


class TestCommitWithCovers:
    def test_portable_archive_preserves_all_source_images(
        self, db_session, auth_headers, tmp_path
    ):
        user, _, source, expected = _seed_covered_library(
            db_session, tmp_path, ("red", "green", "blue")
        )
        archive = library_export.create_archive(db_session, user)
        try:
            library_import.import_archive(db_session, archive, user)
            actual = [
                get_backend().read_bytes(
                    source_covers.get(db_session, source.id, position=i).storage_key
                )
                for i in range(3)
            ]
            from app.modules.media.source_cover_processing import (
                process_source_cover_upload,
            )

            assert actual == [
                process_source_cover_upload(data, "image/webp").data
                for data in expected
            ]
            with zipfile.ZipFile(archive) as zipped:
                sidecar = json.loads(zipped.read("provenance.json"))
                exported = next(
                    s
                    for m in sidecar["models"]
                    for s in m["sources"]
                    if s["source_id"] == source.id
                )
                assert [image["position"] for image in exported["images"]] == [1, 2]
                assert zipped.read(exported["cover"]["entry"]) == expected[0]
                assert [
                    zipped.read(image["entry"]) for image in exported["images"]
                ] == expected[1:]
        finally:
            archive.unlink(missing_ok=True)

    def test_removes_the_new_images_when_the_commit_fails(
        self, db_session, auth_headers, tmp_path, monkeypatch
    ):
        user, _, _, _ = _seed_covered_library(db_session, tmp_path, ("red", "green"))
        archive = _export_for_new_model(db_session, user)
        images_before = sorted(tmp_path.rglob("*.webp"))
        monkeypatch.setattr(source_covers, "adopt_write", _fail_to_adopt)

        with pytest.raises(RuntimeError, match="adoption failed"):
            library_import.import_archive(db_session, archive, user)

        assert len(images_before) == 2
        assert sorted(tmp_path.rglob("*.webp")) == images_before
