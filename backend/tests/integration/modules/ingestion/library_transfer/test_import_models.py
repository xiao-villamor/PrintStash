"""Imported Models bring their tags, provenance and files, and merge into what exists.

The archive's slug and paths are never trusted. A Model or file that the library
already has gains what the archive adds and loses nothing, and each file is reported
after it is committed.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest
from printstash_core.mesh.measurements import (
    VolumeLegacyUnassessed,
    VolumeMeasured,
    VolumeUnavailable,
    VolumeUnavailableCause,
    encode_volume,
)
from sqlmodel import Session, select

from app.core.errors import OperationError
from app.db.models import (
    ArtifactProvenanceLink,
    CollectionTagLink,
    File,
    FileTagLink,
    FileType,
    Metadata,
    Model,
    ModelProvenanceField,
    ModelProvenanceSource,
    Tag,
)
from app.modules.ingestion.library_transfer import (
    library_export,
    library_import,
)
from app.modules.library import provenance, trash
from app.schemas.provenance import CaptureManifestV2
from tests.factories import (
    build_collection,
    build_file,
    build_model,
    build_tag,
    build_user,
    tag_collection,
    tag_file,
)
from tests.factories.capture import capture_source
from tests.integration.modules.ingestion.library_transfer._archives import (
    rewrite_manifest,
    seed_library,
)


class TestImportModels:
    def test_reports_file_progress_before_import_completes(
        self, db_session: Session, tmp_path: Path, auth_headers: dict[str, str]
    ) -> None:
        del auth_headers
        user, _model, _file = seed_library(db_session, tmp_path)
        second_model = build_model(db_session, name="Second cube", slug="second-cube")
        second_blob = tmp_path / "files" / "second-cube" / "v1" / "second.stl"
        second_blob.parent.mkdir(parents=True)
        second_blob.write_bytes(b"solid second\nendsolid second\n")
        build_file(
            db_session,
            second_model,
            path=str(second_blob),
            filename="second.stl",
            file_type=FileType.STL,
            size_bytes=second_blob.stat().st_size,
            sha256=hashlib.sha256(second_blob.read_bytes()).hexdigest(),
        )
        archive_path = library_export.create_archive(db_session, user)
        updates: list[tuple[int, int, int, int, str | None]] = []
        try:
            library_import.import_archive(
                db_session,
                archive_path,
                user,
                progress=lambda *counts: updates.append(counts),
            )
            assert updates == [
                (0, 2, 0, 0, None),
                (1, 2, 0, 1, "cube.stl"),
                (2, 2, 0, 2, "second.stl"),
            ]
        finally:
            archive_path.unlink(missing_ok=True)

    def test_reports_created_file_as_it_is_imported(
        self, db_session: Session, tmp_path: Path, auth_headers: dict[str, str]
    ) -> None:
        del auth_headers
        user, _model, _file = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        updates: list[tuple[int, int, int, int, str | None]] = []
        try:

            def change_model(manifest: dict) -> None:
                manifest["models"][0]["hash"] = "c" * 64

            rewrite_manifest(archive_path, change_model)
            library_import.import_archive(
                db_session,
                archive_path,
                user,
                progress=lambda *counts: updates.append(counts),
            )
            assert updates == [(0, 1, 0, 0, None), (1, 1, 1, 0, "cube.stl")]
        finally:
            archive_path.unlink(missing_ok=True)

    def test_entity_tags_survive_a_portable_archive_round_trip(
        self,
        db_session: Session,
        tmp_path: Path,
        auth_headers: dict[str, str],
    ) -> None:
        user, model, artifact = seed_library(db_session, tmp_path)
        collection = build_collection(db_session, "Portable shelf")
        model.collection_id = collection.id
        db_session.add(model)
        collection_tag = build_tag(db_session, "Workshop")
        artifact_tag = build_tag(db_session, "Painted")
        tag_collection(db_session, collection, collection_tag)
        tag_file(db_session, artifact, artifact_tag)
        archive_path = library_export.create_archive(db_session, user)
        try:
            rewrite_manifest(
                archive_path,
                lambda manifest: manifest["models"][0].update(
                    {"hash": "b" * 64, "name": "Imported tagged copy"}
                ),
            )

            library_import.import_archive(db_session, archive_path, user)

            imported = db_session.exec(
                select(Model).where(Model.hash == "b" * 64)
            ).one()
            imported_file = db_session.exec(
                select(File).where(File.model_id == imported.id)
            ).one()
            collection_names = db_session.exec(
                select(Tag.name)
                .join(CollectionTagLink, CollectionTagLink.tag_id == Tag.id)
                .where(CollectionTagLink.collection_id == imported.collection_id)
            ).all()
            file_names = db_session.exec(
                select(Tag.name)
                .join(FileTagLink, FileTagLink.tag_id == Tag.id)
                .where(FileTagLink.file_id == imported_file.id)
            ).all()
            assert collection_names == ["Workshop"]
            assert file_names == ["Painted"]
        finally:
            archive_path.unlink(missing_ok=True)

    def test_reimport_merges_entity_tags_into_existing_rows(
        self,
        db_session: Session,
        tmp_path: Path,
        auth_headers: dict[str, str],
    ) -> None:
        user, model, artifact = seed_library(db_session, tmp_path)
        collection = build_collection(db_session, "Portable merge shelf")
        model.collection_id = collection.id
        db_session.add(model)
        tag_collection(db_session, collection, build_tag(db_session, "Workshop"))
        tag_file(db_session, artifact, build_tag(db_session, "Painted"))
        archive_path = library_export.create_archive(db_session, user)
        try:

            def prepare_copy(manifest: dict) -> None:
                portable = manifest["models"][0]
                portable.update({"hash": "c" * 64, "name": "Merge target"})

            rewrite_manifest(archive_path, prepare_copy)
            library_import.import_archive(db_session, archive_path, user)

            def add_tags(manifest: dict) -> None:
                portable = manifest["models"][0]
                portable["collection_tags"].append("Shared")
                portable["artifacts"][0]["tags"].append("Retrofitted")

            rewrite_manifest(archive_path, add_tags)
            result = library_import.import_archive(db_session, archive_path, user)

            imported = db_session.exec(
                select(Model).where(Model.hash == "c" * 64)
            ).one()
            imported_file = db_session.exec(
                select(File).where(File.model_id == imported.id)
            ).one()
            collection_names = set(
                db_session.exec(
                    select(Tag.name)
                    .join(CollectionTagLink, CollectionTagLink.tag_id == Tag.id)
                    .where(CollectionTagLink.collection_id == imported.collection_id)
                ).all()
            )
            file_names = set(
                db_session.exec(
                    select(Tag.name)
                    .join(FileTagLink, FileTagLink.tag_id == Tag.id)
                    .where(FileTagLink.file_id == imported_file.id)
                ).all()
            )
            assert result["skipped_files"] == 1
            assert collection_names == {"Workshop", "Shared"}
            assert file_names == {"Painted", "Retrofitted"}
        finally:
            archive_path.unlink(missing_ok=True)

    def test_library_import_creates_collection_from_manifest_path(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path
    ) -> None:
        """Collection paths are slugified on resolve-or-create, not preserved verbatim."""
        user, model, _file_row = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        try:

            def _new_identity_with_collection(manifest: dict) -> None:
                manifest["models"][0]["hash"] = "e" * 64
                manifest["models"][0]["slug"] = "calibration-cube-vases"
                manifest["models"][0]["collection"] = "Vases/Tall"

            rewrite_manifest(archive_path, _new_identity_with_collection)

            library_import.import_archive(db_session, archive_path, user)

            from app.db.models import Collection

            new_model = db_session.exec(
                select(Model).where(Model.hash == "e" * 64)
            ).one()
            assert new_model.collection_id is not None
            new_collection = db_session.get(Collection, new_model.collection_id)
            assert new_collection is not None and new_collection.path == "vases/tall"
        finally:
            archive_path.unlink(missing_ok=True)

    def test_library_import_ignores_absolute_manifest_slug(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path
    ) -> None:
        user, _, _ = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        escaped = tmp_path / "outside-vault"
        try:

            def _absolute_slug(manifest: dict) -> None:
                manifest["models"][0]["hash"] = "d" * 64
                manifest["models"][0]["slug"] = str(escaped)

            rewrite_manifest(archive_path, _absolute_slug)
            result = library_import.import_archive(db_session, archive_path, user)

            assert result["created_files"] == 1
            assert not escaped.exists()
            imported = db_session.exec(
                select(Model).where(Model.hash == "d" * 64)
            ).one()
            assert imported.slug != str(escaped)
            artifact = db_session.exec(
                select(File).where(File.model_id == imported.id)
            ).one()
            assert Path(artifact.path).is_relative_to(tmp_path / "files")
        finally:
            archive_path.unlink(missing_ok=True)

    def test_library_import_restores_provenance_into_new_model(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path
    ) -> None:
        """The archive is imported into an independent vault, simulated by removing the
        link: a real second vault has no global import-key collision.
        """
        user, model, file_row = seed_library(db_session, tmp_path)
        capture = CaptureManifestV2.from_dict(
            {
                "schema_version": 2,
                "kind": "model_files",
                "source": {
                    "provider": "printables",
                    "canonical_url": "https://printables.com/model/portable-roundtrip-42",
                    "source_item_id": "portable-roundtrip-42",
                    "source_revision": "r1",
                    "adapter_version": "adapter-1",
                    "fields": {"title": {"value": "Captured", "origin": "confirmed"}},
                },
                "files": [
                    {
                        "id": "portable-roundtrip-42:cube",
                        "name": "cube.stl",
                        "file_type": "stl",
                        "size": file_row.size_bytes,
                    }
                ],
                "selected_ids": ["portable-roundtrip-42:cube"],
            }
        )
        provenance.attach_existing_artifact(
            db_session,
            file_row,
            provenance.ProvenanceContext(
                manifest=capture,
                source_file_id="portable-roundtrip-42:cube",
                source_filename="cube.stl",
                blob_sha256=file_row.sha256,
            ),
            imported_overrides={"title": "Local"},
        )
        db_session.commit()
        archive_path = library_export.create_archive(db_session, user)
        try:
            db_session.delete(
                db_session.exec(
                    select(ArtifactProvenanceLink).where(
                        ArtifactProvenanceLink.file_id == file_row.id
                    )
                ).one()
            )
            db_session.delete(
                db_session.exec(
                    select(ModelProvenanceSource).where(
                        ModelProvenanceSource.model_id == model.id
                    )
                ).one()
            )
            db_session.commit()
            rewrite_manifest(
                archive_path,
                lambda manifest: manifest["models"][0].update({"hash": "f" * 64}),
                strip_provenance=False,
            )
            result = library_import.import_archive(db_session, archive_path, user)
            assert result["created_files"] == 1
            imported = db_session.exec(
                select(Model).where(Model.hash == "f" * 64)
            ).one()
            source = db_session.exec(
                select(ModelProvenanceSource).where(
                    ModelProvenanceSource.model_id == imported.id
                )
            ).one()
            assert source.provider == "printables"
            field = db_session.exec(
                select(ModelProvenanceField).where(
                    ModelProvenanceField.provenance_source_id == source.id
                )
            ).one()
            assert json.loads(field.user_value_json) == "Local"
        finally:
            archive_path.unlink(missing_ok=True)

    def test_an_overlapping_library_keeps_the_existing_provenance_link(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path
    ) -> None:
        """The other library filed the same download under a Model of its own."""
        user, _, file_row = seed_library(db_session, tmp_path)
        link = provenance.attach_existing_artifact(
            db_session,
            file_row,
            provenance.ProvenanceContext(
                manifest=CaptureManifestV2.from_dict(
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
                ),
                source_file_id="part",
                source_filename="cube.stl",
                blob_sha256=file_row.sha256,
            ),
        ).link
        db_session.commit()
        archive_path = library_export.create_archive(db_session, user)
        rewrite_manifest(
            archive_path,
            lambda manifest: manifest["models"][0].update({"hash": "f" * 64}),
            strip_provenance=False,
        )

        first = library_import.import_archive(db_session, archive_path, user)
        second = library_import.import_archive(db_session, archive_path, user)

        assert (first["created_files"], first["provenance_conflicts"]) == (1, 1)
        assert (second["created_files"], second["skipped_files"]) == (0, 1)
        assert db_session.exec(select(ArtifactProvenanceLink)).all() == [link]
        assert link.file_id == file_row.id
        sources = db_session.exec(select(ModelProvenanceSource)).all()
        assert len({source.model_id for source in sources}) == 2

    def test_leaves_a_model_in_trash_when_the_importer_may_not_restore_it(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path
    ) -> None:
        user, model, _ = seed_library(db_session, tmp_path)
        model.collection_id = build_collection(db_session, "Private").id
        db_session.add(model)
        db_session.commit()
        archive_path = library_export.create_archive(db_session, user)
        trash.soft_delete_model(db_session, model)
        member = build_user(db_session, "member")

        with pytest.raises(OperationError, match="collection_permission_denied"):
            library_import.import_archive(db_session, archive_path, member)

        db_session.refresh(model)
        assert model.deleted_at is not None

    def test_refuses_to_restore_a_model_that_is_being_purged(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path
    ) -> None:
        user, model, _ = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        trash.soft_delete_model(db_session, model)
        model.purge_token = "claimed-by-cleanup"
        db_session.add(model)
        db_session.commit()

        with pytest.raises(RuntimeError, match="resource_purge_in_progress"):
            library_import.import_archive(db_session, archive_path, user)

        db_session.refresh(model)
        assert model.deleted_at is not None
        assert model.purge_token == "claimed-by-cleanup"


class TestImportVolumeEvidence:
    @pytest.mark.parametrize(
        "volume",
        [
            VolumeMeasured(1e-9),
            VolumeUnavailable(VolumeUnavailableCause.INCONSISTENT_WINDING),
            VolumeLegacyUnassessed(500.0),
            VolumeLegacyUnassessed(None),
        ],
    )
    def test_portable_archive_retains_public_volume_evidence(
        self, db_session, auth_headers, tmp_path, volume
    ):
        from app.modules.library.volume_metadata import apply_volume, read_volume

        user, _, artifact = seed_library(db_session, tmp_path)
        metadata = db_session.exec(
            select(Metadata).where(Metadata.file_id == artifact.id)
        ).one()
        apply_volume(metadata, volume)
        db_session.add(metadata)
        db_session.commit()
        archive = library_export.create_archive(db_session, user)
        try:
            with zipfile.ZipFile(archive) as zipped:
                manifest = json.loads(zipped.read("manifest.json"))
            exported = manifest["models"][0]["artifacts"][0]["metadata"]
            assert exported["volume_measurement"] == encode_volume(volume)
            assert not {
                "volume_state",
                "volume_method",
                "volume_unavailable_cause",
                "volume_not_calculated_cause",
            }.intersection(exported)

            def new_identity(payload):
                payload["models"][0]["hash"] = "f" * 64
                payload["models"][0]["slug"] = "volume-imported"

            rewrite_manifest(archive, new_identity)
            result = library_import.import_archive(db_session, archive, user)
            assert result["created_files"] == 1
            imported_model = db_session.exec(
                select(Model).where(Model.hash == "f" * 64)
            ).one()
            imported = db_session.exec(
                select(Metadata)
                .join(File, File.id == Metadata.file_id)
                .where(File.model_id == imported_model.id)
            ).one()
            assert read_volume(imported) == volume
        finally:
            archive.unlink(missing_ok=True)

    @pytest.mark.parametrize("scalar", [None, 0.0, -1.0, 1e-9, 500.0])
    def test_imports_scalar_only_archive_without_certifying_volume(
        self, db_session, auth_headers, tmp_path, scalar
    ):
        from app.modules.library.volume_metadata import read_volume

        user, _, _ = seed_library(db_session, tmp_path)
        archive = library_export.create_archive(db_session, user)
        try:

            def legacy_identity(payload):
                model = payload["models"][0]
                model["hash"] = "e" * 64
                model["slug"] = "legacy-volume-imported"
                facts = model["artifacts"][0]["metadata"]
                facts.pop("volume_measurement")
                facts["volume_mm3"] = scalar

            rewrite_manifest(archive, legacy_identity)
            result = library_import.import_archive(db_session, archive, user)
            assert result["created_files"] == 1
            imported_model = db_session.exec(
                select(Model).where(Model.hash == "e" * 64)
            ).one()
            imported = db_session.exec(
                select(Metadata)
                .join(File, File.id == Metadata.file_id)
                .where(File.model_id == imported_model.id)
            ).one()
            assert read_volume(imported) == VolumeLegacyUnassessed(scalar)
        finally:
            archive.unlink(missing_ok=True)
