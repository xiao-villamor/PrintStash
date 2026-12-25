"""lib3mf reads a 3MF scene exactly as the XML reader would, or not at all.

The worker reads every 3MF through this reader first. A scene it returns must
hold the XML reader's resources, placements and units in single precision; a
package it cannot read with those semantics must raise ``NativeUnavailable`` so
the XML reader answers it, with its own refusals and their classification.
"""

import io
import os
import subprocess
import sys
import zipfile
from types import ModuleType

import numpy as np
import pytest
import trimesh
from printstash_core.mesh.similarity import GeometryError
from printstash_core.mesh.similarity.budgets import MAX_ANALYSIS_VERTICES

from app.modules.media import three_mf_native
from app.modules.media import three_mf_package as package
from app.modules.media.mesh_telemetry import NativeFallback, NativePreflight
from app.modules.media.native_entry import NativeEntry
from app.modules.media.three_mf_native import NativeUnavailable, read_scene
from tests.factories.content import zip_bytes
from tests.factories.geometry import tetrahedron, three_mf
from tests.factories.three_mf_pilot import opc_package
from tests.fixtures.native_extension import (
    with_native_extension as with_native_extension,
)
from tests.fixtures.native_extension import (
    without_native_extension as without_native_extension,
)
from tests.paths import BACKEND_DIR

MATERIALS = "http://schemas.microsoft.com/3dmanufacturing/material/2015/02"
PART_LINK = (
    b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    b'<Relationship Id="part" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"'
    b' Target="/3D/Objects/part.model"/></Relationships>'
)
FACE_BUDGET = 2_000_000
TETRAHEDRON_VERTICES = [[0, 0, 0], [10, 0, 0], [1, 20, 0], [2, 3, 30]]
TETRAHEDRON_FACES = [[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]]


def _write(tmp_path, payload: bytes):
    path = tmp_path / "package.3mf"
    path.write_bytes(payload)
    return path


def _root(payload: bytes) -> bytes:
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        return archive.read("3D/3dmodel.model")


def _with_external_part(part: bytes, *, linked: bool = True) -> bytes:
    """A root that places object 7 from ``3D/Objects/part.model``.

    Producers link every part from the root's relationships; ``linked=False``
    leaves only the production path to it.
    """
    extras = {"3D/Objects/part.model": part}
    if linked:
        extras["3D/_rels/3dmodel.model.rels"] = PART_LINK
    return three_mf(
        meshes={},
        assemblies={2: [(7, None)]},
        build=((2, None),),
        external_paths={7: "/3D/Objects/part.model"},
        extras=extras,
    )


def _read_large_under_ceiling(tmp_path, headroom_mib: int) -> tuple[str, bool]:
    """The code a large read raises once memory runs out ``headroom_mib`` above
    the interpreter's own size, and whether the native mesh kernel was loaded.

    The real fault, induced with a real ceiling after a small read has loaded
    what a worker preloads, including any native kernel.
    """
    small = _write(tmp_path, three_mf())
    large = tmp_path / "large.3mf"
    large.write_bytes(three_mf(meshes={1: trimesh.creation.icosphere(subdivisions=7)}))
    source = """
import resource
import sys
from pathlib import Path
from printstash_core.mesh.similarity import GeometryError
from app.modules.media.three_mf_native import _MESH_BUFFERS, read_scene
read_scene(Path(sys.argv[1]), max_faces=2_000_000)
kernel = _MESH_BUFFERS.available()
with open("/proc/self/status") as status:
    size = next(int(line.split()[1]) * 1024 for line in status if line.startswith("VmSize:"))
ceiling = size + int(sys.argv[3]) * 1024 * 1024
resource.setrlimit(resource.RLIMIT_AS, (ceiling, ceiling))
try:
    read_scene(Path(sys.argv[2]), max_faces=2_000_000)
except GeometryError as exc:
    print(exc.code, kernel)
"""
    completed = subprocess.run(
        [sys.executable, "-c", source, str(small), str(large), str(headroom_mib)],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
        cwd=BACKEND_DIR,
        env={**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"},
    )
    code, kernel = (completed.stdout.split() or [completed.stderr, ""])[:2]
    return code, kernel == "True"


class TestReadScene:
    def test_reads_a_mesh_resource(self, tmp_path):
        scene = read_scene(_write(tmp_path, three_mf()), max_faces=FACE_BUDGET)

        (resource,) = scene.resources
        assert resource.resource_id == "3D/3dmodel.model#1"
        np.testing.assert_array_equal(resource.vertices, TETRAHEDRON_VERTICES)
        np.testing.assert_array_equal(resource.faces, TETRAHEDRON_FACES)

    def test_returns_arrays_in_the_xml_readers_types(self, tmp_path):
        scene = read_scene(_write(tmp_path, three_mf()), max_faces=FACE_BUDGET)

        (resource,) = scene.resources
        assert (resource.vertices.dtype, resource.faces.dtype) == (
            np.float64,
            np.int64,
        )

    def test_rounds_coordinates_to_single_precision(self, tmp_path):
        mesh = tetrahedron()
        mesh.vertices += 0.1

        scene = read_scene(
            _write(tmp_path, three_mf(meshes={1: mesh})), max_faces=FACE_BUDGET
        )

        np.testing.assert_array_equal(
            scene.resources[0].vertices,
            mesh.vertices.astype(np.float32).astype(np.float64),
        )

    @pytest.mark.parametrize(
        ("unit", "scale"),
        [
            ("micron", 0.001),
            ("millimeter", 1.0),
            ("centimeter", 10.0),
            ("inch", 25.4),
            ("foot", 304.8),
            ("meter", 1000.0),
        ],
        ids=lambda value: str(value),
    )
    def test_scales_coordinates_by_the_model_unit(self, tmp_path, unit, scale):
        scene = read_scene(_write(tmp_path, three_mf(unit=unit)), max_faces=FACE_BUDGET)

        np.testing.assert_allclose(
            scene.resources[0].vertices,
            np.array(TETRAHEDRON_VERTICES) * scale,
            rtol=1e-7,
        )

    def test_places_components_through_their_transforms(self, tmp_path):
        payload = three_mf(
            assemblies={2: [(1, "1 0 0 0 1 0 0 0 1 20 0 0")]},
            build=((2, "1 0 0 0 1 0 0 0 1 0 40 0"),),
        )

        scene = read_scene(_write(tmp_path, payload), max_faces=FACE_BUDGET)

        (instance,) = scene.instances
        np.testing.assert_array_equal(instance.transform[:3, 3], [20, 40, 0])

    def test_follows_a_production_path_into_another_part(self, tmp_path):
        part = _root(three_mf(meshes={7: tetrahedron()}, build=()))

        scene = read_scene(
            _write(tmp_path, _with_external_part(part)), max_faces=FACE_BUDGET
        )

        assert [resource.resource_id for resource in scene.resources] == [
            "3D/Objects/part.model#7"
        ]

    def test_extracts_only_reached_objects(self, tmp_path):
        payload = three_mf(meshes={1: tetrahedron(), 2: tetrahedron()})

        scene = read_scene(_write(tmp_path, payload), max_faces=FACE_BUDGET)

        assert [resource.resource_id for resource in scene.resources] == [
            "3D/3dmodel.model#1"
        ]

    def test_leaves_out_build_items_that_are_not_printable(self, tmp_path):
        payload = _root(
            three_mf(build=((1, None), (1, "1 0 0 0 1 0 0 0 1 50 0 0")))
        ).replace(b"<item ", b'<item printable="0" ', 1)

        scene = read_scene(
            _write(tmp_path, opc_package(zip_bytes({"3D/3dmodel.model": payload}))),
            max_faces=FACE_BUDGET,
        )

        (instance,) = scene.instances
        np.testing.assert_array_equal(instance.transform[:3, 3], [50, 0, 0])

    def test_reads_the_root_named_by_the_package_relationship(self, tmp_path):
        payload = three_mf(
            model_part="3D/root.model", relationship_target="/3D/root.model"
        )

        scene = read_scene(_write(tmp_path, payload), max_faces=FACE_BUDGET)

        assert scene.resources[0].resource_id == "3D/root.model#1"

    def test_leaves_a_package_without_opc_entries_to_the_xml_reader(self, tmp_path):
        with pytest.raises(NativeUnavailable):
            read_scene(_write(tmp_path, three_mf(opc=False)), max_faces=FACE_BUDGET)

    def test_leaves_a_required_extension_to_the_xml_reader(self, tmp_path):
        payload = _root(three_mf()).replace(
            b"<model ",
            f'<model xmlns:m="{MATERIALS}" requiredextensions="m" '.encode(),
            1,
        )

        with pytest.raises(NativeUnavailable):
            read_scene(
                _write(tmp_path, opc_package(zip_bytes({"3D/3dmodel.model": payload}))),
                max_faces=FACE_BUDGET,
            )

    def test_leaves_a_production_part_without_a_build_to_the_xml_reader(self, tmp_path):
        part = _root(three_mf(meshes={7: tetrahedron()}, build=())).replace(
            b"<build />", b""
        )

        with pytest.raises(NativeUnavailable):
            read_scene(
                _write(tmp_path, _with_external_part(part)), max_faces=FACE_BUDGET
            )

    def test_leaves_a_part_the_root_does_not_link_to_the_xml_reader(self, tmp_path):
        part = _root(three_mf(meshes={7: tetrahedron()}, build=()))

        with pytest.raises(NativeUnavailable):
            read_scene(
                _write(tmp_path, _with_external_part(part, linked=False)),
                max_faces=FACE_BUDGET,
            )

    def test_leaves_parts_in_different_units_to_the_xml_reader(self, tmp_path):
        part = _root(three_mf(meshes={7: tetrahedron()}, build=(), unit="inch"))

        with pytest.raises(NativeUnavailable):
            read_scene(
                _write(tmp_path, _with_external_part(part)), max_faces=FACE_BUDGET
            )

    def test_leaves_a_document_type_declaration_to_the_xml_reader(self, tmp_path):
        payload = b"<!DOCTYPE model>" + _root(three_mf())

        with pytest.raises(NativeUnavailable):
            read_scene(
                _write(tmp_path, opc_package(zip_bytes({"3D/3dmodel.model": payload}))),
                max_faces=FACE_BUDGET,
            )

    def test_leaves_geometry_beyond_single_precision_to_the_xml_reader(self, tmp_path):
        mesh = tetrahedron()
        mesh.vertices += 1e9

        with pytest.raises(NativeUnavailable):
            read_scene(
                _write(tmp_path, three_mf(meshes={1: mesh})), max_faces=FACE_BUDGET
            )

    def test_leaves_a_placement_beyond_single_precision_to_the_xml_reader(
        self, tmp_path
    ):
        payload = three_mf(build=((1, "1 0 0 0 1 0 0 0 1 1000000000 0 0"),))

        with pytest.raises(NativeUnavailable):
            read_scene(_write(tmp_path, payload), max_faces=FACE_BUDGET)

    def test_leaves_a_transform_beyond_single_precision_range_to_the_xml_reader(
        self, tmp_path
    ):
        payload = three_mf(build=((1, "1e308 0 0 0 1e308 0 0 0 1e308 0 0 0"),))

        with pytest.raises(NativeUnavailable):
            read_scene(_write(tmp_path, payload), max_faces=FACE_BUDGET)

    def test_leaves_more_entries_than_the_xml_reader_accepts_to_it(self, tmp_path):
        entries = {f"Metadata/{index}.txt": b"" for index in range(4096)}
        payload = opc_package(
            zip_bytes({"3D/3dmodel.model": _root(three_mf()), **entries})
        )

        with pytest.raises(NativeUnavailable):
            read_scene(_write(tmp_path, payload), max_faces=FACE_BUDGET)

    def test_leaves_a_package_lib3mf_refuses_to_the_xml_reader(self, tmp_path):
        payload = _root(three_mf()).replace(b'v1="0"', b'v1="99"', 1)

        with pytest.raises(NativeUnavailable):
            read_scene(
                _write(tmp_path, opc_package(zip_bytes({"3D/3dmodel.model": payload}))),
                max_faces=FACE_BUDGET,
            )

    def test_a_fallback_names_one_of_the_known_reasons(self):
        with pytest.raises(TypeError, match="NativeFallback"):
            NativeUnavailable("free text")  # type: ignore[arg-type]

    def test_leaves_a_second_model_element_to_the_xml_reader(self, tmp_path):
        model = _root(three_mf())
        payload = opc_package(zip_bytes({"3D/3dmodel.model": model + model}))

        with pytest.raises(NativeUnavailable, match="second model element") as caught:
            read_scene(_write(tmp_path, payload), max_faces=FACE_BUDGET)
        assert caught.value.reason is NativeFallback.SECOND_MODEL

    def test_leaves_a_build_item_before_the_model_to_the_xml_reader(self, tmp_path):
        payload = opc_package(
            zip_bytes({"3D/3dmodel.model": b'<item objectid="1"/>' + _root(three_mf())})
        )

        with pytest.raises(
            NativeUnavailable, match="structure before the model element"
        ):
            read_scene(_write(tmp_path, payload), max_faces=FACE_BUDGET)

    def test_leaves_excess_scene_resources_to_the_xml_reader(self, tmp_path):
        mesh = tetrahedron()
        payload = three_mf(
            meshes={key: mesh for key in range(1, three_mf_native.MAX_RESOURCES + 2)}
        )

        with pytest.raises(NativeUnavailable, match="scene resource limit"):
            read_scene(_write(tmp_path, payload), max_faces=FACE_BUDGET)

    def test_leaves_excess_build_items_to_the_xml_reader(self, tmp_path):
        payload = three_mf(build=((1, None),) * (three_mf_native.MAX_BUILD_ITEMS + 1))

        with pytest.raises(NativeUnavailable, match="scene resource limit"):
            read_scene(_write(tmp_path, payload), max_faces=FACE_BUDGET)

    def test_leaves_excess_component_references_to_the_xml_reader(self, tmp_path):
        payload = three_mf(
            assemblies={2: [(1, None)] * (three_mf_native.MAX_RESOURCES + 1)},
            build=((2, None),),
        )

        with pytest.raises(NativeUnavailable, match="scene resource limit"):
            read_scene(_write(tmp_path, payload), max_faces=FACE_BUDGET)

    def test_leaves_every_package_to_the_xml_reader_without_lib3mf(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(three_mf_native, "_BINDING", None)

        with pytest.raises(NativeUnavailable):
            read_scene(_write(tmp_path, three_mf()), max_faces=FACE_BUDGET)

    def test_refuses_faces_over_the_callers_budget(self, tmp_path):
        with pytest.raises(GeometryError, match="resource_limit"):
            read_scene(_write(tmp_path, three_mf()), max_faces=3)

    @pytest.mark.parametrize("headroom_mib", [8, 16], ids=["lib3mf", "arrays"])
    def test_reports_running_out_of_memory_as_a_resource_limit(
        self, tmp_path, headroom_mib
    ):
        # lib3mf's allocations fail at 8 MiB, the scene's arrays at 16 MiB.
        assert _read_large_under_ceiling(tmp_path, headroom_mib) == (
            "resource_limit",
            False,
        )


def _admitted(path) -> three_mf_native.AdmittedPreflight:
    """The preflight answer admission proves while it bounds *path*."""
    from app.modules.media.three_mf_bounds import bounds

    measured = bounds(
        path,
        face_cap=FACE_BUDGET,
        max_model_bytes=three_mf_native.max_model_bytes(),
        wall_seconds=60.0,
        cpu_seconds=60.0,
    )
    assert measured is not None and measured.preflight is not None
    return measured.preflight


def _no_worker_preflight(monkeypatch) -> None:
    def scanned(_path):
        raise AssertionError("the worker scanned a package admission proved")

    monkeypatch.setattr(three_mf_native, "_preflight", scanned)


def _unprintable_items() -> bytes:
    """Three placements of one object; the first and last do not print."""
    head, *items = _root(
        three_mf(
            build=(
                (1, None),
                (1, "1 0 0 0 1 0 0 0 1 50 0 0"),
                (1, "1 0 0 0 1 0 0 0 1 0 50 0"),
            )
        )
    ).split(b"<item ")
    flags = (b'printable="0" ', b'printable="1" ', b'printable="false" ')
    model = head + b"".join(
        b"<item " + flag + item for flag, item in zip(flags, items, strict=True)
    )
    return opc_package(zip_bytes({"3D/3dmodel.model": model}))


# Each package lib3mf reads, by what the preflight decides about it: its unit,
# which build items print and the transforms placing them.
_ADMITTED_PACKAGES = {
    "plain": lambda: three_mf(),
    "inch": lambda: three_mf(unit="inch"),
    "micron": lambda: three_mf(unit="micron"),
    "placed-components": lambda: three_mf(
        assemblies={2: [(1, "1 0 0 0 1 0 0 0 1 20 0 0")]},
        build=((2, "0 1 0 -1 0 0 0 0 1 0 40 0"), (1, None)),
    ),
    "unprintable-items": lambda: _unprintable_items(),
    "relationship-root": lambda: three_mf(
        model_part="3D/root.model", relationship_target="/3D/root.model"
    ),
}


class TestAdmittedPreflight:
    """Admission's answer replaces the worker's scan without changing the scene."""

    @pytest.mark.parametrize("package", list(_ADMITTED_PACKAGES), ids=str)
    def test_reads_the_scene_the_worker_preflight_reads(
        self, tmp_path, monkeypatch, package
    ):
        path = _write(tmp_path, _ADMITTED_PACKAGES[package]())
        scanned, scanned_by = three_mf_native.read_scene_with_preflight(
            path, max_faces=FACE_BUDGET
        )
        admitted = _admitted(path)
        _no_worker_preflight(monkeypatch)

        reused, reused_by = three_mf_native.read_scene_with_preflight(
            path, max_faces=FACE_BUDGET, admitted=admitted
        )

        assert (scanned_by, reused_by) == (
            NativePreflight.WORKER,
            NativePreflight.ADMISSION,
        )
        assert [r.resource_id for r in reused.resources] == [
            r.resource_id for r in scanned.resources
        ]
        for left, right in zip(reused.resources, scanned.resources, strict=True):
            np.testing.assert_array_equal(left.vertices, right.vertices)
            np.testing.assert_array_equal(left.faces, right.faces)
        assert [i.resource_id for i in reused.instances] == [
            i.resource_id for i in scanned.instances
        ]
        for left, right in zip(reused.instances, scanned.instances, strict=True):
            np.testing.assert_array_equal(left.transform, right.transform)

    def test_carries_the_preflights_own_answer(self, tmp_path):
        path = _write(tmp_path, _ADMITTED_PACKAGES["unprintable-items"]())

        admitted = _admitted(path)

        assert (
            three_mf_native.package.UNITS[admitted.answer.unit],
            admitted.answer.printable,
        ) == three_mf_native._preflight(path)
        assert admitted.answer.printable == (False, True, False)

    def test_scans_a_file_rewritten_since_admission(self, tmp_path):
        path = _write(tmp_path, three_mf())
        admitted = _admitted(path)
        path.write_bytes(three_mf(unit="inch"))

        scene, preflight = three_mf_native.read_scene_with_preflight(
            path, max_faces=FACE_BUDGET, admitted=admitted
        )

        assert preflight is NativePreflight.WORKER
        np.testing.assert_allclose(
            scene.resources[0].vertices, np.array(TETRAHEDRON_VERTICES) * 25.4
        )

    def test_scans_a_file_replaced_under_the_same_name(self, tmp_path):
        path = _write(tmp_path, three_mf())
        admitted = _admitted(path)
        replacement = tmp_path / "replacement.3mf"
        replacement.write_bytes(three_mf(unit="inch"))
        replacement.replace(path)

        _scene, preflight = three_mf_native.read_scene_with_preflight(
            path, max_faces=FACE_BUDGET, admitted=admitted
        )

        assert preflight is NativePreflight.WORKER

    def test_scans_an_archive_whose_directory_differs(self, tmp_path):
        from dataclasses import replace

        path = _write(tmp_path, three_mf())
        admitted = replace(_admitted(path), directory="0" * 64)

        _scene, preflight = three_mf_native.read_scene_with_preflight(
            path, max_faces=FACE_BUDGET, admitted=admitted
        )

        assert preflight is NativePreflight.WORKER

    def test_scans_under_a_different_model_limit(self, tmp_path, monkeypatch):
        from app.core.config import _overlay

        path = _write(tmp_path, three_mf())
        admitted = _admitted(path)
        monkeypatch.setitem(_overlay, "mesh_3mf_max_xml_mb", 1)

        _scene, preflight = three_mf_native.read_scene_with_preflight(
            path, max_faces=FACE_BUDGET, admitted=admitted
        )

        assert preflight is NativePreflight.WORKER

    def test_a_vanished_file_is_refused_as_the_preflight_refuses_it(self, tmp_path):
        path = _write(tmp_path, three_mf())
        admitted = _admitted(path)
        path.unlink()

        with pytest.raises(NativeUnavailable) as caught:
            read_scene(path, max_faces=FACE_BUDGET, admitted=admitted)

        assert caught.value.reason is NativeFallback.UNREADABLE_PACKAGE

    def test_lib3mf_still_owns_its_refusals(self, tmp_path, monkeypatch):
        payload = _root(three_mf()).replace(b'v1="0"', b'v1="99"', 1)
        path = _write(tmp_path, opc_package(zip_bytes({"3D/3dmodel.model": payload})))
        admitted = _admitted(path)
        _no_worker_preflight(monkeypatch)

        with pytest.raises(NativeUnavailable) as caught:
            read_scene(path, max_faces=FACE_BUDGET, admitted=admitted)

        assert caught.value.reason is NativeFallback.LIB3MF_REFUSED

    def test_round_trips_through_the_worker_argument(self, tmp_path):
        import json

        admitted = _admitted(
            _write(tmp_path, _ADMITTED_PACKAGES["unprintable-items"]())
        )

        decoded = three_mf_native.AdmittedPreflight.decode(
            json.loads(json.dumps(admitted.encode()))
        )

        assert decoded == admitted

    @pytest.mark.parametrize(
        "change",
        [
            {"unit": "parsec"},
            {"unit": 1},
            {"printable": "10x"},
            {"printable": [True]},
            {"printable": "1" * (three_mf_native.MAX_ADMITTED_ITEMS + 1)},
            {"source": [1, 2, 3, 4]},
            {"source": [1, 2, 3, 4, -5]},
            {"source": [1, 2, 3, 4, True]},
            {"source": "1,2,3,4,5"},
            {"directory": "A" * 64},
            {"directory": "0" * 63},
            {"max_model_bytes": 0},
            {"max_model_bytes": "1"},
            {"extra": 1},
        ],
        ids=[
            "unknown-unit",
            "unit-type",
            "printable-text",
            "printable-type",
            "too-many-items",
            "short-source",
            "negative-source",
            "boolean-source",
            "source-type",
            "directory-case",
            "directory-length",
            "zero-limit",
            "limit-type",
            "extra-field",
        ],
    )
    def test_refuses_a_malformed_worker_argument(self, change):
        valid = {
            "unit": "millimeter",
            "printable": "10",
            "source": [1, 2, 3, 4, 5],
            "directory": "0" * 64,
            "max_model_bytes": 1024,
        }
        three_mf_native.AdmittedPreflight.decode(valid)

        with pytest.raises(ValueError, match="admitted preflight"):
            three_mf_native.AdmittedPreflight.decode({**valid, **change})

    def test_refuses_a_missing_field(self):
        with pytest.raises(ValueError, match="admitted preflight"):
            three_mf_native.AdmittedPreflight.decode({"unit": "millimeter"})


@pytest.fixture
def mesh_kernel(with_native_extension, monkeypatch):
    """The built extension's mesh kernel, counting the meshes it widens."""
    entry = NativeEntry("widen_mesh", "MESH_BUFFER_ABI", 1)
    monkeypatch.setattr(three_mf_native, "_MESH_BUFFERS", entry)
    module = entry.module()
    assert module is not None
    calls = []
    kernel = module.widen_mesh

    def counted(*args):
        calls.append(args[0].shape)
        return kernel(*args)

    monkeypatch.setattr(module, "widen_mesh", counted)
    return calls


def _portable(monkeypatch) -> None:
    monkeypatch.setattr(three_mf_native._MESH_BUFFERS, "module", lambda: None)


def _widen_both(monkeypatch, vertices, faces, unit):
    """Both implementations' outputs, or the reason each refused."""
    outcomes = []
    for portable in (False, True):
        with monkeypatch.context() as scoped:
            if portable:
                _portable(scoped)
            try:
                outcomes.append(three_mf_native._widened(vertices, faces, unit))
            except NativeUnavailable as exc:
                outcomes.append(exc.reason)
    return outcomes


def _assert_same_bits(native, portable) -> None:
    assert native[0].dtype == portable[0].dtype == np.float64
    assert native[1].dtype == portable[1].dtype == np.int64
    assert native[0].shape == portable[0].shape
    assert native[1].shape == portable[1].shape
    assert native[0].tobytes() == portable[0].tobytes()
    assert native[1].tobytes() == portable[1].tobytes()
    assert native[0].flags.writeable and native[1].flags.writeable


_REACH = three_mf_native.SINGLE_PRECISION_REACH_MM
_FACES = np.array([[0, 1, 2], [2, 1, np.iinfo(np.uint32).max]], dtype=np.uint32)


class TestWidenedMesh:
    """The native kernel writes the bits the NumPy expressions produce."""

    @pytest.mark.parametrize("unit", sorted(package.UNITS.values()))
    @pytest.mark.parametrize(
        "coordinates",
        [
            [[0.1, -3.75, 1e-30]],
            [[-0.0, 0.0, -0.0]],
            [[_REACH, -_REACH, 0.0]],
            [[np.nextafter(np.float32(_REACH), np.float32(0)), 1.0, 2.0]],
            [[np.nextafter(np.float32(_REACH), np.float32(np.inf)), 1.0, 2.0]],
            [[np.float32(np.finfo(np.float32).max), 0.0, 0.0]],
            [[np.nan, 0.0, 0.0]],
            [[0.0, np.inf, 0.0]],
            [[0.0, 0.0, -np.inf]],
            [[2.0, 1.0, 1.0], [1.0, 1.0, np.nan]],
        ],
        ids=[
            "fractions",
            "signed-zero",
            "reach",
            "below-reach",
            "past-reach",
            "float32-max",
            "nan",
            "infinity",
            "negative-infinity",
            "late-nan",
        ],
    )
    def test_matches_numpy(self, mesh_kernel, monkeypatch, coordinates, unit):
        vertices = np.array(coordinates, dtype=np.float32)

        native, portable = _widen_both(monkeypatch, vertices, _FACES, unit)

        if isinstance(portable, NativeFallback):
            assert native is portable is NativeFallback.GEOMETRY_PRECISION
        else:
            _assert_same_bits(native, portable)
        assert mesh_kernel == [vertices.shape]

    @pytest.mark.parametrize("unit", [0.001, 25.4])
    def test_reach_is_inclusive_after_scaling(self, mesh_kernel, monkeypatch, unit):
        exact = np.float32(_REACH / unit)
        # The largest float32 whose scaled double stays within reach.
        while float(np.float64(exact) * unit) > _REACH:
            exact = np.nextafter(exact, np.float32(0))
        beyond = np.nextafter(exact, np.float32(np.inf))
        inside = np.array([[exact, -exact, 0.0]], dtype=np.float32)
        outside = np.array([[0.0, -beyond, 0.0]], dtype=np.float32)

        native, portable = _widen_both(monkeypatch, inside, _FACES, unit)
        _assert_same_bits(native, portable)
        assert (
            _widen_both(monkeypatch, outside, _FACES, unit)
            == [NativeFallback.GEOMETRY_PRECISION] * 2
        )

    def test_matches_numpy_across_blocks(self, mesh_kernel, monkeypatch):
        rng = np.random.default_rng(7)
        vertices = (rng.standard_normal((10_007, 3)) * 200).astype(np.float32)
        vertices[::97] *= -0.0
        faces = rng.integers(0, 2**32, (20_011, 3), dtype=np.uint32)

        native, portable = _widen_both(monkeypatch, vertices, faces, 25.4)

        _assert_same_bits(native, portable)

    @pytest.mark.parametrize("at", [0, 4095, 4096, 9000])
    def test_refuses_a_value_in_any_block(self, mesh_kernel, monkeypatch, at):
        vertices = np.ones((3334, 3), dtype=np.float32)
        vertices.reshape(-1)[at] = np.nan

        assert (
            _widen_both(monkeypatch, vertices, _FACES, 1.0)
            == [NativeFallback.GEOMETRY_PRECISION] * 2
        )

    def test_widens_an_empty_mesh(self, mesh_kernel, monkeypatch):
        vertices = np.empty((0, 3), dtype=np.float32)
        faces = np.empty((0, 3), dtype=np.uint32)

        native, portable = _widen_both(monkeypatch, vertices, faces, 1.0)

        _assert_same_bits(native, portable)

    def test_numpy_widens_without_the_extension(
        self, without_native_extension, monkeypatch
    ):
        entry = NativeEntry("widen_mesh", "MESH_BUFFER_ABI", 1)
        monkeypatch.setattr(three_mf_native, "_MESH_BUFFERS", entry)
        vertices = np.array([[-0.0, 1.5, _REACH / 25.4]], dtype=np.float32)

        scaled, indices = three_mf_native._widened(vertices, _FACES, 25.4)

        assert entry.module() is None
        assert scaled.tobytes() == (vertices.astype(np.float64) * 25.4).tobytes()
        assert indices.tobytes() == _FACES.astype(np.int64).tobytes()

    def test_numpy_widens_for_another_kernel_contract(self, monkeypatch):
        module = ModuleType("printstash_native")
        module.MESH_BUFFER_ABI = 2  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "printstash_native", module)
        entry = NativeEntry("widen_mesh", "MESH_BUFFER_ABI", 1)
        monkeypatch.setattr(three_mf_native, "_MESH_BUFFERS", entry)

        scaled, _ = three_mf_native._widened(
            np.array([[1.0, 2.0, 3.0]], dtype=np.float32), _FACES, 10.0
        )

        assert entry.module() is None
        np.testing.assert_array_equal(scaled, [[10.0, 20.0, 30.0]])


def _buffers(vertex_rows: int = 2, face_rows: int = 2):
    return (
        np.ones((vertex_rows, 3), dtype=np.float32),
        np.zeros((face_rows, 3), dtype=np.uint32),
        np.empty((vertex_rows, 3), dtype=np.float64),
        np.empty((face_rows, 3), dtype=np.int64),
    )


def _kernel() -> ModuleType:
    module = three_mf_native._MESH_BUFFERS.module()
    assert module is not None
    return module


def _over_input(buffers):
    """Positions written over the storage that holds the vertices."""
    storage = np.zeros(48, dtype=np.uint8)
    vertices = storage[:24].view(np.float32).reshape(2, 3)
    positions = storage.view(np.float64).reshape(2, 3)
    return vertices, buffers[1], positions, buffers[3]


def _readonly(array):
    array.flags.writeable = False
    return array


class TestMeshKernelBuffers:
    """The kernel refuses buffers that do not describe one mesh's outputs."""

    @pytest.mark.parametrize(
        "change",
        [
            lambda b: (b[0], b[1], b[2][:1], b[3]),
            lambda b: (b[0], b[1], b[2], b[3][:1]),
            lambda b: (b[0][:, :2].copy(), b[1], b[2][:, :2].copy(), b[3]),
            lambda b: (np.asfortranarray(np.ones((2, 3), np.float32)), *b[1:]),
            lambda b: (b[0], b[1], b[2][::-1], b[3]),
            lambda b: (b[0], b[1], _readonly(b[2]), b[3]),
            lambda b: (b[0], b[1], b[2], _readonly(b[3])),
            lambda b: _over_input(b),
            lambda b: (b[0], b[1], b[2], b[2].view(np.int64)),
        ],
        ids=[
            "position-rows",
            "index-rows",
            "position-columns",
            "fortran-order",
            "reversed-output",
            "readonly-positions",
            "readonly-indices",
            "output-over-input",
            "outputs-overlap",
        ],
    )
    def test_refuses_mismatched_buffers(self, mesh_kernel, change):
        module = _kernel()
        vertices, faces, positions, indices = change(_buffers())

        with pytest.raises(ValueError, match="invalid_mesh_buffers"):
            module.widen_mesh(vertices, faces, 1.0, _REACH, positions, indices)

    @pytest.mark.parametrize(
        ("unit", "reach"),
        [
            (0.0, _REACH),
            (-1.0, _REACH),
            (np.nan, _REACH),
            (np.inf, _REACH),
            (1.0, -1.0),
            (1.0, np.inf),
            (1.0, np.nan),
        ],
    )
    def test_refuses_an_invalid_scale(self, mesh_kernel, unit, reach):
        module = _kernel()

        with pytest.raises(ValueError, match="invalid_mesh_buffers"):
            module.widen_mesh(*_buffers()[:2], unit, reach, *_buffers()[2:])

    def test_refuses_more_rows_than_analysis_admits(self, mesh_kernel):
        module = _kernel()
        # Pages of an untouched np.empty are never committed.
        rows = MAX_ANALYSIS_VERTICES + 1
        vertices, faces, positions, indices = _buffers(vertex_rows=rows)

        with pytest.raises(ValueError, match="invalid_mesh_buffers"):
            module.widen_mesh(vertices, faces, 1.0, _REACH, positions, indices)

    def test_refuses_buffers_of_other_types(self, mesh_kernel):
        module = _kernel()
        vertices, faces, positions, indices = _buffers()

        with pytest.raises(BufferError):
            module.widen_mesh(
                vertices.astype(np.float64), faces, 1.0, _REACH, positions, indices
            )


class TestReadSceneThroughTheMeshKernel:
    """lib3mf's buffers reach the scene through the kernel, bit for bit."""

    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param(lambda: three_mf(), id="tetrahedron"),
            pytest.param(lambda: three_mf(unit="inch"), id="inch"),
            pytest.param(lambda: three_mf(unit="micron"), id="micron"),
            pytest.param(
                lambda: three_mf(
                    meshes={1: tetrahedron(), 3: trimesh.creation.icosphere(4)},
                    assemblies={2: [(1, None), (3, "1 0 0 0 1 0 0 0 1 5 6 7")]},
                    build=((2, None), (3, "0 1 0 -1 0 0 0 0 1 0 0 0")),
                    unit="centimeter",
                ),
                id="components",
            ),
        ],
    )
    def test_reads_the_scene_numpy_reads(
        self, mesh_kernel, monkeypatch, tmp_path, payload
    ):
        path = _write(tmp_path, payload())

        native = read_scene(path, max_faces=FACE_BUDGET)
        with monkeypatch.context() as scoped:
            _portable(scoped)
            portable = read_scene(path, max_faces=FACE_BUDGET)

        assert len(mesh_kernel) == len(native.resources)
        assert [r.resource_id for r in native.resources] == [
            r.resource_id for r in portable.resources
        ]
        for ours, theirs in zip(native.resources, portable.resources, strict=True):
            _assert_same_bits(
                (ours.vertices, ours.faces), (theirs.vertices, theirs.faces)
            )
        assert [(i.resource_id, i.transform.tobytes()) for i in native.instances] == [
            (i.resource_id, i.transform.tobytes()) for i in portable.instances
        ]

    def test_leaves_geometry_beyond_single_precision_to_the_xml_reader(
        self, mesh_kernel, tmp_path
    ):
        mesh = tetrahedron()
        mesh.vertices[2] = [0, 0, 65_536.01]

        with pytest.raises(NativeUnavailable) as raised:
            read_scene(
                _write(tmp_path, three_mf(meshes={1: mesh})), max_faces=FACE_BUDGET
            )

        assert raised.value.reason is NativeFallback.GEOMETRY_PRECISION
        assert len(mesh_kernel) == 1

    def test_keeps_a_coordinate_at_the_reach(self, mesh_kernel, tmp_path):
        mesh = tetrahedron()
        mesh.vertices[2] = [0, -65_536, 65_536]

        scene = read_scene(
            _write(tmp_path, three_mf(meshes={1: mesh})), max_faces=FACE_BUDGET
        )

        assert scene.resources[0].vertices[2].tolist() == [0.0, -65_536.0, 65_536.0]

    @pytest.mark.parametrize("headroom_mib", [8, 16], ids=["lib3mf", "arrays"])
    def test_reports_running_out_of_memory_as_a_resource_limit(
        self, with_native_extension, tmp_path, headroom_mib
    ):
        assert _read_large_under_ceiling(tmp_path, headroom_mib) == (
            "resource_limit",
            True,
        )
