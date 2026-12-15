"""Indexed 3MF resources retain their original winding and component origins."""

import math
import sys
from types import ModuleType

import numpy as np
import pytest
import trimesh
from printstash_core.mesh.measurements import VolumeUnavailable, VolumeUnavailableCause
from printstash_core.mesh.similarity import GeometryError
from printstash_core.mesh.similarity.components import (
    ExpandedScene,
    Instance,
    MeshResource,
)

from app.modules.media import mesh_measurements, native_render, scene_measurements
from app.modules.media.mesh_resources import PreparedScene
from app.modules.media.scene_measurements import measure_scene
from tests.factories.geometry import tetrahedron
from tests.fixtures.native_extension import (
    native_extension_dir as native_extension_dir,
)
from tests.fixtures.native_extension import (
    with_native_extension as with_native_extension,
)


def _scene(vertices, faces):
    return ExpandedScene(
        (MeshResource("part", vertices, faces),), (Instance("part", np.eye(4)),)
    )


class TestMeasureScene:
    @pytest.mark.parametrize("module", [None, ModuleType("printstash_native")])
    def test_an_older_extension_can_still_measure_components(self, monkeypatch, module):
        monkeypatch.setattr(native_render, "kernels", lambda: module)
        mesh = tetrahedron()
        measured = measure_scene(
            _scene(np.asarray(mesh.vertices), np.asarray(mesh.faces))
        )

        assert measured.geometry["volume_mm3"] == 1000.0


@pytest.mark.usefixtures("with_native_extension")
class TestNativeVolumeRoots:
    def test_closed_resource_skips_the_portable_mesh(self, monkeypatch):
        mesh = tetrahedron()
        scene = _scene(np.asarray(mesh.vertices), np.asarray(mesh.faces))
        monkeypatch.setitem(sys.modules, "trimesh", None)

        assert measure_scene(scene).geometry["volume_mm3"] == 1000.0

    def test_interleaved_shells_keep_their_own_first_face(self, monkeypatch):
        module = native_render.kernels()
        assert module is not None
        mesh = tetrahedron()
        vertices = np.vstack((mesh.vertices, mesh.vertices + [1e10, -1e8, 0]))
        faces = np.vstack((mesh.faces, mesh.faces + 4))[[5, 3, 0, 7, 2, 4, 6, 1]]
        scene = _scene(vertices, faces)
        before = vertices.tobytes(), faces.tobytes()
        with monkeypatch.context() as portable:
            portable.setattr(native_render, "kernels", lambda: None)
            expected = measure_scene(scene)

        # The closed, oriented result already proved the edge pairs. Materializing
        # all Trimesh edges or building its adjacency a second time is redundant.
        def unexpected(*_args, **_kwargs):
            raise AssertionError("repeated topology discovery")

        monkeypatch.setattr(trimesh.Trimesh, "is_watertight", property(unexpected))
        monkeypatch.setattr(trimesh.Trimesh, "face_adjacency", property(unexpected))
        assert measure_scene(scene) == expected
        assert expected.geometry["volume_mm3"] == 2000.0
        assert (vertices.tobytes(), faces.tobytes()) == before
        assert module.indexed_volume(vertices, faces) == 2000.0

    def test_keeps_the_portable_verdict_for_unresolved_topology(self, monkeypatch):
        module = native_render.kernels()
        assert module is not None
        mesh = tetrahedron()
        vertices = np.asarray(mesh.vertices)
        faces = np.asarray(mesh.faces)
        reverse = faces.copy()
        reverse[1] = reverse[1, ::-1]
        for corners, cause in (
            (reverse, "inconsistent_winding"),
            (faces[1:], "not_watertight"),
            (np.vstack((faces, faces)), "not_watertight"),
        ):
            scene = _scene(vertices, corners)
            with monkeypatch.context() as portable:
                portable.setattr(native_render, "kernels", lambda: None)
                expected = measure_scene(scene)
            with monkeypatch.context() as native:
                native.setitem(sys.modules, "trimesh", None)
                assert measure_scene(scene) == expected
            assert module.indexed_volume(vertices, corners) == cause

    def test_keeps_a_closed_indexed_mesh_native(self, monkeypatch):
        mesh = tetrahedron()

        def unexpected(*args):
            pytest.fail("the indexed kernel already established connectivity")

        for name in ("face_adjacency", "is_watertight", "is_winding_consistent"):
            monkeypatch.setattr(trimesh.Trimesh, name, property(unexpected))
        monkeypatch.setattr(mesh_measurements, "signed_batch_volume", unexpected)

        actual = mesh_measurements.geometry_from_mesh(mesh)

        assert actual.geometry["volume_mm3"] == 1000.0

    def test_keeps_an_admitted_resource_on_the_scalar_path(self, monkeypatch):
        mesh = tetrahedron()
        scene = _scene(np.asarray(mesh.vertices), np.asarray(mesh.faces))
        source = PreparedScene(ExpandedScene(scene.resources, scene.instances * 32))
        module = native_render.kernels()
        assert module is not None
        original = module.translated_scene

        def unexpected(*args):
            pytest.fail("a repeated placement must not recompute the source integral")

        def once(*args):
            monkeypatch.setattr(module, "translated_scene", unexpected)
            return original(*args)

        monkeypatch.setattr(module, "translated_scene", once)
        monkeypatch.setattr(module, "indexed_volume", unexpected)
        monkeypatch.setattr(scene_measurements, "_affine_scene", unexpected)
        monkeypatch.setattr(mesh_measurements, "signed_batch_volume", unexpected)
        monkeypatch.setitem(sys.modules, "trimesh", None)

        result = measure_scene(source)

        assert result.triangle_count == 128
        assert result.geometry["volume_mm3"] == 32000.0

    @pytest.mark.parametrize(
        ("source_scale", "placement_scale"),
        [(1e-110, 1e120), (1e105, 1e-100), (1.0, -2.0), (0.0, 1.0)],
    )
    def test_matches_the_signed_integral_across_the_resource_boundary(
        self, source_scale, placement_scale, monkeypatch
    ):
        mesh = tetrahedron()
        vertices = np.asarray(mesh.vertices) * source_scale
        local = _scene(vertices, np.asarray(mesh.faces))
        transform = np.diag([placement_scale] * 3 + [1.0])
        scene = ExpandedScene(local.resources, (Instance("part", transform),))
        with np.errstate(over="ignore", invalid="ignore"):
            with monkeypatch.context() as portable:
                portable.setattr(native_render, "kernels", lambda: None)
                expected = measure_scene(scene)
            assert measure_scene(scene) == expected

    def test_checks_native_input_before_allocating_an_edge_table(self):
        module = native_render.kernels()
        assert module is not None
        compute = module.indexed_volume
        faces = np.array([[0, 1, 2], [0, 2, 3]], dtype=np.int64)
        points = np.zeros((4, 3))
        for vertices, indices in (
            (points, faces[:0]),
            (points, faces.ravel()),
            (points, faces.T.copy()),
            (points, faces[::-1]),
            (points, np.empty((2_000_001, 3), np.int64)),
            (points[:0], faces),
            (np.empty((6_000_001, 3)), faces),
            (points[:3], faces),
            (points[::-1], faces),
            (points.ravel(), faces),
            (points, faces - 1),
            (points, faces + 2**32),
        ):
            with pytest.raises(ValueError, match="invalid_(indexed|volume)"):
                compute(vertices, indices)
        with pytest.raises(BufferError):
            compute(points, faces.astype(np.float64))

    @pytest.mark.parametrize(
        "count", [2, 4, 6, 8, 22, 126, 128, 130, 258, 4094, 4096, 4098, 8210]
    )
    def test_reduces_signed_terms_in_host_order(self, count):
        module = native_render.kernels()
        assert module is not None
        # Disjoint tetrahedra and an optional paired face exercise odd
        # reduction tails on either side of every native batch boundary.
        rng = np.random.default_rng(814625)
        shells, extra = divmod(count, 4)
        points = rng.normal(size=(4 * shells + (3 if extra else 0), 3)) * [
            1e-14,
            1e6,
            1e2,
        ]
        offsets = 4 * np.arange(shells, dtype=np.int64)
        faces = (np.asarray(tetrahedron().faces) + offsets[:, None, None]).reshape(
            -1, 3
        )
        origins = offsets.repeat(4)
        if extra:
            faces = np.vstack(
                [faces, 4 * shells + np.array([[0, 1, 2], [2, 1, 0]], dtype=np.int64)]
            )
            origins = np.append(origins, [4 * shells] * 2)
        # Interleaving different terms makes a linear reduction observable.
        order = np.arange(count).reshape(-1, 2).T.ravel()
        faces, origins = faces[order], origins[order]
        points.flags.writeable = False
        faces.flags.writeable = False
        a, b, c = np.moveaxis(points[faces] - points[origins, None, :], 1, 0)
        terms = np.cross(b - a, c - b)[:, 0] * (a[:, 0] + b[:, 0] + c[:, 0])
        expected = math.fsum(
            float(np.sum(terms[i : i + 4096]) / 6.0) for i in range(0, count, 4096)
        )

        assert module.indexed_volume(points, faces).hex() == expected.hex()

    @pytest.mark.parametrize("offset", [-1, 1, 2**32])
    def test_rejects_invalid_buffers_before_each_gather(self, offset):
        module = native_render.kernels()
        assert module is not None
        mesh = tetrahedron()
        faces = np.asarray(mesh.faces).copy()
        faces[-1, -1] = offset if offset < 0 else len(mesh.vertices) - 1 + offset

        with pytest.raises(ValueError, match="invalid_indexed"):
            module.indexed_volume(np.asarray(mesh.vertices), faces)


@pytest.mark.usefixtures("with_native_extension")
class TestTranslatedScene:
    def test_measures_repeated_translated_resources_in_one_native_call(
        self, monkeypatch
    ):
        mesh = tetrahedron()
        points = np.vstack((mesh.vertices, np.full((87, 3), 1e15)))
        faces = np.array(mesh.faces)
        faces[faces == 3] = 90
        points[[3, 90]] = points[[90, 3]]
        before = points.tobytes(), faces.tobytes()
        transforms = np.tile(np.eye(4), (64, 1, 1))
        transforms[:, :3, 3] = np.arange(64)[:, None] * [25.0, -50.0, 3.125]
        scene = PreparedScene(
            ExpandedScene(
                (MeshResource("part", points, faces),),
                tuple(Instance("part", t) for t in transforms),
            )
        )
        with monkeypatch.context() as portable:
            portable.setattr(native_render, "kernels", lambda: None)
            expected = measure_scene(scene)
        module = native_render.kernels()
        assert module is not None
        original = module.translated_scene
        calls = []

        def observe(resources, build):
            calls.append((len(resources), len(build)))
            return original(resources, build)

        def unexpected(*args, **kwargs):
            pytest.fail("the complete scene must reduce in a single native call")

        monkeypatch.setattr(module, "translated_scene", observe)
        monkeypatch.setattr(module, "indexed_volume", unexpected)
        monkeypatch.setattr(scene_measurements, "_affine_scene", unexpected)
        monkeypatch.setattr(np.linalg, "det", unexpected)
        actual = measure_scene(scene)

        assert calls == [(1, 64)]
        assert actual == expected
        assert actual.bounds_min == (0.0, -3150.0, 0.0)
        assert actual.bounds_max == (1585.0, 20.0, 226.875)
        assert actual.geometry["volume_mm3"] == 64000.0
        assert before == (points.tobytes(), faces.tobytes())

    @pytest.mark.parametrize(
        "kind", ["coincident", "cavity", "open", "winding", "both"]
    )
    def test_retains_the_source_topology_of_translated_pieces(self, kind, monkeypatch):
        mesh = tetrahedron()
        points, faces = np.array(mesh.vertices), np.array(mesh.faces)
        other = faces.copy()
        if kind == "cavity":
            other = other[:, ::-1].copy()
        if kind in ("both", "winding"):
            other[0] = other[0, ::-1]
        if kind in ("both", "open"):
            faces = faces[:-1]
        scene = ExpandedScene(
            (
                MeshResource("outer", points, faces),
                MeshResource(
                    "inner", points * (0.5 if kind == "cavity" else 1.0), other
                ),
            ),
            (Instance("outer", np.eye(4)), Instance("inner", np.eye(4))),
        )
        with monkeypatch.context() as portable:
            portable.setattr(native_render, "kernels", lambda: None)
            expected = measure_scene(scene)

        def unexpected(*args, **kwargs):
            pytest.fail(
                "open input must retain whole-scene topology without a local weld"
            )

        monkeypatch.setattr(scene_measurements, "_affine_scene", unexpected)
        actual = measure_scene(scene)
        assert actual == expected
        if kind == "cavity":
            assert actual.geometry["volume_mm3"] == 875.0
        elif kind == "coincident":
            assert actual.geometry["volume_mm3"] == 2000.0
        elif kind in ("open", "both"):
            assert isinstance(actual.volume, scene_measurements.VolumeTopologyRequired)

    @pytest.mark.parametrize("linear", [-1.0, 1.5, np.nextafter(1.0, 2.0)])
    def test_declines_nontranslating_transforms_before_reading_geometry(
        self, linear, monkeypatch
    ):
        module = native_render.kernels()
        assert module is not None
        transform = np.eye(4)
        transform[0, 0] = linear
        mesh = tetrahedron()
        vertices, faces = np.array(mesh.vertices), np.array(mesh.faces)
        assert (
            module.translated_scene(
                [(vertices, faces - 1)], [(0, np.eye(4)), (0, transform)]
            )
            is None
        )
        scene = ExpandedScene(
            (MeshResource("part", vertices, faces),), (Instance("part", transform),)
        )
        with monkeypatch.context() as portable:
            portable.setattr(native_render, "kernels", lambda: None)
            expected = measure_scene(scene)
        assert measure_scene(scene) == expected

    @pytest.mark.parametrize("scale", [0.0, 1e-110, 4e101, 1e105])
    def test_preserves_numeric_range_rules_for_translated_scenes(
        self, scale, monkeypatch
    ):
        mesh = tetrahedron()
        points, faces = np.array(mesh.vertices), np.array(mesh.faces)
        scene = ExpandedScene(
            (MeshResource("part", points * scale, faces),),
            (Instance("part", np.eye(4)),) * 5,
        )
        with np.errstate(over="ignore", invalid="ignore"):
            with monkeypatch.context() as portable:
                portable.setattr(native_render, "kernels", lambda: None)
                expected = measure_scene(scene)
            assert measure_scene(scene) == expected

        left, right = np.eye(4), np.eye(4)
        left[0, 3], right[0, 3] = -1e308, 1e308
        with pytest.raises(GeometryError, match="numeric_range"):
            measure_scene(
                ExpandedScene(
                    scene.resources, (Instance("part", left), Instance("part", right))
                )
            )

    def test_rejects_malformed_translation_batches(self):
        module = native_render.kernels()
        assert module is not None
        mesh = tetrahedron()
        points, faces = np.array(mesh.vertices), np.array(mesh.faces)
        source = [(points, faces)]
        build = [(0, np.eye(4))]
        for resources, placements in (
            ([], []),
            (source, []),
            (source, build * 2049),
            (source, [(1, np.eye(4))]),
            (source * 2, build * 2),
            (source, [(0, np.eye(3))]),
            ([(points, faces - 1)], build),
            ([(points, faces.ravel())], build),
            ([(points, np.empty((1_000_001, 3), dtype=np.int64))], build * 2),
        ):
            with pytest.raises(ValueError, match="invalid_"):
                module.translated_scene(resources, placements)

    def test_keeps_translated_dimensions_when_the_optional_kernel_fails(
        self, monkeypatch
    ):
        mesh = tetrahedron()
        scene = _scene(np.array(mesh.vertices), np.array(mesh.faces))
        module = native_render.kernels()
        assert module is not None

        def fail(*args):
            raise MemoryError("no room for topology")

        def repeated(*args):
            pytest.fail("a failed allocation must not start a second volume pass")

        monkeypatch.setattr(module, "translated_scene", fail)
        monkeypatch.setattr(module, "indexed_volume", repeated)
        actual = measure_scene(scene)
        assert actual.bounds_max == (10.0, 20.0, 30.0)
        assert actual.triangle_count == 4
        assert actual.volume == VolumeUnavailable(
            VolumeUnavailableCause.MEASUREMENT_FAILED
        )
