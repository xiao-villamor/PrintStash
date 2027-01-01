"""Advanced edits rebuild a single bounded project strictly from verified geometry."""

import hashlib
import json
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest
from presets import ascii_mesh, mesh

from orca_engine.errors import Code, Refusal
from orca_engine.inputs import prepare_inputs
from orca_engine.profiles import load_profile

POSE = {"source": 0, "x": 0, "y": 0, "rx": 0, "ry": 0, "rz": 0, "scale": 100}
BOX = {"kind": "negative", "x": 1, "y": 0, "z": 2, "width": 4, "depth": 6, "height": 4}
SUPPORT = {"first": 0, "last": 1, "mode": "enforce"}
COLOR = {"first": 1, "last": 2, "filament": 1}
NS = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"


@pytest.fixture
def project(tmp_path, bundle):
    def stage(*parts, source=None, validate=False, supports=True):
        data = mesh() if source is None else source
        (tmp_path / "model.stl").write_bytes(data)
        dest = None if validate else tmp_path / "inputs"
        profile = load_profile(bundle).apply(
            {"brim_type": "no_brim", "enable_support": supports}
        )
        prepare_inputs(
            tmp_path,
            [hashlib.sha256(data).hexdigest()],
            [POSE | part for part in parts],
            profile,
            dest,
        )
        return dest

    return stage


def metadata(node):
    return {entry.get("key"): entry.get("value") for entry in node.findall("metadata")}


class TestAdvancedPlate:
    @pytest.mark.parametrize("kind", ["support", "color", "modifier"])
    def test_rejects_collapsed_geometry(self, project, kind):
        if kind == "modifier":
            data = mesh()
            part = {"modifiers": [BOX | {"width": 1e-30}]}
        else:
            data = bytearray(mesh())
            data[108:120] = data[96:108]
            part = (
                {"supports": [SUPPORT]}
                if kind == "support"
                else {"colors": [COLOR | {"first": 0}]}
            )

        with pytest.raises(Refusal) as problem:
            project(part, source=data, validate=True)
        assert problem.value.code == Code.INVALID_PLATE

    def test_emits_only_verified_project_data(self, project):
        modifiers = [
            BOX,
            BOX | {"kind": "modifier", "overrides": {"sparse_infill_density": 45}},
            BOX | {"kind": "support_enforcer"},
            BOX | {"kind": "support_blocker"},
        ]
        part = {
            "x": 10,
            "y": -5,
            "rz": 90,
            "scale": 50,
            "overrides": {"wall_loops": 5, "outer_wall_speed": 35},
            "supports": [SUPPORT, {"first": 3, "last": 3, "mode": "block"}],
            "colors": [COLOR],
            "modifiers": modifiers,
        }

        dest = project(part)

        assert {file.name for file in dest.iterdir()} == {
            "project.3mf",
            "machine.json",
            "filament.json",
            "process.json",
        }
        with ZipFile(dest / "project.3mf") as archive:
            assert set(archive.namelist()) == {
                "[Content_Types].xml",
                "_rels/.rels",
                "3D/3dmodel.model",
                "Metadata/model_settings.config",
                "Metadata/project_settings.config",
            }
            model = ElementTree.fromstring(archive.read("3D/3dmodel.model"))
            settings = ElementTree.fromstring(
                archive.read("Metadata/model_settings.config")
            )
            plate = json.loads(archive.read("Metadata/project_settings.config"))
        assert plate["printable_area"] == ["0x0", "120x0", "120x130", "0x130"]
        assert not any("gcode" in key or "post_process" in key for key in plate)
        item = model.find(f"{NS}build/{NS}item")
        assert list(map(float, item.get("transform").split()[9:])) == [70, 60, 0]
        record = settings.find("object")
        assert item.get("objectid") == record.get("id")
        assert metadata(record) == {
            "name": "object-0.stl",
            "extruder": "1",
            "wall_loops": "5",
            "outer_wall_speed": "35",
        }
        parts = record.findall("part")
        assert [node.get("subtype") for node in parts] == [
            "normal_part",
            "negative_part",
            "modifier_part",
            "support_enforcer",
            "support_blocker",
        ]
        assert metadata(parts[2])["sparse_infill_density"] == "45%"
        objects = model.findall(f"{NS}resources/{NS}object")
        vertices = objects[0].findall(f".//{NS}vertex")
        coordinates = [[float(v.get(axis)) for v in vertices] for axis in "xyz"]
        for axis, pair in zip(
            coordinates, [(-5, 5), (-2.5, 2.5), (0, 15)], strict=True
        ):
            assert (min(axis), max(axis)) == pytest.approx(pair)
        faces = objects[0].findall(f".//{NS}triangle")
        assert [node.get("paint_supports") for node in faces] == ["4", "4", None, "8"]
        assert [node.get("paint_color") for node in faces] == [None, "4", "4", None]
        assert [node.get("id") for node in parts] == [
            node.get("id") for node in objects[:-1]
        ]
        assert len(objects[1].findall(f".//{NS}triangle")) == 12

    def test_uses_original_face_indices(self, project):
        parts = [
            {"x": -20, "supports": [SUPPORT]},
            {"x": 20, "ry": 90, "supports": [{"first": 3, "last": 3, "mode": "block"}]},
        ]

        dest = project(*parts, source=ascii_mesh())

        with ZipFile(dest / "project.3mf") as archive:
            model = ElementTree.fromstring(archive.read("3D/3dmodel.model"))
            settings = ElementTree.fromstring(
                archive.read("Metadata/model_settings.config")
            )
        assert [face.get("paint_supports") for face in model.iter(f"{NS}triangle")] == [
            "4",
            "4",
            None,
            None,
            None,
            None,
            None,
            "8",
        ]
        assert [metadata(obj)["name"] for obj in settings.findall("object")] == [
            "object-0.stl",
            "object-1.stl",
        ]

    @pytest.mark.parametrize(
        "part",
        [
            {"overrides": {"post_process": "script"}},
            {"overrides": {"wall_loops": True}},
            {"overrides": {"enable_support": False}},
            {"overrides": {"sparse_infill_density": 81}},
            {"overrides": {"inner_wall_speed": 0}},
            {"overrides": {"sparse_infill_pattern": 'grid" path="extra'}},
            {"overrides": {}},
            {"supports": [SUPPORT, SUPPORT]},
            {"supports": [SUPPORT | {"first": 2, "last": 3}, SUPPORT]},
            {"supports": [SUPPORT | {"first": -1}]},
            {"supports": [SUPPORT | {"first": True}]},
            {"supports": [SUPPORT | {"mode": "clear"}]},
            {"supports": [SUPPORT | {"last": 4}]},
            {"supports": [SUPPORT] * 4097},
            {"colors": [COLOR | {"filament": 2}]},
            {"colors": [COLOR | {"last": 4}]},
            {"colors": [COLOR | {"first": 3}]},
            {"colors": [COLOR | {"path": "bad"}]},
            {"filament": 2},
            {"filament": True},
            {"modifiers": [BOX | {"kind": "unsupported"}]},
            {"modifiers": [BOX | {"kind": "modifier"}]},
            {"modifiers": [BOX | {"kind": "modifier", "overrides": {"brim_width": 3}}]},
            {"modifiers": [BOX | {"overrides": {"wall_loops": 3}}]},
            {"modifiers": [BOX | {"file": "external"}]},
            {"modifiers": [BOX] * 9},
        ],
        ids=[
            "script",
            "bool",
            "global",
            "density",
            "speed",
            "xml",
            "empty",
            "overlap",
            "unsorted",
            "negative-index",
            "bool-index",
            "mode",
            "last-outside",
            "count",
            "missing-color",
            "color-outside",
            "inverted",
            "extra-paint",
            "missing-slot",
            "bool-slot",
            "kind",
            "missing-edit",
            "invalid-edit",
            "extra-edit",
            "extra-box",
            "box-count",
        ],
    )
    def test_rejects_bad_options(self, project, part):
        with pytest.raises(Refusal) as problem:
            project(part, validate=True)
        assert problem.value.code == Code.INVALID_PLATE

    @pytest.mark.parametrize(
        "change",
        [
            {"x": 7},
            {"y": 13},
            {"z": 32},
            {"z": 1.99},
            {"depth": 0},
            {"x": float("inf")},
            {"z": True},
            {"height": -1},
            {"width": 120},
            {"height": 141, "z": 70.5},
        ],
        ids=[
            "x",
            "y",
            "z",
            "below",
            "zero",
            "nonfinite",
            "boolean",
            "negative",
            "bed",
            "height",
        ],
    )
    def test_rejects_empty_or_outside_boxes(self, project, change):
        with pytest.raises(Refusal) as problem:
            project({"modifiers": [BOX | change]}, validate=True)
        assert problem.value.code == Code.INVALID_PLATE

    @pytest.mark.parametrize(
        "part",
        [
            {"supports": [SUPPORT]},
            {"supports": [SUPPORT | {"mode": "block"}]},
            {"modifiers": [BOX | {"kind": "support_blocker"}]},
            {"modifiers": [BOX | {"kind": "support_enforcer"}]},
        ],
        ids=["enforce", "block", "blocker", "enforcer"],
    )
    def test_requires_enabled_supports(self, project, part):
        with pytest.raises(Refusal, match="support") as problem:
            project(part, supports=False, validate=True)
        assert problem.value.code == Code.INVALID_PLATE

    def test_limits_plate_paint(self, project):
        ranges = [{"first": i, "last": i, "mode": "block"} for i in range(4001)]
        parts = [{"x": x, "supports": ranges} for x in (-20, 0, 20)]
        with pytest.raises(Refusal, match="12,000") as problem:
            project(*parts, validate=True)
        assert problem.value.code == Code.INVALID_PLATE
