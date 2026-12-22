"""An exported sidecar carries the provenance that an import can restore.

Each source travels with its latest capture and with the overrides of its user, also
for a field that no provider captured. The cost depends on the number of sources and
not on how long their capture history is.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from sqlmodel import Session, select

from app.db.models import (
    ArtifactProvenanceLink,
    Model,
    ModelProvenanceField,
    ModelProvenanceSource,
    ProvenanceCapture,
)
from app.modules.ingestion.library_transfer import (
    library_export,
    library_import,
)
from app.modules.library import provenance
from app.schemas.provenance import CaptureManifestV2
from tests.integration.modules.ingestion.library_transfer._archives import (
    rewrite_manifest,
    seed_library,
)


class TestBuildProvenance:
    def test_library_archive_round_trips_override_for_absent_captured_field(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path
    ) -> None:
        """A sparse capture must not serialize its DB compatibility sentinel.

        A separate target vault is simulated in this shared database, by removing the
        link.
        """
        user, model, file_row = seed_library(db_session, tmp_path)
        capture = CaptureManifestV2.from_dict(
            {
                "schema_version": 2,
                "kind": "model_files",
                "source": {
                    "provider": "printables",
                    "canonical_url": "https://www.printables.com/model/absent-title",
                    "source_item_id": "absent-title",
                    "source_revision": None,
                    "adapter_version": "printables-v1",
                    "fields": {},
                },
                "files": [
                    {
                        "id": "absent-title:cube",
                        "name": "cube.stl",
                        "file_type": "stl",
                        "size": file_row.size_bytes,
                    }
                ],
                "selected_ids": ["absent-title:cube"],
            }
        )
        provenance.attach_existing_artifact(
            db_session,
            file_row,
            provenance.ProvenanceContext(
                manifest=capture,
                source_file_id="absent-title:cube",
                source_filename="cube.stl",
                blob_sha256=file_row.sha256,
            ),
            imported_overrides={"title": "Local title"},
        )
        db_session.commit()

        archive_path = library_export.create_archive(db_session, user)
        try:
            with zipfile.ZipFile(archive_path) as archive:
                sidecar = json.loads(archive.read("provenance.json"))
            source = sidecar["models"][0]["sources"][0]
            assert source["fields"] == []
            assert source["overrides"] == [
                {"field_name": "title", "user_value": "Local title"}
            ]
            assert source["latest_capture"]["snapshot"]["fields"] == {}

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
                lambda manifest: manifest["models"][0].update({"hash": "e" * 64}),
                strip_provenance=False,
            )
            result = library_import.import_archive(db_session, archive_path, user)
            assert result["created_files"] == 1
            imported = db_session.exec(
                select(Model).where(Model.hash == "e" * 64)
            ).one()
            imported_source = db_session.exec(
                select(ModelProvenanceSource).where(
                    ModelProvenanceSource.model_id == imported.id
                )
            ).one()
            imported_field = db_session.exec(
                select(ModelProvenanceField).where(
                    ModelProvenanceField.provenance_source_id == imported_source.id,
                    ModelProvenanceField.field_name == "title",
                )
            ).one()
            assert provenance.effective_value(imported_field) == "Local title"
            assert (
                len(
                    db_session.exec(
                        select(ProvenanceCapture).where(
                            ProvenanceCapture.provenance_source_id == imported_source.id
                        )
                    ).all()
                )
                == 1
            )
        finally:
            archive_path.unlink(missing_ok=True)

    def test_library_archive_emits_optional_prevalidated_provenance_sidecar(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path
    ) -> None:
        user, model, file_row = seed_library(db_session, tmp_path)
        capture = CaptureManifestV2.from_dict(
            {
                "schema_version": 2,
                "kind": "model_files",
                "source": {
                    "provider": "printables",
                    "canonical_url": "https://www.printables.com/model/42",
                    "source_item_id": "42",
                    "source_revision": "r1",
                    "adapter_version": "printables-v1",
                    "fields": {"title": {"value": "Captured", "origin": "confirmed"}},
                },
                "files": [
                    {"id": "42:cube", "name": "cube.stl", "file_type": "stl", "size": 1}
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
            imported_overrides={"title": "Local"},
        )
        db_session.commit()

        archive_path = library_export.create_archive(db_session, user)
        try:
            with zipfile.ZipFile(archive_path) as archive:
                assert (
                    json.loads(archive.read("manifest.json"))["format"]
                    == "printstash-library-v2"
                )
                sidecar = json.loads(archive.read("provenance.json"))
            assert sidecar["format"] == "printstash-provenance-v2"
            field = sidecar["models"][0]["sources"][0]["fields"][0]
            assert "overrides" not in sidecar["models"][0]["sources"][0]
            assert field == {
                "field_name": "title",
                "captured_value": "Captured",
                "captured_origin": "confirmed",
                "user_value": "Local",
                "user_override_set": True,
            }
            assert (
                sidecar["models"][0]["sources"][0]["latest_capture"]["adapter_version"]
                == "printables-v1"
            )
            assert sidecar["models"][0]["sources"][0]["latest_capture"][
                "snapshot_sha256"
            ] == provenance.snapshot_sha256(capture)
            assert (
                sidecar["models"][0]["sources"][0]["artifact_links"][0][
                    "source_file_id"
                ]
                == "42:cube"
            )
            assert "actor" not in json.dumps(sidecar).lower()
        finally:
            archive_path.unlink(missing_ok=True)

    def test_archive_latest_snapshot_cost_is_bounded_by_source_count(
        self,
        db_session,
        tmp_path,
        auth_headers,
        make_capture,
        make_provenance_source,
        make_artifact_link,
    ):
        """A restored or imported history can contain identical capture times."""
        from tests.fakes.sqlite_work import sqlite_work

        user, model, file = seed_library(db_session, tmp_path)
        source = make_provenance_source(model)
        make_artifact_link(file, source)
        instructions = []
        for i in range(256):
            capture = make_capture(source, snapshot={"version": i})
            if i not in (7, 255):
                continue
            make_capture(source, snapshot={"tied": i}, captured_at=capture.captured_at)
            with sqlite_work(db_session) as work:
                archive = library_export.create_archive(db_session, user)
            instructions.append(work.instructions)
            try:
                with zipfile.ZipFile(archive) as zipped:
                    sidecar = json.loads(zipped.read("provenance.json"))
                latest = sidecar["models"][0]["sources"][0]["latest_capture"]
                assert latest["snapshot_sha256"] == capture.snapshot_sha256
            finally:
                archive.unlink()
        assert instructions[1] <= instructions[0] + 1000
