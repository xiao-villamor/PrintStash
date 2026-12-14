"""Structural reads must not lose markup on either side of a mesh window."""

import io
import sys
import zipfile
from types import ModuleType

import pytest

from app.modules.media import (
    three_mf_bounds,
    three_mf_native,
    three_mf_plates,
)
from app.modules.media import (
    three_mf_package as package,
)
from app.modules.media.mesh_telemetry import NativeFallback
from app.modules.media.native_entry import NativeEntry
from tests.factories.content import zip_bytes
from tests.factories.geometry import three_mf
from tests.fixtures.native_extension import (
    native_extension_dir as native_extension_dir,
)
from tests.fixtures.native_extension import (
    with_native_extension as with_native_extension,
)

PART = "3D/3dmodel.model"


@pytest.fixture
def native_windows(with_native_extension, monkeypatch):
    entry = NativeEntry("mesh_window", "MESH_WINDOW_ABI", 1)
    monkeypatch.setattr(package, "_MESH_WINDOW", entry)
    assert entry.available()
    monkeypatch.setattr(package, "_CHUNK_BYTES", 64)
    monkeypatch.setattr(three_mf_bounds, "_SCAN_CHUNK_BYTES", 64)


@pytest.mark.parametrize("old", [False, True])
def test_preserves_raw_markup_without_a_compatible_module(monkeypatch, old):
    module = ModuleType("printstash_native") if old else None
    monkeypatch.setitem(sys.modules, "printstash_native", module)
    entry = NativeEntry("mesh_window", "MESH_WINDOW_ABI", 1)
    monkeypatch.setattr(package, "_MESH_WINDOW", entry)
    data = b'<vertex x="0"/><triangle v1="1"/><vertex x="1"/>'
    with zipfile.ZipFile(io.BytesIO(zip_bytes({PART: data}))) as archive:
        actual = b"".join(package.markup_windows(archive, archive.getinfo(PART)))

    assert actual == data


@pytest.mark.usefixtures("native_windows")
class TestNativeWindows:
    def test_bounds_cover_every_placement_across_mesh_runs(self, tmp_path):
        path = tmp_path / "mesh.3mf"
        path.write_bytes(three_mf(build=((1, None), (1, None))))
        result = three_mf_bounds.bounds(
            path,
            face_cap=2_000_000,
            max_model_bytes=1 << 20,
            wall_seconds=60,
            cpu_seconds=60,
        )

        assert result is not None
        # The conservative count includes the opening and closing triangles tags.
        assert result.placed_faces == 2 * (4 + 2)

    @pytest.mark.parametrize("declaration", [b"<!DOCTYPE", b"<!ENTITY"])
    def test_keeps_a_declaration_at_a_mesh_boundary(self, declaration):
        data = b'<vertex x="0"/>' * 4 + declaration + b' x><item objectid="1"/>'
        with zipfile.ZipFile(io.BytesIO(zip_bytes({PART: data}))) as archive:
            with pytest.raises(three_mf_native.NativeUnavailable) as caught:
                three_mf_native._scan_part(archive, archive.getinfo(PART), whole=True)

        assert caught.value.reason is NativeFallback.DOCUMENT_TYPE

    def test_external_part_stops_at_its_first_physical_window(self):
        data = b'<vertex x="0"/>' * 6 + b'<model xmlns="' + package.CORE_NS + b'"/>'
        with zipfile.ZipFile(io.BytesIO(zip_bytes({PART: data}))) as archive:
            with pytest.raises(three_mf_native.NativeUnavailable) as caught:
                three_mf_native._scan_part(archive, archive.getinfo(PART), whole=False)

        assert caught.value.reason is NativeFallback.MODEL_BEYOND_WINDOW

    def test_places_items_in_build_order_after_the_mesh(self):
        payload = three_mf(
            build=((1, "1 0 0 0 1 0 0 0 1 20 30 0"), (1, None)), unit="centimeter"
        )
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            names = {entry.filename: entry for entry in archive.infolist()}
            placements = three_mf_plates._build_placements(archive, names)

        assert placements == {1: [(200.0, 300.0), (0.0, 0.0)]}
