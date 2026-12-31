"""Standalone compositions survive a round trip and never replace another one.

A slug can be edited, so an equal slug does not prove that a composition came from this
archive. A malformed part must leave no empty composition behind.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest
from sqlmodel import Session, col, select

from app.db.models import (
    File,
    FileType,
    MultipartModel,
    MultipartModelChoice,
    MultipartModelStar,
    MultipartPart,
)
from app.modules.ingestion.library_transfer import (
    library_export,
    library_import,
)
from app.modules.ingestion.library_transfer.manifest import (
    FORMAT,
    PortableManifest,
)
from app.modules.library import multipart_models
from app.schemas.multipart_models import MultipartPartWrite
from tests.factories import (
    build_file,
    build_model,
    build_multipart_model,
    build_multipart_model_star,
    build_tag,
    tag_multipart_model,
)
from tests.integration.modules.ingestion.library_transfer._archives import (
    rewrite_manifest,
    seed_library,
)


def _with_model_id_choices(manifest: dict) -> None:
    manifest["multipart_models"] = [
        {
            "source_id": 1,
            "name": "Lamp",
            "slug": "lamp",
            "parts": [
                {
                    "name": "Base",
                    "model_source_ids": [manifest["models"][0]["source_id"]],
                }
            ],
        }
    ]


class TestImportCompositions:
    def test_standalone_multipart_archive_round_trip_is_lossless(
        self,
        db_session: Session,
        tmp_path: Path,
        auth_headers: dict[str, str],
    ) -> None:
        del auth_headers
        user, _assembly, _assembly_mesh = seed_library(db_session, tmp_path)
        member = build_model(
            db_session,
            name="Archive handle",
            slug="archive-handle",
            hash="d" * 64,
        )
        member_dir = tmp_path / "files" / "archive-handle"
        member_dir.mkdir(parents=True)
        mesh_blob = member_dir / "handle.stl"
        mesh_blob.write_bytes(b"solid handle\nendsolid handle\n")
        gcode_blob = member_dir / "handle.gcode"
        gcode_blob.write_bytes(b"G28\n")
        mesh = build_file(
            db_session,
            member,
            path=str(mesh_blob),
            filename="handle.stl",
            file_type=FileType.STL,
            size_bytes=mesh_blob.stat().st_size,
            sha256=hashlib.sha256(mesh_blob.read_bytes()).hexdigest(),
        )
        gcode = build_file(
            db_session,
            member,
            path=str(gcode_blob),
            filename="handle.gcode",
            file_type=FileType.GCODE,
            size_bytes=gcode_blob.stat().st_size,
            sha256=hashlib.sha256(gcode_blob.read_bytes()).hexdigest(),
            recommended=True,
        )
        aggregate = build_multipart_model(db_session, "Portable handle assembly")
        assert member.id is not None
        assembly_tag = build_tag(db_session, "Display")
        tag_multipart_model(db_session, aggregate, assembly_tag)
        multipart_models.replace_parts(
            db_session,
            user,
            aggregate,
            [MultipartPartWrite(name="Handle", model_ids=[member.id])],
        )
        aggregate.cover_model_id = member.id
        aggregate.cover_image_url = "https://images.example.test/portable-cover.webp"
        db_session.add(aggregate)
        db_session.commit()
        build_multipart_model_star(db_session, user, aggregate)
        archive_path = library_export.create_archive(db_session, user)
        try:
            with zipfile.ZipFile(archive_path) as archive:
                manifest = json.loads(archive.read("manifest.json"))
            portable = manifest["multipart_models"][0]
            assert portable["parts"][0]["choices"] == [{"model_source_id": member.id}]
            assert portable["cover_model_source_id"] == member.id
            assert portable["cover_image_url"] == aggregate.cover_image_url
            assert portable["starred"] is True
            assert portable["tags"] == ["Display"]
            assert (
                PortableManifest.model_validate(
                    {"format": FORMAT, "models": []}
                ).multipart_models
                == []
            )

            db_session.delete(aggregate)
            db_session.commit()
            library_import.import_archive(db_session, archive_path, user)
            restored = db_session.exec(
                select(MultipartModel).where(MultipartModel.slug == aggregate.slug)
            ).one()
            restored_part = multipart_models.read(db_session, user, restored).parts[0]
            assert restored_part.models[0].id == member.id
            assert restored.cover_model_id == member.id
            assert restored.cover_image_url == aggregate.cover_image_url
            assert multipart_models.read(db_session, user, restored).tags == ["Display"]
            assert (
                db_session.exec(
                    select(MultipartModelStar).where(
                        MultipartModelStar.user_id == user.id,
                        MultipartModelStar.multipart_model_id == restored.id,
                    )
                ).first()
                is not None
            )
            assert db_session.get(File, mesh.id) is not None
            restored_gcode = db_session.get(File, gcode.id)
            assert restored_gcode is not None and restored_gcode.is_recommended
        finally:
            archive_path.unlink(missing_ok=True)

    def test_standalone_archive_preserves_file_pinned_choices_on_one_model(
        self,
        db_session: Session,
        tmp_path: Path,
        auth_headers: dict[str, str],
    ) -> None:
        user, model, first = seed_library(db_session, tmp_path)
        second_bytes = b"solid second\nendsolid second\n"
        second_blob = tmp_path / "files" / "calibration-cube" / "v2" / "second.stl"
        second_blob.parent.mkdir(parents=True, exist_ok=True)
        second_blob.write_bytes(second_bytes)
        second = build_file(
            db_session,
            model,
            path=str(second_blob),
            filename="second.stl",
            size_bytes=len(second_bytes),
            sha256=hashlib.sha256(second_bytes).hexdigest(),
        )
        aggregate = build_multipart_model(db_session, "Pinned alternatives")
        assert aggregate.id is not None and model.id is not None
        part = MultipartPart(
            multipart_model_id=aggregate.id,
            name="Size",
            name_key="size",
            sort_order=0,
        )
        db_session.add(part)
        db_session.flush()
        assert part.id is not None
        db_session.add_all(
            [
                MultipartModelChoice(
                    multipart_model_id=aggregate.id,
                    multipart_part_id=part.id,
                    model_id=model.id,
                    source_file_id=first.id,
                    label="Small",
                    sort_order=0,
                ),
                MultipartModelChoice(
                    multipart_model_id=aggregate.id,
                    multipart_part_id=part.id,
                    model_id=model.id,
                    source_file_id=second.id,
                    label="Large",
                    sort_order=1,
                ),
            ]
        )
        db_session.commit()
        archive_path = library_export.create_archive(db_session, user)
        try:
            with zipfile.ZipFile(archive_path) as archive:
                portable = json.loads(archive.read("manifest.json"))[
                    "multipart_models"
                ][0]
            assert portable["parts"][0]["choices"] == [
                {
                    "model_source_id": model.id,
                    "artifact_source_id": first.id,
                    "label": "Small",
                },
                {
                    "model_source_id": model.id,
                    "artifact_source_id": second.id,
                    "label": "Large",
                },
            ]

            db_session.delete(aggregate)
            db_session.commit()
            library_import.import_archive(db_session, archive_path, user)
            restored = db_session.exec(select(MultipartModel)).one()
            choices = db_session.exec(
                select(MultipartModelChoice)
                .where(MultipartModelChoice.multipart_model_id == restored.id)
                .order_by(col(MultipartModelChoice.sort_order).asc())
            ).all()
            assert [
                (choice.model_id, choice.source_file_id, choice.label)
                for choice in choices
            ] == [
                (model.id, first.id, "Small"),
                (model.id, second.id, "Large"),
            ]
        finally:
            archive_path.unlink(missing_ok=True)

    def test_import_slug_collision_is_safe(
        self,
        db_session: Session,
        tmp_path: Path,
        auth_headers: dict[str, str],
    ) -> None:
        user, model, _mesh = seed_library(db_session, tmp_path)
        assert model.id is not None
        source = build_multipart_model(
            db_session, "Source assembly", slug="source-assembly"
        )
        existing = build_multipart_model(
            db_session, "Unrelated assembly", slug="imported-assembly"
        )
        multipart_models.replace_parts(
            db_session,
            user,
            source,
            [MultipartPartWrite(name="Source", model_ids=[model.id])],
        )
        multipart_models.replace_parts(
            db_session,
            user,
            existing,
            [MultipartPartWrite(name="Keep me", model_ids=[model.id])],
        )
        archive_path = library_export.create_archive(db_session, user)
        try:

            def collide_with_existing(manifest: dict) -> None:
                row = next(
                    row
                    for row in manifest["multipart_models"]
                    if row["source_id"] == source.id
                )
                row.update({"slug": "imported assembly/unsafe", "name": "Imported"})

            rewrite_manifest(archive_path, collide_with_existing)
            library_import.import_archive(db_session, archive_path, user)

            db_session.refresh(existing)
            existing_parts = db_session.exec(
                select(MultipartPart).where(
                    MultipartPart.multipart_model_id == existing.id
                )
            ).all()
            imported = db_session.exec(
                select(MultipartModel).where(MultipartModel.name == "Imported")
            ).one()
            assert existing.slug == "imported-assembly"
            assert [part.name for part in existing_parts] == ["Keep me"]
            assert imported.slug.startswith("imported-assembly-unsafe")
            assert imported.slug != existing.slug
        finally:
            archive_path.unlink(missing_ok=True)

    def test_invalid_multipart_parts_leave_no_partial_aggregate(
        self,
        db_session: Session,
        tmp_path: Path,
        auth_headers: dict[str, str],
    ) -> None:
        user, model, _mesh = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        try:

            def add_invalid_aggregate(manifest: dict) -> None:
                manifest["multipart_models"] = [
                    {
                        "source_id": 999,
                        "name": "Bad aggregate",
                        "slug": "bad aggregate",
                        "parts": [
                            {"name": "Handle", "model_source_ids": [model.id]},
                            {"name": " handle ", "model_source_ids": [model.id]},
                        ],
                    }
                ]

            rewrite_manifest(archive_path, add_invalid_aggregate)
            with pytest.raises(ValueError, match="portable_manifest_invalid"):
                library_import.import_archive(db_session, archive_path, user)
            assert (
                db_session.exec(
                    select(MultipartModel).where(MultipartModel.name == "Bad aggregate")
                ).first()
                is None
            )
        finally:
            archive_path.unlink(missing_ok=True)

    def test_restores_choices_from_the_first_standalone_archives(
        self, db_session: Session, tmp_path: Path, auth_headers: dict[str, str]
    ) -> None:
        user, model, _file = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        rewrite_manifest(archive_path, _with_model_id_choices)

        library_import.import_archive(db_session, archive_path, user)

        choices = db_session.exec(select(MultipartModelChoice)).all()
        assert [
            (choice.model_id, choice.source_file_id, choice.label) for choice in choices
        ] == [(model.id, None, None)]

    def test_reimporting_the_first_standalone_archives_adds_no_composition(
        self, db_session: Session, tmp_path: Path, auth_headers: dict[str, str]
    ) -> None:
        user, _model, _file = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        rewrite_manifest(archive_path, _with_model_id_choices)
        library_import.import_archive(db_session, archive_path, user)

        library_import.import_archive(db_session, archive_path, user)

        assert db_session.exec(select(MultipartModel.slug)).all() == ["lamp"]

    def test_reimport_restores_missing_star_without_duplicating_composition(
        self, db_session, tmp_path, auth_headers
    ):
        user, _model, _file = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        rewrite_manifest(archive_path, _with_model_id_choices)
        library_import.import_archive(db_session, archive_path, user)
        original = db_session.exec(select(MultipartModel)).one()

        def add_star(manifest):
            manifest["multipart_models"][0]["starred"] = True

        rewrite_manifest(archive_path, add_star)
        library_import.import_archive(db_session, archive_path, user)
        star = db_session.exec(select(MultipartModelStar)).one()
        assert (star.multipart_model_id, star.user_id) == (original.id, user.id)
        assert db_session.exec(select(MultipartModel)).one().id == original.id
