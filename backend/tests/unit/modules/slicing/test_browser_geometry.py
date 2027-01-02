"""A browser preview must fit the server's own measurement of the source mesh."""

import math

import pytest

from app.core.errors import OperationError
from app.modules.slicing.browser_geometry import check_plate
from app.schemas.slicing import SlicePlan
from tests.factories.meshes import box_stl
from tests.factories.slicing import slice_plan


def _placed(*poses, skirt=None, **settings):
    plan = slice_plan(1, 2, 3, "0" * 64).model_dump(mode="json")
    plan["profile"]["skirt_distance_mm"] = skirt
    plan["profile"]["bed"]["exclusions"] = [
        {"left": -128, "right": -108, "front": -128, "back": -108}
    ]
    config = plan["configuration"]
    config["settings"].update(settings)
    config["objects"] = [config["objects"][0] | pose for pose in poses]
    return SlicePlan.model_validate(plan)


@pytest.fixture
def mesh(tmp_path):
    path = tmp_path / "source.stl"
    path.write_bytes(box_stl(30, 20, 10, origin=(90, 40, -35)))
    return path


class TestBrowserGeometry:
    @pytest.mark.parametrize(
        ("offset", "value"),
        [(1, b"Color="), (71, b"material="), (-2, b"\x01"), (-1, b"\x80")],
    )
    def test_rejects_binary_stl_material_attributes(self, mesh, offset, value):
        data = bytearray(mesh.read_bytes())
        start = offset % len(data)
        data[start : start + len(value)] = value
        mesh.write_bytes(data)
        with pytest.raises(OperationError, match="slicing_unsupported_color"):
            check_plate(_placed({}), [mesh])

    def test_preserves_plain_solid_prefixed_binary_stl(self, mesh):
        mesh.write_bytes(b"solid cyan" + mesh.read_bytes()[10:])
        assert check_plate(_placed({}), [mesh]) == pytest.approx(10)

    def test_reports_tallest_transformed_solid(self, mesh):
        plan = _placed(
            {"x": -60, "ry": 90, "scale": 150, "rz": 45},
            {"x": 40, "rx": 90, "scale": 200},
        )

        assert check_plate(plan, [mesh]) == pytest.approx(45)

    @pytest.mark.parametrize(
        ("poses", "height"),
        [
            (({"x": 108},), 10),
            (({"y": 113},), 10),
            (({"x": -20}, {"x": 20}), 10),
            (({"rx": 90},), 20),
            (({"ry": 90, "scale": 500},), 150),
        ],
    )
    def test_accepts_the_exact_envelope(self, mesh, poses, height):
        assert check_plate(_placed(*poses), [mesh]) == pytest.approx(height)

    @pytest.mark.parametrize(
        ("poses", "settings"),
        [
            (({"x": 108.01},), {}),
            (({"y": -113.01},), {}),
            (({"x": 115, "rz": 90},), {"skirt_loops": 1}),
            (({"x": 108},), {"skirt_loops": 2, "skirt": 3}),
            (({"x": -19.9}, {"x": 20}), {}),
            (({"x": 15}, {"x": -16}), {"brim_type": "no_brim"}),
            (({"scale": 0.5},), {}),
            (({"ry": 90, "scale": 900},), {}),
        ],
    )
    def test_protects_machine_clearance(self, mesh, poses, settings):
        with pytest.raises(OperationError, match="slicing_invalid_plate"):
            check_plate(_placed(*poses, **settings), [mesh])

    def test_protects_a_reserved_corner(self, mesh):
        corner = {"x": -105, "y": -92}
        assert check_plate(_placed(corner), [mesh]) == 10
        with pytest.raises(OperationError, match="slicing_invalid_plate"):
            check_plate(_placed(corner | {"rz": 90}), [mesh])

    @pytest.mark.parametrize(
        "payload",
        [None, b"broken", box_stl(1, 0, 1), box_stl(1, math.nan, 1)],
    )
    def test_rejects_an_invalid_mesh(self, tmp_path, payload):
        path = tmp_path / "source.stl"
        if payload is not None:
            path.write_bytes(payload)

        with pytest.raises(OperationError, match="slicing_invalid_source"):
            check_plate(_placed({}), [path])
