"""An archive that cannot be trusted is refused before the first write.

An import takes untrusted input that names filesystem paths. A rejected import is
recoverable, and a half-applied one is not: it leaves rows without files and files
without an owner. So the limits, the names, the manifest, the sidecar and the hash of
every file are checked first.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from sqlmodel import Session, col, select

from app.db.models import (
    File,
    Metadata,
    Model,
    SavedView,
)
from app.modules.ingestion.library_transfer import (
    archive_rules,
    import_preflight,
    library_export,
    library_import,
)
from app.modules.ingestion.library_transfer.manifest import (
    FORMAT,
)
from app.modules.library import provenance
from app.schemas.provenance import CaptureManifestV2
from tests.integration.modules.ingestion.library_transfer._archives import (
    rewrite_manifest,
    rewrite_members,
    rewrite_sidecar,
    seed_library,
)


class TestValidateArchive:
    def test_imports_models_from_older_archive_with_retired_grouping_data(
        self, db_session: Session, tmp_path: Path, auth_headers: dict[str, str]
    ) -> None:
        del auth_headers
        user, _model, _file = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        try:

            def add_legacy_relationships(manifest: dict) -> None:
                manifest["models"][0]["hash"] = "c" * 64
                manifest["models"][0]["name"] = "Imported copy"
                manifest["families"] = [{"export_id": "retired"}]
                manifest["saved_views"] = [
                    {"name": "Old grouped", "filters": {"family_id": 1}},
                    {"name": "Ordinary", "filters": {"direct": False}},
                ]

            rewrite_manifest(archive_path, add_legacy_relationships)
            result = library_import.import_archive(db_session, archive_path, user)

            assert result["created_models"] == 1
            assert (
                db_session.exec(select(Model.name).where(Model.hash == "c" * 64)).one()
                == "Imported copy"
            )
            assert db_session.exec(select(SavedView.name)).all() == ["Ordinary"]
        finally:
            archive_path.unlink(missing_ok=True)

    def test_reads_a_number_that_json_cannot_hold_as_missing(
        self, db_session: Session, tmp_path: Path, auth_headers: dict[str, str]
    ) -> None:
        user, _, _ = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        try:

            def _measure_nothing(manifest: dict) -> None:
                manifest["models"][0]["hash"] = "c" * 64
                [artifact] = manifest["models"][0]["artifacts"]
                artifact["metadata"]["bbox_x_mm"] = float("nan")
                artifact["metadata"]["bbox_y_mm"] = float("inf")

            rewrite_manifest(archive_path, _measure_nothing)
            library_import.import_archive(db_session, archive_path, user)

            assert db_session.exec(
                select(Metadata.bbox_x_mm, Metadata.bbox_y_mm, Metadata.bbox_z_mm)
                .join(File, col(File.id) == Metadata.file_id)
                .join(Model, col(Model.id) == File.model_id)
                .where(Model.hash == "c" * 64)
            ).all() == [(None, None, 20)]
        finally:
            archive_path.unlink(missing_ok=True)

    def test_library_import_rejects_corrupt_blob(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path
    ) -> None:
        user, _, _ = seed_library(db_session, tmp_path)
        source = library_export.create_archive(db_session, user)
        corrupt = tmp_path / "corrupt.zip"
        with (
            zipfile.ZipFile(source) as original,
            zipfile.ZipFile(corrupt, "w") as output,
        ):
            for info in original.infolist():
                data = original.read(info.filename)
                output.writestr(
                    info, b"corrupt" if info.filename.startswith("blobs/") else data
                )
        with pytest.raises(ValueError, match="archive_blob_hash_mismatch"):
            library_import.import_archive(db_session, corrupt, user)
        source.unlink(missing_ok=True)

    def test_library_import_rejects_absolute_original_filename_before_writes(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path
    ) -> None:
        user, _, _ = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        escaped = tmp_path / "outside.stl"
        try:

            def _absolute_filename(manifest: dict) -> None:
                manifest["models"][0]["hash"] = "c" * 64
                manifest["models"][0]["artifacts"][0]["original_filename"] = str(
                    escaped
                )

            rewrite_manifest(archive_path, _absolute_filename)
            with pytest.raises(ValueError, match="portable_manifest_invalid"):
                library_import.import_archive(db_session, archive_path, user)

            assert not escaped.exists()
            assert (
                db_session.exec(select(Model).where(Model.hash == "c" * 64)).first()
                is None
            )
        finally:
            archive_path.unlink(missing_ok=True)

    def test_library_import_rejects_wrong_format(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path
    ) -> None:
        user, _, _ = seed_library(db_session, tmp_path)
        wrong_format = tmp_path / "wrong-format.zip"
        with zipfile.ZipFile(wrong_format, "w") as archive:
            archive.writestr(
                "manifest.json",
                json.dumps({"format": "some-other-format-v9", "models": []}),
            )

        with pytest.raises(ValueError, match="portable_manifest_invalid"):
            library_import.import_archive(db_session, wrong_format, user)

    def test_library_import_rejects_a_manifest_nested_past_the_stack(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path
    ) -> None:
        user, _, _ = seed_library(db_session, tmp_path)
        nested = tmp_path / "nested.zip"
        with zipfile.ZipFile(nested, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", "[" * 200_000 + "]" * 200_000)

        with pytest.raises(ValueError, match="portable_manifest_invalid"):
            library_import.import_archive(db_session, nested, user)

    def test_library_import_hashes_artifact_members_without_zipfile_read(
        self,
        db_session: Session,
        auth_headers: dict[str, str],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        user, _, _ = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        original_read = zipfile.ZipFile.read

        def _guarded_read(self, name, *args, **kwargs):
            filename = name.filename if isinstance(name, zipfile.ZipInfo) else str(name)
            if filename.startswith("blobs/"):
                raise AssertionError("Artifact validation must stream ZIP members")
            return original_read(self, name, *args, **kwargs)

        monkeypatch.setattr(zipfile.ZipFile, "read", _guarded_read)
        try:
            result = library_import.import_archive(db_session, archive_path, user)
            assert result["skipped_files"] == 1
        finally:
            archive_path.unlink(missing_ok=True)

    def test_library_import_rejects_empty_captured_sidecar_value(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path
    ) -> None:
        user, _model, file_row = seed_library(db_session, tmp_path)
        capture = CaptureManifestV2.from_dict(
            {
                "schema_version": 2,
                "kind": "model_files",
                "source": {
                    "provider": "printables",
                    "canonical_url": "https://printables.com/model/strict-captured",
                    "source_item_id": "strict-captured",
                    "source_revision": None,
                    "adapter_version": "adapter-1",
                    "fields": {"title": {"value": "Captured", "origin": "confirmed"}},
                },
                "files": [
                    {
                        "id": "strict-captured:cube",
                        "name": "cube.stl",
                        "file_type": "stl",
                        "size": file_row.size_bytes,
                    }
                ],
                "selected_ids": ["strict-captured:cube"],
            }
        )
        provenance.attach_existing_artifact(
            db_session,
            file_row,
            provenance.ProvenanceContext(
                manifest=capture,
                source_file_id="strict-captured:cube",
                source_filename="cube.stl",
                blob_sha256=file_row.sha256,
            ),
        )
        db_session.commit()
        archive_path = library_export.create_archive(db_session, user)
        try:
            rewrite_sidecar(
                archive_path,
                lambda sidecar: sidecar["models"][0]["sources"][0]["fields"][0].update(
                    {"captured_value": ""}
                ),
            )
            with pytest.raises(ValueError, match="portable_provenance_invalid"):
                library_import.import_archive(db_session, archive_path, user)
        finally:
            archive_path.unlink(missing_ok=True)

    def test_library_import_caps_manifest_before_materializing_it(
        self,
        db_session: Session,
        auth_headers: dict[str, str],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        user, _, _ = seed_library(db_session, tmp_path)
        archive_path = tmp_path / "large-manifest.zip"
        manifest = json.dumps({"format": FORMAT, "models": []}) + " " * 4096
        with zipfile.ZipFile(
            archive_path, "w", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            archive.writestr("manifest.json", manifest)
        monkeypatch.setattr(archive_rules, "MAX_MANIFEST_BYTES", 1024)

        with pytest.raises(ValueError, match="portable_manifest_invalid"):
            library_import.import_archive(db_session, archive_path, user)

    def test_library_import_rejects_missing_manifest(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path
    ) -> None:
        user, _, _ = seed_library(db_session, tmp_path)
        no_manifest = tmp_path / "no-manifest.zip"
        with zipfile.ZipFile(no_manifest, "w") as archive:
            archive.writestr("readme.txt", b"nothing to see here")

        with pytest.raises(ValueError, match="portable_manifest_invalid"):
            library_import.import_archive(db_session, no_manifest, user)

    def test_library_import_rejects_archive_too_large(
        self,
        db_session: Session,
        auth_headers: dict[str, str],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        user, _, _ = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        try:
            monkeypatch.setattr(archive_rules, "MAX_ENTRIES", 1)
            with pytest.raises(ValueError, match="archive_too_large"):
                library_import.import_archive(db_session, archive_path, user)
        finally:
            archive_path.unlink(missing_ok=True)

    def test_refuses_an_archive_that_unpacks_over_the_cap(
        self,
        db_session: Session,
        auth_headers: dict[str, str],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        user, _, _ = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        with zipfile.ZipFile(archive_path) as archive:
            unpacked = sum(info.file_size for info in archive.infolist())
        monkeypatch.setattr(archive_rules, "MAX_UNCOMPRESSED", unpacked - 1)

        with pytest.raises(ValueError, match="archive_too_large"):
            library_import.import_archive(db_session, archive_path, user)

    def test_refuses_a_file_altered_at_the_same_size(
        self,
        db_session: Session,
        auth_headers: dict[str, str],
        tmp_path: Path,
    ) -> None:
        user, _, _ = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        rewrite_members(
            archive_path,
            lambda name, data: data[::-1] if name.startswith("blobs/") else data,
        )

        with pytest.raises(ValueError, match="archive_blob_hash_mismatch"):
            library_import.import_archive(db_session, archive_path, user)

    @pytest.mark.filterwarnings("ignore:Duplicate name:UserWarning")
    @pytest.mark.parametrize("document", ["manifest.json", "provenance.json"])
    def test_refuses_an_archive_that_repeats_a_document(
        self,
        db_session: Session,
        auth_headers: dict[str, str],
        tmp_path: Path,
        document: str,
    ) -> None:
        user, _, _ = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        with zipfile.ZipFile(archive_path, "a") as archive:
            archive.writestr(document, archive.read(document))

        with pytest.raises(ValueError, match="portable_manifest_invalid"):
            library_import.import_archive(db_session, archive_path, user)

    def test_refuses_provenance_of_a_model_it_does_not_carry(
        self,
        db_session: Session,
        auth_headers: dict[str, str],
        tmp_path: Path,
    ) -> None:
        user, _, _ = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        rewrite_sidecar(
            archive_path,
            lambda sidecar: sidecar["models"].append(
                {"model_source_id": 999, "sources": []}
            ),
        )

        with (
            zipfile.ZipFile(archive_path) as archive,
            pytest.raises(ValueError, match="portable_provenance_invalid"),
        ):
            import_preflight.validate_archive(archive)

    def test_refuses_a_provenance_sidecar_over_the_cap(
        self,
        db_session: Session,
        auth_headers: dict[str, str],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        user, _, _ = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        monkeypatch.setattr(archive_rules, "MAX_MANIFEST_BYTES", 64 * 1024)
        rewrite_members(
            archive_path,
            lambda name, data: (
                data + b" " * 64 * 1024 if name == "provenance.json" else data
            ),
        )

        with pytest.raises(ValueError, match="portable_provenance_invalid"):
            library_import.import_archive(db_session, archive_path, user)

    def test_library_import_rejects_unsafe_archive_path(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path
    ) -> None:
        user, _, _ = seed_library(db_session, tmp_path)
        malicious = tmp_path / "malicious.zip"
        with zipfile.ZipFile(malicious, "w") as archive:
            archive.writestr(
                "manifest.json",
                json.dumps({"format": FORMAT, "models": []}),
            )
            archive.writestr("../../etc/evil.txt", b"pwned")

        with pytest.raises(ValueError, match="unsafe_archive_path"):
            library_import.import_archive(db_session, malicious, user)

    @pytest.mark.parametrize(
        "mutate",
        [
            lambda sidecar: sidecar["models"][0]["sources"][0]["artifact_links"][
                0
            ].update({"artifact_source_id": 999}),
            lambda sidecar: sidecar["models"][0]["sources"][0]["artifact_links"][
                0
            ].update({"blob_sha256": "0" * 64}),
            lambda sidecar: sidecar["models"][0]["sources"][0]["artifact_links"][
                0
            ].update({"source_filename": "../escape.stl"}),
        ],
    )
    def test_library_import_rejects_invalid_provenance_sidecar_before_writes(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path, mutate
    ) -> None:
        user, _model, file_row = seed_library(db_session, tmp_path)
        capture = CaptureManifestV2.from_dict(
            {
                "schema_version": 2,
                "kind": "model_files",
                "source": {
                    "provider": "printables",
                    "canonical_url": "https://printables.com/model/42",
                    "source_item_id": "42",
                    "source_revision": None,
                    "adapter_version": "adapter-1",
                    "fields": {},
                },
                "files": [
                    {
                        "id": "42:cube",
                        "name": "cube.stl",
                        "file_type": "stl",
                        "size": file_row.size_bytes,
                    }
                ],
                "selected_ids": ["42:cube"],
            }
        )
        provenance.attach_existing_artifact(
            db_session,
            file_row,
            provenance.ProvenanceContext(
                manifest=capture,
                source_file_id="42:cube",
                source_filename="cube.stl",
                blob_sha256=file_row.sha256,
            ),
        )
        db_session.commit()
        archive_path = library_export.create_archive(db_session, user)
        try:
            rewrite_sidecar(archive_path, mutate)
            with pytest.raises(ValueError, match="portable_provenance_invalid"):
                library_import.import_archive(db_session, archive_path, user)
        finally:
            archive_path.unlink(missing_ok=True)
