"""Part groups come back exactly, also from archives that predate compositions.

An older archive keeps the parts below each Model. Its groups must stay visible as a
composition, and a manifest that says nothing about groups must not clear the ones the
library has.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest
from printstash_core.files import slugify
from sqlmodel import Session, select

from app.db.models import (
    File,
    FileType,
    Model,
    MultipartModel,
    MultipartModelChoice,
    MultipartPart,
    PartGroup,
    PartOption,
    User,
)
from app.modules.ingestion.library_transfer import (
    library_export,
    library_import,
)
from app.modules.library import part_options
from app.schemas.models import PartGroupWrite, PartOptionWrite
from tests.factories import (
    build_file,
    build_model,
    build_multipart_model,
)
from tests.factories.manufacturing import (
    build_multipart_model_choice,
    build_multipart_part,
)
from tests.integration.modules.ingestion.library_transfer._archives import (
    rewrite_manifest,
    seed_library,
)


class TestRestorePartGroups:
    def test_model_parts_keep_their_own_revision_history_across_round_trip(
        self,
        db_session: Session,
        tmp_path: Path,
        auth_headers: dict[str, str],
    ) -> None:
        user, assembly, _assembly_mesh = seed_library(db_session, tmp_path)
        member = build_model(
            db_session,
            name="Long handle",
            slug="long-handle",
            hash="c" * 64,
        )
        member_dir = tmp_path / "files" / "long-handle"
        member_dir.mkdir(parents=True)
        source_blob = member_dir / "handle.stl"
        source_blob.write_bytes(b"solid handle\nendsolid handle\n")
        gcode_blob = member_dir / "handle.gcode"
        gcode_blob.write_bytes(b"G28\n")
        source = build_file(
            db_session,
            member,
            path=str(source_blob),
            filename="handle.stl",
            sha256=hashlib.sha256(source_blob.read_bytes()).hexdigest(),
            size_bytes=source_blob.stat().st_size,
        )
        revision = build_file(
            db_session,
            member,
            path=str(gcode_blob),
            filename="handle.gcode",
            file_type=FileType.GCODE,
            sha256=hashlib.sha256(gcode_blob.read_bytes()).hexdigest(),
            size_bytes=gcode_blob.stat().st_size,
            recommended=True,
        )
        part_options.replace_for_model(
            db_session,
            assembly.id,
            [
                PartGroupWrite(
                    name="Handle",
                    options=[
                        PartOptionWrite(
                            model_id=member.id,
                            name="Long",
                            is_default=True,
                        )
                    ],
                )
            ],
        )

        archive_path = library_export.create_archive(db_session, user)
        try:
            with zipfile.ZipFile(archive_path) as archive:
                manifest = json.loads(archive.read("manifest.json"))
            assembly_data = next(
                row for row in manifest["models"] if row["source_id"] == assembly.id
            )
            assert (
                assembly_data["part_groups"][0]["options"][0]["model_source_id"]
                == member.id
            )

            part_options.replace_for_model(db_session, assembly.id, [])
            library_import.import_archive(db_session, archive_path, user)

            restored = part_options.read_for_model(db_session, assembly.id)
            assert restored[0].options[0].model.id == member.id
            assert db_session.get(File, source.id).model_id == member.id
            assert db_session.get(File, revision.id).model_id == member.id
            assert db_session.get(File, revision.id).is_recommended is True
        finally:
            archive_path.unlink(missing_ok=True)

    def test_part_options_survive_a_portable_archive_round_trip(
        self,
        db_session: Session,
        tmp_path: Path,
        auth_headers: dict[str, str],
    ) -> None:
        user, model, short = seed_library(db_session, tmp_path)
        long_bytes = b"solid long\nendsolid long\n"
        long_blob = tmp_path / "files" / "calibration-cube" / "v2" / "long.stl"
        long_blob.parent.mkdir(parents=True)
        long_blob.write_bytes(long_bytes)
        long = build_file(
            db_session,
            model,
            path=str(long_blob),
            filename="long.stl",
            size_bytes=len(long_bytes),
            sha256=hashlib.sha256(long_bytes).hexdigest(),
        )
        part_options.replace_for_model(
            db_session,
            model.id,
            [
                PartGroupWrite(
                    name="Handle",
                    options=[
                        PartOptionWrite(
                            file_id=short.id, name="Short", is_default=True
                        ),
                        PartOptionWrite(file_id=long.id, name="Long"),
                    ],
                )
            ],
        )
        archive_path = library_export.create_archive(db_session, user)
        try:
            with zipfile.ZipFile(archive_path) as archive:
                portable = json.loads(archive.read("manifest.json"))["models"][0]
            assert portable["part_groups"][0]["options"][0]["name"] == "Short"

            rewrite_manifest(
                archive_path,
                lambda manifest: manifest["models"][0].update(
                    {"hash": "b" * 64, "name": "Imported choices"}
                ),
            )
            library_import.import_archive(db_session, archive_path, user)

            imported = db_session.exec(
                select(Model).where(Model.hash == "b" * 64)
            ).one()
            group = db_session.exec(
                select(PartGroup).where(PartGroup.model_id == imported.id)
            ).one()
            choices = db_session.exec(
                select(PartOption)
                .where(PartOption.part_group_id == group.id)
                .order_by(PartOption.sort_order.asc())  # type: ignore[attr-defined]
            ).all()
            assert group.name == "Handle"
            assert [(row.name, row.is_default) for row in choices] == [
                ("Short", True),
                ("Long", False),
            ]
        finally:
            archive_path.unlink(missing_ok=True)

    def test_legacy_manifest_does_not_clear_existing_part_options(
        self,
        db_session: Session,
        tmp_path: Path,
        auth_headers: dict[str, str],
    ) -> None:
        user, model, first = seed_library(db_session, tmp_path)
        second_bytes = b"solid second\nendsolid second\n"
        second_blob = tmp_path / "files" / "calibration-cube" / "v2" / "second.stl"
        second_blob.parent.mkdir(parents=True)
        second_blob.write_bytes(second_bytes)
        second = build_file(
            db_session,
            model,
            path=str(second_blob),
            filename="second.stl",
            size_bytes=len(second_bytes),
            sha256=hashlib.sha256(second_bytes).hexdigest(),
        )
        part_options.replace_for_model(
            db_session,
            model.id,
            [
                PartGroupWrite(
                    name="Size",
                    options=[
                        PartOptionWrite(
                            file_id=first.id, name="Small", is_default=True
                        ),
                        PartOptionWrite(file_id=second.id, name="Large"),
                    ],
                )
            ],
        )
        archive_path = library_export.create_archive(db_session, user)
        try:
            rewrite_manifest(
                archive_path,
                lambda manifest: manifest["models"][0].pop("part_groups"),
            )

            library_import.import_archive(db_session, archive_path, user)

            assert len(part_options.read_for_model(db_session, model.id)) == 1
        finally:
            archive_path.unlink(missing_ok=True)

    def test_legacy_model_target_preserves_exact_part_groups_without_inventing_parts(
        self,
        db_session: Session,
        tmp_path: Path,
        auth_headers: dict[str, str],
    ) -> None:
        user, parent, _mesh = seed_library(db_session, tmp_path)
        alternative = build_model(
            db_session,
            name="Alternative handle",
            slug="alternative-handle",
            hash="f" * 64,
        )
        part_options.replace_for_model(
            db_session,
            parent.id,
            [
                PartGroupWrite(
                    name="Handle",
                    options=[
                        PartOptionWrite(
                            model_id=alternative.id,
                            name="Alternative",
                            is_default=True,
                        )
                    ],
                )
            ],
        )
        archive_path = library_export.create_archive(db_session, user)
        try:
            rewrite_manifest(
                archive_path,
                lambda manifest: manifest.pop("multipart_models"),
            )
            library_import.import_archive(db_session, archive_path, user)

            aggregate = db_session.exec(select(MultipartModel)).one()
            parts = db_session.exec(
                select(MultipartPart)
                .where(MultipartPart.multipart_model_id == aggregate.id)
                .order_by(MultipartPart.sort_order.asc())  # type: ignore[attr-defined]
            ).all()
            assert [part.name for part in parts] == ["Handle"]
            original = db_session.exec(
                select(MultipartModelChoice).where(
                    MultipartModelChoice.multipart_part_id == parts[0].id
                )
            ).one()
            assert original.model_id == alternative.id
        finally:
            archive_path.unlink(missing_ok=True)


def _legacy_archive(db_session: Session, tmp_path: Path) -> tuple[User, Model, Path]:
    """Export a Model with one part group, the way releases before compositions did."""
    user, model, first = seed_library(db_session, tmp_path)
    data = b"solid second\nendsolid second\n"
    blob = tmp_path / "files" / "calibration-cube" / "v2" / "second.stl"
    blob.parent.mkdir(parents=True)
    blob.write_bytes(data)
    second = build_file(
        db_session,
        model,
        path=str(blob),
        filename="second.stl",
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )
    part_options.replace_for_model(
        db_session,
        model.id,
        [
            PartGroupWrite(
                name="Size",
                options=[
                    PartOptionWrite(file_id=first.id, name="Small", is_default=True),
                    PartOptionWrite(file_id=second.id, name="Large"),
                ],
            )
        ],
    )
    archive = library_export.create_archive(db_session, user)
    rewrite_manifest(archive, lambda manifest: manifest.pop("multipart_models"))
    return user, model, archive


def _user_composition(db_session: Session, model: Model, name: str) -> MultipartModel:
    """A composition of one part, with the slug the API derives from its name."""
    aggregate = build_multipart_model(db_session, name, slug=slugify(name))
    part = build_multipart_part(db_session, aggregate, "Mine")
    build_multipart_model_choice(db_session, part, model, label="My choice")
    return aggregate


def _composition(db_session: Session, aggregate: MultipartModel) -> list:
    """The name of a composition, then each part with its choices, in order."""
    parts = db_session.exec(
        select(MultipartPart)
        .where(MultipartPart.multipart_model_id == aggregate.id)
        .order_by(MultipartPart.sort_order)
    ).all()
    return [
        aggregate.name,
        *(
            (
                part.name,
                [
                    choice.label
                    for choice in db_session.exec(
                        select(MultipartModelChoice)
                        .where(MultipartModelChoice.multipart_part_id == part.id)
                        .order_by(MultipartModelChoice.sort_order)
                    ).all()
                ],
            )
            for part in parts
        ),
    ]


class TestRestoreLegacyCompositions:
    @pytest.mark.parametrize("drop_field", [True, False])
    def test_legacy_manifest_materializes_a_visible_standalone_composition(
        self,
        db_session: Session,
        tmp_path: Path,
        auth_headers: dict[str, str],
        drop_field: bool,
    ) -> None:
        user, model, first = seed_library(db_session, tmp_path)
        second_bytes = b"solid second\\nendsolid second\\n"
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
        part_options.replace_for_model(
            db_session,
            model.id,
            [
                PartGroupWrite(
                    name="Size",
                    options=[
                        PartOptionWrite(
                            file_id=first.id, name="Small", is_default=True
                        ),
                        PartOptionWrite(file_id=second.id, name="Large"),
                    ],
                )
            ],
        )
        archive_path = library_export.create_archive(db_session, user)
        try:
            rewrite_manifest(
                archive_path,
                lambda manifest: (
                    manifest.pop("multipart_models")
                    if drop_field
                    else manifest.update({"multipart_models": []})
                ),
            )
            library_import.import_archive(db_session, archive_path, user)

            aggregates = db_session.exec(select(MultipartModel)).all()
            assert len(aggregates) == 1
            parts = db_session.exec(
                select(MultipartPart).where(
                    MultipartPart.multipart_model_id == aggregates[0].id
                )
            ).all()
            choices = db_session.exec(
                select(MultipartModelChoice)
                .where(MultipartModelChoice.multipart_part_id == parts[0].id)
                .order_by(MultipartModelChoice.sort_order.asc())  # type: ignore[attr-defined]
            ).all()
            assert parts[0].name == "Size"
            assert [
                (choice.model_id, choice.source_file_id, choice.label)
                for choice in choices
            ] == [
                (model.id, first.id, "Small"),
                (model.id, second.id, "Large"),
            ]

            library_import.import_archive(db_session, archive_path, user)
            assert len(db_session.exec(select(MultipartModel)).all()) == 1
        finally:
            archive_path.unlink(missing_ok=True)

    @pytest.mark.parametrize("taken", ["reserved", "reserved_twice"])
    def test_keeps_a_composition_the_user_made_under_the_reserved_name(
        self,
        db_session: Session,
        tmp_path: Path,
        auth_headers: dict[str, str],
        taken: str,
    ) -> None:
        user, model, archive_path = _legacy_archive(db_session, tmp_path)
        own = [_user_composition(db_session, model, f"Legacy parts {model.hash}")]
        if taken == "reserved_twice":
            own.append(
                _user_composition(
                    db_session, model, f"Legacy parts {model.hash} {model.id}"
                )
            )
        before = [_composition(db_session, aggregate) for aggregate in own]

        library_import.import_archive(db_session, archive_path, user)

        assert [_composition(db_session, aggregate) for aggregate in own] == before
        imported = db_session.exec(
            select(MultipartModel).where(MultipartModel.name == f"{model.name} (Parts)")
        ).one()
        assert _composition(db_session, imported)[1:] == [("Size", ["Small", "Large"])]

    def test_reimporting_beside_a_user_composition_adds_no_second_one(
        self, db_session: Session, tmp_path: Path, auth_headers: dict[str, str]
    ) -> None:
        user, model, archive_path = _legacy_archive(db_session, tmp_path)
        _user_composition(db_session, model, f"Legacy parts {model.hash}")
        library_import.import_archive(db_session, archive_path, user)

        library_import.import_archive(db_session, archive_path, user)

        assert len(db_session.exec(select(MultipartModel)).all()) == 2
