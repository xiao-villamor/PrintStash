"""An exported sidecar carries the provenance that an import can restore.

Each source travels with its latest capture and with the overrides of its user, also
for a field that no provider captured. The cost depends on the number of sources and
not on how long their capture history is.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from printstash_core.imports import CaptureManifestV3
from sqlalchemy import delete
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    ArtifactProvenanceLink,
    File,
    FileType,
    Model,
    ModelProvenanceField,
    ModelProvenanceSource,
    ProvenanceCapture,
    User,
)
from app.modules.ingestion.library_transfer import (
    archive_rules,
    import_preflight,
    library_export,
    library_import,
    provenance_contexts,
    provenance_sidecar,
)
from app.modules.library import provenance
from app.modules.media.source_cover_processing import process_source_cover_upload
from app.modules.storage.storage_backend.runtime import get_backend
from app.schemas.provenance import CaptureManifestV2
from tests.factories import build_file, publish_source_cover
from tests.factories.capture import capture_source
from tests.integration.modules.ingestion.library_transfer._archives import (
    rewrite_manifest,
    seed_library,
)


def _image(color: str) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(buffer, "PNG")
    return buffer.getvalue()


def _capture(
    session: Session,
    file_row: File,
    *offered: str,
    title: str = "Captured",
    revision: str | None = None,
    entry: str | None = None,
    keep_fields: bool = False,
    profiled: tuple[str, ...] = (),
    page: str = "42",
    by_url: bool = False,
    description: str | None = None,
) -> ModelProvenanceSource:
    """Link the first of the ``offered`` files of a page to the Artifact."""
    manifest = CaptureManifestV3.from_dict(
        {
            "schema_version": 3,
            "kind": "model_files",
            "source": capture_source(
                provider="printables",
                canonical_url=f"https://www.printables.com/model/{page}",
                source_item_id=None if by_url else page,
                source_revision=revision,
                fields={
                    name: {"value": value, "origin": "confirmed"}
                    for name, value in (("title", title), ("description", description))
                    if value is not None
                },
            ),
            "files": [
                {"id": name, "name": f"{name}.stl", "file_type": "stl", "size": 1}
                for name in offered
            ],
            "selected_ids": list(offered),
            "profiles": {
                name: {"id": name, "name": name, "origin": "provider"}
                for name in profiled
            },
        }
    )
    context = provenance.ProvenanceContext(
        manifest=manifest,
        source_file_id=offered[0],
        source_filename=f"{offered[0]}.stl",
        container_entry_path=entry,
        blob_sha256=file_row.sha256,
    )
    if keep_fields:
        link = provenance.attach_existing_artifact(session, file_row, context).link
    else:
        link = provenance.attach_ingested_artifact(session, file_row, context).link
    session.commit()
    assert link is not None
    return session.get_one(ModelProvenanceSource, link.provenance_source_id)


def _stored_files(
    session: Session, model: Model, tmp_path: Path, count: int
) -> list[File]:
    """More Artifacts of the Model, whose bytes are in the store."""
    files = []
    for number in range(count):
        blob = tmp_path / "files" / f"lid-{number}.stl"
        blob.write_bytes(f"solid lid {number}".encode())
        files.append(
            build_file(
                session,
                model,
                path=str(blob),
                filename=blob.name,
                file_type=FileType.STL,
                size_bytes=blob.stat().st_size,
                sha256=hashlib.sha256(blob.read_bytes()).hexdigest(),
                version=number + 2,
            )
        )
    return files


def _links_after_import(
    session: Session, archive_path: Path, user: User
) -> list[tuple[str, str | None]]:
    """Import the archive as a new Model, and return its links by file and ZIP entry.

    A link belongs to one Artifact, so the originals give theirs up.
    """
    rewrite_manifest(
        archive_path,
        lambda manifest: manifest["models"][0].update({"hash": "e" * 64}),
        strip_provenance=False,
    )
    session.exec(delete(ArtifactProvenanceLink))
    session.commit()
    library_import.import_archive(session, archive_path, user)
    rows = session.exec(
        select(File.original_filename, ArtifactProvenanceLink.container_entry_path)
        .join(ArtifactProvenanceLink, ArtifactProvenanceLink.file_id == File.id)
        .order_by(File.version)
    ).all()
    return [(filename, entry) for filename, entry in rows]


def _only_one_file_of_the_page(session: Session, file_row: File, other: File) -> None:
    _capture(session, file_row, "cube", "lid")


def _another_file_in_trash(session: Session, file_row: File, other: File) -> None:
    _capture(session, file_row, "cube", "lid")
    _capture(session, other, "lid", "cube")
    other.deleted_at = utcnow()
    session.add(other)
    session.commit()


def _page_captured_again(session: Session, file_row: File, other: File) -> None:
    """The latest capture does not name the file that came first."""
    _capture(session, file_row, "cube")
    _capture(session, other, "lid")


def _earlier_capture_seen_again(session: Session, file_row: File, other: File) -> None:
    """The fields are those of the first capture, and the second is the newest."""
    _capture(session, file_row, "cube")
    _capture(session, file_row, "cube", title="Renamed")
    _capture(session, file_row, "cube")


def _library_kept_its_own_fields(session: Session, file_row: File, other: File) -> None:
    _capture(session, file_row, "cube")
    _capture(session, file_row, "cube", title="Renamed", keep_fields=True)


class TestBuildProvenance:
    @pytest.mark.parametrize(
        "arrange",
        [
            _only_one_file_of_the_page,
            _another_file_in_trash,
            _page_captured_again,
            _earlier_capture_seen_again,
            _library_kept_its_own_fields,
        ],
    )
    def test_describes_a_source_that_its_latest_capture_no_longer_fits(
        self, db_session, auth_headers, tmp_path, caplog, arrange
    ):
        user, model, file_row = seed_library(db_session, tmp_path)
        (other,) = _stored_files(db_session, model, tmp_path, 1)
        arrange(db_session, file_row, other)

        archive_path = library_export.create_archive(db_session, user)

        with zipfile.ZipFile(archive_path) as archive:
            contexts = import_preflight.validate_archive(archive).contexts
        ((context, _overrides),) = contexts[(model.id, file_row.id)]
        assert context.source_file_id == "cube"
        source = context.manifest.source
        assert source.canonical_url == "https://www.printables.com/model/42"
        assert source.fields["title"].value == "Captured"
        assert {file.id for file in context.manifest.files} == {
            linked.source_file_id for ((linked, _),) in contexts.values()
        }
        assert "1 provenance sources changed to fit the archive" in caplog.text

    def test_keeps_the_profiles_of_the_exported_files_only(
        self, db_session, auth_headers, tmp_path
    ):
        user, _, file_row = seed_library(db_session, tmp_path)
        _capture(db_session, file_row, "cube", "lid", profiled=("cube", "lid"))

        archive_path = library_export.create_archive(db_session, user)

        with zipfile.ZipFile(archive_path) as archive:
            contexts = import_preflight.validate_archive(archive).contexts
        (((context, _overrides),),) = contexts.values()
        assert set(context.manifest.profiles) == {"cube"}

    @pytest.mark.parametrize(
        "unreadable",
        [
            pytest.param({"entry": "../escape.stl"}, id="unsafe-entry-path"),
            pytest.param({"revision": "r1"}, id="older-revision"),
        ],
    )
    def test_reports_a_source_that_no_import_could_read(
        self, db_session, auth_headers, tmp_path, caplog, unreadable
    ):
        user, model, file_row = seed_library(db_session, tmp_path)
        _capture(db_session, file_row, "cube", **unreadable)
        source = db_session.exec(select(ModelProvenanceSource)).one()
        source.source_revision = None
        db_session.add(source)
        db_session.commit()

        archive_path = library_export.create_archive(db_session, user)

        with zipfile.ZipFile(archive_path) as archive:
            validated = import_preflight.validate_archive(archive)
        assert validated.contexts == {}
        assert [row.name for row in validated.manifest.models] == [model.name]
        assert "1 sources left out, 1 file links left out" in caplog.text

    @pytest.mark.parametrize("long_text", [False, True], ids=["repeated", "bare"])
    def test_carries_the_link_of_every_file_unpacked_from_one_zip(
        self, db_session, auth_headers, tmp_path, caplog, monkeypatch, long_text
    ):
        """They share the id of the ZIP. A long text is not repeated for each of them."""
        user, model, first = seed_library(db_session, tmp_path)
        files = [first, *_stored_files(db_session, model, tmp_path, 3)]
        description = "x" * 20_000 if long_text else None
        for number, file_row in enumerate(files):
            source = _capture(
                db_session,
                file_row,
                "parts",
                entry=f"in/{number}.stl",
                description=description,
            )
        if long_text:
            monkeypatch.setattr(archive_rules, "MAX_MANIFEST_BYTES", 60_000)

        archive_path = library_export.create_archive(db_session, user)

        assert "library export:" not in caplog.text
        assert _links_after_import(db_session, archive_path, user) == [
            (file_row.original_filename, f"in/{number}.stl")
            for number, file_row in enumerate(files)
        ]
        imported = db_session.exec(
            select(ModelProvenanceSource).where(ModelProvenanceSource.id != source.id)
        ).one()
        fields = db_session.exec(
            select(ModelProvenanceField).where(
                ModelProvenanceField.provenance_source_id == imported.id,
                ModelProvenanceField.field_name == "description",
            )
        ).all()
        assert [json.loads(row.captured_value_json) for row in fields] == (
            [description] if description else []
        )

    def test_merges_a_page_whose_file_was_linked_two_ways(
        self, db_session, auth_headers, tmp_path, caplog
    ):
        """The archive says the link once, so the page must be one source in it."""
        user, _, file_row = seed_library(db_session, tmp_path)
        with_id = _capture(db_session, file_row, "cube")
        by_url = _capture(db_session, file_row, "cube", by_url=True)
        for source, colors in ((with_id, ["red"]), (by_url, ["blue", "green"])):
            for position, color in enumerate(colors):
                publish_source_cover(
                    db_session,
                    get_backend(),
                    provenance_source_id=source.id,
                    actor_id=user.id,
                    data=_image(color),
                    content_type="image/png",
                    position=position,
                )
                db_session.commit()
        for source, field, value in (
            (by_url, "title", "Mine"),
            (by_url, "license_code", "Lost to the other"),
            (with_id, "license_code", "MIT"),
        ):
            provenance.set_user_override(
                db_session,
                provenance_source_id=source.id,
                field_name=field,
                value=value,
            )
        db_session.commit()

        archive_path = library_export.create_archive(db_session, user)

        with zipfile.ZipFile(archive_path) as archive:
            contexts = import_preflight.validate_archive(archive).contexts
            (portable,) = json.loads(archive.read("provenance.json"))["models"][0][
                "sources"
            ]
        assert portable["source_item_id"] == "42"
        (((_context, overrides),),) = contexts.values()
        assert overrides == {"title": "Mine", "license_code": "MIT"}
        assert [
            image["sha256"]
            for _, image in sorted(
                provenance_sidecar.source_images(portable), key=lambda item: item[0]
            )
        ] == [
            hashlib.sha256(
                process_source_cover_upload(_image(color), "image/png").data
            ).hexdigest()
            for color in ("red", "blue", "green")
        ]
        assert "1 provenance sources changed to fit the archive" in caplog.text

    def test_states_once_a_link_that_the_library_holds_twice(
        self, db_session, auth_headers, tmp_path, caplog
    ):
        """A page that gained its item id is one source with the link of each capture."""
        user, model, file_row = seed_library(db_session, tmp_path)
        by_url = _capture(db_session, file_row, "cube", by_url=True)
        assert _capture(db_session, file_row, "cube").id == by_url.id
        assert len(db_session.exec(select(ArtifactProvenanceLink)).all()) == 2

        archive_path = library_export.create_archive(db_session, user)

        with zipfile.ZipFile(archive_path) as archive:
            contexts = import_preflight.validate_archive(archive).contexts
        assert [len(linked) for linked in contexts.values()] == [1]
        assert "library export:" not in caplog.text

    def test_reports_a_link_that_two_pages_state_alike(
        self, db_session, auth_headers, tmp_path, caplog
    ):
        """The second page keeps its other file, and travels with that one."""
        user, model, first = seed_library(db_session, tmp_path)
        (second,) = _stored_files(db_session, model, tmp_path, 1)
        _capture(db_session, first, "cube")
        _capture(db_session, first, "cube", "lid", page="43")
        _capture(db_session, second, "lid", "cube", page="43")

        archive_path = library_export.create_archive(db_session, user)

        with zipfile.ZipFile(archive_path) as archive:
            contexts = import_preflight.validate_archive(archive).contexts
        assert {
            file_id: [context.manifest.source.source_item_id for context, _ in linked]
            for (_, file_id), linked in contexts.items()
        } == {first.id: ["42"], second.id: ["43"]}
        assert "0 sources left out, 1 file links left out" in caplog.text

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

    @pytest.mark.usefixtures("no_planner_statistics")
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
        make_artifact_link(file, source, source_file_id="cube")

        def snapshot(tag: str) -> dict[str, Any]:
            content = {
                "provider": source.provider,
                "canonical_url": source.canonical_url,
                "source_item_id": source.source_item_id,
                "source_revision": None,
                "tags": [tag],
                "fields": {},
                "files": [
                    {
                        "source_selection_id": "cube",
                        "source_file_id": "cube",
                        "source_filename": file.original_filename,
                    }
                ],
            }
            digest = provenance_contexts.snapshot_digest(content)
            return {"snapshot": content, "snapshot_sha256": digest}

        instructions = []
        for i in range(256):
            capture = make_capture(source, **snapshot(f"version-{i}"))
            if i not in (7, 255):
                continue
            make_capture(
                source, **snapshot(f"tied-{i}"), captured_at=capture.captured_at
            )
            with sqlite_work(db_session, exact=True) as work:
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
