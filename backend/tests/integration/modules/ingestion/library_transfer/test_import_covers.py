"""Every source image of an archive is restored at its own position.

A source can carry a gallery. An import that restored only the main image, or changed
the order, would lose part of what the person exported.

An image is published by a second database connection. The shared in-memory database of
the suite has only one, so it cannot show a writer that waits on another: the tests of
what is written when run on a database file.
"""

from __future__ import annotations

import hashlib
import io
import itertools
import json
import zipfile
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from PIL import Image
from sqlmodel import Session, delete, select

from app.core.time import utcnow
from app.db.models import (
    ArtifactProvenanceLink,
    File,
    FileType,
    Model,
    ModelProvenanceSource,
    ModelSourceCover,
    PrintJob,
    StagingLease,
    User,
)
from app.modules.ingestion.library_transfer import (
    import_covers,
    library_export,
    library_import,
    portable_sources,
)
from app.modules.library import provenance, source_covers
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_deletion import process_storage_delete_intents
from app.modules.storage.storage_ownership import sweep_orphaned_publications
from app.schemas.provenance import CaptureManifestV2
from tests.factories import (
    build_file,
    build_print_job,
    build_user,
    publish_source_cover,
)
from tests.factories.capture import capture_source
from tests.integration.modules.ingestion.library_transfer._archives import (
    rewrite_manifest,
    rewrite_sidecar,
    seed_library,
)


def _png(color: str) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(buffer, "PNG")
    return buffer.getvalue()


def _capture(
    session: Session, file_row: File, **source: str | None
) -> ModelProvenanceSource:
    """Record that the Artifact came from a page, and return that source."""
    manifest = CaptureManifestV2.from_dict(
        {
            "schema_version": 2,
            "kind": "model_files",
            "source": capture_source(**source),
            "files": [
                {
                    "id": "part",
                    "name": file_row.original_filename,
                    "file_type": "stl",
                    "size": file_row.size_bytes,
                }
            ],
            "selected_ids": ["part"],
        }
    )
    link = provenance.attach_existing_artifact(
        session,
        file_row,
        provenance.ProvenanceContext(
            manifest=manifest,
            source_file_id="part",
            source_filename=file_row.original_filename,
            blob_sha256=file_row.sha256,
        ),
    ).link
    session.commit()
    assert link is not None
    return session.get_one(ModelProvenanceSource, link.provenance_source_id)


def _add_covers(
    session: Session, source: ModelProvenanceSource, user: User, colors: tuple[str, ...]
) -> list[bytes]:
    """Give the source an image per color, and return their stored bytes."""
    stored = []
    for position, color in enumerate(colors):
        write = publish_source_cover(
            session,
            get_backend(),
            provenance_source_id=source.id,
            actor_id=user.id,
            data=_png(color),
            content_type="image/png",
            position=position,
        )
        session.commit()
        stored.append(get_backend().read_bytes(write.cover.storage_key))
    return stored


def _seed_covered_library(
    db_session: Session, tmp_path: Path, colors: tuple[str, ...]
) -> tuple[User, File, ModelProvenanceSource, list[bytes]]:
    """Seed one Artifact whose source has an image per color, and return their bytes."""
    user, _, file_row = seed_library(db_session, tmp_path)
    source = _capture(db_session, file_row)
    return user, file_row, source, _add_covers(db_session, source, user, colors)


def _build_stored_file(session: Session, model: Model, tmp_path: Path) -> File:
    blob = tmp_path / "files" / "lid.stl"
    blob.write_bytes(b"solid lid")
    return build_file(
        session,
        model,
        path=str(blob),
        filename=blob.name,
        file_type=FileType.STL,
        size_bytes=blob.stat().st_size,
        sha256=hashlib.sha256(blob.read_bytes()).hexdigest(),
        version=2,
    )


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


@pytest.fixture
def disk_session(backup_env) -> Iterator[Session]:
    """A session on a database file, where every session has its own connection."""
    with backup_env.new_session() as session:
        build_user(session, "owner", superuser=True)
        yield session


def _new_model_covers(session: Session) -> list[tuple[int, bytes]]:
    """The position and the bytes of each image of the imported Model."""
    rows = session.exec(
        select(ModelSourceCover)
        .join(
            ModelProvenanceSource,
            ModelProvenanceSource.id == ModelSourceCover.provenance_source_id,
        )
        .join(Model, Model.id == ModelProvenanceSource.model_id)
        .where(Model.hash == "e" * 64)
        .order_by(ModelSourceCover.position)
    ).all()
    return [(row.position, get_backend().read_bytes(row.storage_key)) for row in rows]


def _fail_image_write(
    monkeypatch: pytest.MonkeyPatch, *, number: int, written: int
) -> None:
    """Fail the numbered image write, after that many of its bytes reached the disk."""
    backend = type(get_backend())
    create_bytes = backend.create_bytes
    images = itertools.count(1)

    def fail(self, data, key):
        if "source-cover" not in key or next(images) != number:
            return create_bytes(self, data, key)
        if written:
            create_bytes(self, data[:written], key)
        raise OSError("disk failed")

    monkeypatch.setattr(backend, "create_bytes", fail)


def _images_of_size(tmp_path: Path, size: int) -> list[Path]:
    return [path for path in _stored_images(tmp_path) if path.stat().st_size == size]


def _without_covers(session: Session) -> int:
    """Drop the cover rows of the imported Model, and return its source."""
    source = session.exec(
        select(ModelProvenanceSource)
        .join(Model, Model.id == ModelProvenanceSource.model_id)
        .where(Model.hash == "e" * 64)
    ).one()
    session.exec(
        delete(ModelSourceCover).where(
            ModelSourceCover.provenance_source_id == source.id
        )
    )
    session.commit()
    return source.id


def _stored_images(tmp_path: Path) -> list[Path]:
    return sorted(path for path in tmp_path.rglob("*.webp") if path.is_file())


class TestCommittedWithCovers:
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

    def test_restores_a_gallery_together_with_print_history(
        self, disk_session, tmp_path
    ):
        user, file_row, _, _ = _seed_covered_library(
            disk_session, tmp_path, ("red", "green", "blue")
        )
        build_print_job(disk_session, file_row)
        archive = _export_for_new_model(disk_session, user)

        counts = library_import.import_archive(disk_session, archive, user)

        assert counts["imported_jobs"] == 1
        assert [position for position, _ in _new_model_covers(disk_session)] == [
            0,
            1,
            2,
        ]
        assert disk_session.exec(select(StagingLease)).all() == []

    def test_keeps_every_image_of_a_page_that_was_captured_two_ways(
        self, db_session, auth_headers, tmp_path, monkeypatch
    ):
        """An earlier release exported both sources, which the library merges."""
        monkeypatch.setattr(portable_sources, "merge_pages", list)
        user, model, first = seed_library(db_session, tmp_path)
        second = _build_stored_file(db_session, model, tmp_path)
        with_id = _capture(db_session, second)
        by_url = _capture(db_session, first, source_item_id=None)
        assert with_id.id != by_url.id
        kept = _add_covers(db_session, with_id, user, ("red",))
        extra = _add_covers(db_session, by_url, user, ("blue", "green"))
        archive = _export_for_new_model(db_session, user)

        result = library_import.import_archive(db_session, archive, user)

        assert result["created_files"] == 2
        assert _new_model_covers(db_session) == list(enumerate([*kept, *extra]))

    def test_refuses_two_images_for_one_position_of_a_page(
        self, db_session, auth_headers, tmp_path
    ):
        """One page may be two sources, and neither may replace the other's image."""
        user, model, first = seed_library(db_session, tmp_path)
        second = _build_stored_file(db_session, model, tmp_path)
        _add_covers(db_session, _capture(db_session, first), user, ("red",))
        archive = _export_for_new_model(db_session, user)
        forged = _png("blue")

        def repeat_the_page(sidecar: dict) -> None:
            (source,) = sidecar["models"][0]["sources"]
            link = {
                **source["artifact_links"][0],
                "artifact_source_id": second.id,
                "blob_sha256": second.sha256,
            }
            cover = {
                **source["cover"],
                "entry": "covers/forged.webp",
                "size_bytes": len(forged),
                "sha256": hashlib.sha256(forged).hexdigest(),
            }
            sidecar["models"][0]["sources"].append(
                {**source, "source_id": -1, "artifact_links": [link], "cover": cover}
            )

        rewrite_sidecar(archive, repeat_the_page)
        with zipfile.ZipFile(archive, "a") as content:
            content.writestr("covers/forged.webp", forged)

        with pytest.raises(ValueError, match="portable_provenance_invalid"):
            library_import.import_archive(db_session, archive, user)

        assert (
            db_session.exec(select(Model).where(Model.hash == "e" * 64)).first() is None
        )

    def test_removes_the_new_images_when_the_commit_fails(
        self, disk_session, tmp_path, monkeypatch
    ):
        user, _, _, _ = _seed_covered_library(disk_session, tmp_path, ("red", "green"))
        archive = _export_for_new_model(disk_session, user)
        images_before = _stored_images(tmp_path)
        monkeypatch.setattr(source_covers, "adopt_candidate", _fail_to_adopt)

        with pytest.raises(RuntimeError, match="adoption failed"):
            library_import.import_archive(disk_session, archive, user)

        assert _new_model_covers(disk_session) == []
        assert len(_stored_images(tmp_path)) == 4
        process_storage_delete_intents()
        assert _stored_images(tmp_path) == images_before

    def test_keeps_no_print_job_when_the_images_fail_to_commit(
        self, disk_session, tmp_path, monkeypatch
    ):
        user, file_row, _, _ = _seed_covered_library(disk_session, tmp_path, ("red",))
        job = build_print_job(disk_session, file_row)
        archive = _export_for_new_model(disk_session, user)
        monkeypatch.setattr(source_covers, "adopt_candidate", _fail_to_adopt)

        with pytest.raises(RuntimeError, match="adoption failed"):
            library_import.import_archive(disk_session, archive, user)

        assert disk_session.exec(select(PrintJob.id)).all() == [job.id]

    def test_retires_the_images_already_published_when_a_later_one_fails(
        self, disk_session, tmp_path, monkeypatch
    ):
        user, _, _, _ = _seed_covered_library(disk_session, tmp_path, ("red", "green"))
        archive = _export_for_new_model(disk_session, user)
        images_before = _stored_images(tmp_path)
        prepare = source_covers.prepare_candidate

        def fail_on_the_second(*args, **kwargs):
            if kwargs["position"] == 1:
                raise OSError("disk full")
            return prepare(*args, **kwargs)

        monkeypatch.setattr(source_covers, "prepare_candidate", fail_on_the_second)

        with pytest.raises(OSError, match="disk full"):
            library_import.import_archive(disk_session, archive, user)

        assert _new_model_covers(disk_session) == []
        process_storage_delete_intents()
        assert _stored_images(tmp_path) == images_before

    def test_importing_again_after_a_crash_completes_the_library(
        self, disk_session, tmp_path, monkeypatch
    ):
        """A killed process runs no compensation, so the bytes it published stay."""
        user, file_row, _, _ = _seed_covered_library(
            disk_session, tmp_path, ("red", "green")
        )
        build_print_job(disk_session, file_row)
        archive = _export_for_new_model(disk_session, user)
        images_before = _stored_images(tmp_path)
        with monkeypatch.context() as crash:
            crash.setattr(source_covers, "adopt_candidate", _fail_to_adopt)
            crash.setattr(import_covers, "abandon_publication", lambda *_args: None)
            with pytest.raises(RuntimeError, match="adoption failed"):
                library_import.import_archive(disk_session, archive, user)
        assert len(_stored_images(tmp_path)) == 4

        counts = library_import.import_archive(disk_session, archive, user)

        assert counts["imported_jobs"] == 1
        assert [position for position, _ in _new_model_covers(disk_session)] == [0, 1]
        disk_session.rollback()
        sweep_orphaned_publications(
            disk_session, get_backend(), now=utcnow() + timedelta(days=30)
        )
        process_storage_delete_intents()
        assert len(_stored_images(tmp_path)) == len(images_before) + 2

    def test_completes_a_library_that_an_earlier_release_left_half_imported(
        self, disk_session, tmp_path
    ):
        """That release committed a cover row and its lease, then stopped on the lock.

        Startup reconciles the lease before anyone can import again.
        """
        user, _, _, _ = _seed_covered_library(disk_session, tmp_path, ("red", "green"))
        archive = _export_for_new_model(disk_session, user)
        library_import.import_archive(disk_session, archive, user)
        source_id = _without_covers(disk_session)
        source_covers.prepare_put(
            disk_session,
            get_backend(),
            provenance_source_id=source_id,
            actor_id=user.id,
            data=_png("red"),
            content_type="image/png",
        )
        disk_session.rollback()
        assert len(disk_session.exec(select(StagingLease)).all()) == 1
        source_covers.reconcile_pending(disk_session, get_backend())
        disk_session.commit()

        library_import.import_archive(disk_session, archive, user)

        assert [position for position, _ in _new_model_covers(disk_session)] == [0, 1]
        assert disk_session.exec(select(StagingLease)).all() == []

    @pytest.mark.parametrize("written", [0, 20], ids=["nothing", "part"])
    def test_a_retry_completes_after_the_second_image_fails_to_write(
        self, db_session, auth_headers, tmp_path, monkeypatch, written
    ):
        """What the failed write left is not proven to be ours, so it is not touched."""
        user, _, _, _ = _seed_covered_library(db_session, tmp_path, ("red", "green"))
        archive = _export_for_new_model(db_session, user)
        images_before = _stored_images(tmp_path)
        with monkeypatch.context() as failing:
            _fail_image_write(failing, number=2, written=written)
            with pytest.raises(OSError, match="disk failed"):
                library_import.import_archive(db_session, archive, user)
        unproven = _images_of_size(tmp_path, written)

        library_import.import_archive(db_session, archive, user)

        assert [position for position, _ in _new_model_covers(db_session)] == [0, 1]
        db_session.rollback()
        process_storage_delete_intents()
        assert len(unproven) == (1 if written else 0)
        assert _images_of_size(tmp_path, written) == unproven
        assert len(_stored_images(tmp_path)) == len(images_before) + 2 + len(unproven)

    @pytest.mark.parametrize("position", [0, 1])
    def test_replaces_a_cover_that_an_earlier_release_never_finished_writing(
        self, disk_session, tmp_path, monkeypatch, position
    ):
        """Its row and lease stay, and nothing proves who owns the bytes under it."""
        user, _, _, _ = _seed_covered_library(disk_session, tmp_path, ("red", "green"))
        archive = _export_for_new_model(disk_session, user)
        library_import.import_archive(disk_session, archive, user)
        source_id = _without_covers(disk_session)
        with monkeypatch.context() as failing:
            _fail_image_write(failing, number=1, written=20)
            with pytest.raises(OSError, match="disk failed"):
                source_covers.prepare_put(
                    disk_session,
                    get_backend(),
                    provenance_source_id=source_id,
                    actor_id=user.id,
                    data=_png("red"),
                    content_type="image/png",
                    position=position,
                )
        disk_session.rollback()
        source_covers.reconcile_pending(disk_session, get_backend())
        disk_session.commit()
        unproven = _images_of_size(tmp_path, 20)

        library_import.import_archive(disk_session, archive, user)

        assert [index for index, _ in _new_model_covers(disk_session)] == [0, 1]
        assert disk_session.exec(select(StagingLease)).all() == []
        disk_session.rollback()
        process_storage_delete_intents()
        assert len(unproven) == 1
        assert _images_of_size(tmp_path, 20) == unproven
