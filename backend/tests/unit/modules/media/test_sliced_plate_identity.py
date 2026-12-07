"""A source plate is associated only when slicer metadata names its G-code."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from app.modules.media.sliced_plate_identity import (
    SlicedPlateIdentity,
    read_sliced_plate_identities,
)


@pytest.fixture
def project(tmp_path: Path):
    def build(
        model: str, sliced: str, members: tuple[str, ...] = ("Metadata/plate_2.gcode",)
    ) -> Path:
        path = tmp_path / "project.3mf"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("Metadata/model_settings.config", model)
            archive.writestr("Metadata/slice_info.config", sliced)
            for member in members:
                archive.writestr(member, "G1 X1")
        return path

    return build


MODEL = """<config><plate><metadata key="plater_id" value="1"/>
<metadata key="plater_name" value="Wall mount"/><metadata key="gcode_file" value="Metadata/plate_2.gcode"/>
</plate></config>"""
SLICE = """<config><plate><metadata key="index" value="1"/><object name="Wall mount.stl" skipped="false"/></plate></config>"""


class TestSlicedPlateIdentity:
    @pytest.mark.parametrize(
        ("source", "valid", "invalid"),
        [
            ("model", 'value="Wall mount"', 'value=" "'),
            ("model", 'value="Metadata/plate_2.gcode"', 'value="plate_2.gcode"'),
            ("model", 'key="plater_id" value="1"', 'key="plater_id" value="x"'),
            ("sliced", 'key="index" value="1"', 'key="index" value="0"'),
            ("sliced", 'key="index" value="1"', 'key="index" value="x"'),
        ],
    )
    def test_ignores_an_invalid_plate_identity(self, project, source, valid, invalid):
        model = MODEL.replace(valid, invalid) if source == "model" else MODEL
        sliced = SLICE.replace(valid, invalid) if source == "sliced" else SLICE

        assert read_sliced_plate_identities(project(model, sliced)) == ()

    @pytest.mark.parametrize("source", ["model", "sliced"])
    def test_ignores_a_plate_with_conflicting_identity_fields(self, project, source):
        model = MODEL
        sliced = SLICE
        if source == "model":
            model = MODEL.replace(
                "</plate>", '<metadata key="plater_id" value="2"/></plate>'
            )
        else:
            sliced = SLICE.replace(
                "</plate>", '<metadata key="index" value="2"/></plate>'
            )

        assert read_sliced_plate_identities(project(model, sliced)) == ()

    def test_uses_explicit_gcode_association_not_plate_order(self, project):
        assert read_sliced_plate_identities(project(MODEL, SLICE)) == (
            SlicedPlateIdentity(2, "Wall mount", 1),
        )

    def test_missing_gcode_member_cannot_be_an_identity(self, project):
        assert read_sliced_plate_identities(project(MODEL, SLICE, ())) == ()

    def test_duplicate_plate_name_is_ambiguous(self, project):
        model = MODEL.replace(
            "</config>",
            '<plate><metadata key="plater_id" value="2"/><metadata key="plater_name" value="Wall mount"/><metadata key="gcode_file" value="Metadata/plate_3.gcode"/></plate></config>',
        )
        sliced = SLICE.replace(
            "</config>",
            '<plate><metadata key="index" value="2"/><object/></plate></config>',
        )
        assert (
            read_sliced_plate_identities(
                project(
                    model, sliced, ("Metadata/plate_2.gcode", "Metadata/plate_3.gcode")
                )
            )
            == ()
        )

    def test_duplicate_slice_index_is_ambiguous(self, project):
        sliced = SLICE.replace(
            "</config>",
            '<plate><metadata key="index" value="1"/><object/></plate></config>',
        )
        assert read_sliced_plate_identities(project(MODEL, sliced)) == ()

    def test_skipped_objects_do_not_create_a_match(self, project):
        assert (
            read_sliced_plate_identities(
                project(MODEL, SLICE.replace('skipped="false"', 'skipped="true"'))
            )
            == ()
        )

    @pytest.mark.parametrize(
        "model",
        ["not xml", "<!DOCTYPE config><config/>", "<config/>"],
        ids=["malformed", "dtd", "no-plates"],
    )
    def test_invalid_optional_metadata_has_no_identity(self, project, model):
        assert read_sliced_plate_identities(project(model, SLICE)) == ()
