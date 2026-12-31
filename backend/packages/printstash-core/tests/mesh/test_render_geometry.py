"""Render preparation preserves relative coordinates without flattening scene faces.

Output chunk order must reproduce materialized geometry across placement edges.
Limits are applied before render buffers, and source arrays remain unchanged.
"""

from types import SimpleNamespace

import numpy as np
import pytest

from printstash_core.mesh.render_geometry import (
    _crease_normals,
    face_frame_reference,
    normal_kernels,
    prepare_mesh,
    prepare_mesh_render,
    prepare_scene,
    prepare_scene_render,
    weld_positions,
)
from printstash_core.mesh.similarity import GeometryError
from printstash_core.mesh.similarity.components import (
    ExpandedScene,
    Instance,
    MeshResource,
)


class TestPrepareScene:
    @pytest.mark.parametrize("size", [1, 5, 20])
    def test_yields_repeatable_chunks_in_placement_order(self, size):
        vertices = np.array([[0.0, 0, 0], [10, 0, 0], [1, 20, 0], [2, 3, 30]])
        faces = np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]])
        reflected = np.diag([-2.0, 2, 2, 1])
        reflected[:3, 3] = [100, 0, 0]
        scene = ExpandedScene(
            (MeshResource("part", vertices, faces),),
            (Instance("part", np.eye(4)), Instance("part", reflected)),
        )
        expected_points = np.concatenate(
            (vertices, vertices * [-2, 2, 2] + [100, 0, 0])
        )
        expected_relative = (expected_points - [50, 20, 30]).astype(np.float32)
        expected_faces = np.concatenate((faces, faces[:, ::-1] + 4))
        originals = vertices.tobytes(), faces.tobytes(), reflected.tobytes()

        prepared = prepare_scene(scene)
        first = tuple(prepared.face_chunks(size))
        repeated = tuple(prepared.face_chunks(size))

        np.testing.assert_array_equal(prepared.vertices, expected_relative)
        assert prepared.vertices.dtype == np.float32
        assert prepared.face_count == 8
        assert all(0 < len(chunk) <= size for chunk in first)
        np.testing.assert_array_equal(np.concatenate(first), expected_faces)
        np.testing.assert_array_equal(np.concatenate(repeated), expected_faces)
        assert (vertices.tobytes(), faces.tobytes(), reflected.tobytes()) == originals

    @pytest.mark.parametrize("size", [0, -1, True, 1.0])
    def test_rejects_invalid_chunk_size(self, size):
        scene = ExpandedScene(
            (MeshResource("part", np.eye(3), np.array([[0, 1, 2]])),),
            (Instance("part", np.eye(4)),),
        )
        prepared = prepare_scene(scene)

        with pytest.raises(ValueError, match="invalid_render_chunk"):
            tuple(prepared.face_chunks(size))

    @pytest.mark.parametrize(
        "vertex_count,face_count,instances",
        [(3, 1_000_001, 2), (3_000_001, 1, 2), (3, 1, 2049)],
    )
    def test_rejects_source_limits_before_render_allocation(
        self, monkeypatch, vertex_count, face_count, instances
    ):
        scene = ExpandedScene(
            (
                MeshResource(
                    "part",
                    np.broadcast_to(np.array([[0.0, 0, 0]]), (vertex_count, 3)),
                    np.broadcast_to(np.array([[0, 1, 2]]), (face_count, 3)),
                ),
            ),
            (Instance("part", np.eye(4)),) * instances,
        )

        def allocate(*_args, **_kwargs):
            raise AssertionError("refused scene allocated render output")

        monkeypatch.setattr(np, "empty", allocate)
        with pytest.raises(GeometryError, match="scene_resource_limit"):
            prepare_scene(scene)

    def test_rejects_relative_render_numeric_overflow(self):
        scene = ExpandedScene(
            (MeshResource("part", np.eye(3), np.array([[0, 1, 2]])),),
            (Instance("part", np.diag([1e300, 1e300, 1e300, 1])),),
        )

        with pytest.raises(GeometryError, match="numeric_range"):
            prepare_scene(scene)


@pytest.fixture
def source_mesh():
    return SimpleNamespace(
        vertices=np.array([[0.0, 0, 0], [10, 0, 0], [1, 20, 0], [2, 3, 30]]),
        faces=np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]], dtype=np.int64),
    )


class TestPrepareMeshRender:
    @pytest.mark.parametrize(
        ("vertices", "faces", "expected_face_normals"),
        [
            pytest.param(
                [[0, 0, 0], [10, 0, 0], [0, 10, 0]],
                [[0, 1, 2]],
                [[0, 0, 1]],
                id="plane",
            ),
            pytest.param(
                [[0, 0, 0], [10, 0, 0], [20, 0, 0]],
                [[0, 1, 2]],
                [[0, 0, 0]],
                id="degenerate-face",
            ),
            pytest.param(
                [[0, 0, 0], [10, 0, 0], [0, 10, 0]],
                [[0, 1, 2], [0, 2, 1]],
                [[0, 0, 1], [0, 0, -1]],
                id="opposed-faces",
            ),
        ],
    )
    def test_preserves_face_normals_across_degenerate_or_opposed_faces(
        self, vertices, faces, expected_face_normals
    ):
        source = SimpleNamespace(
            vertices=np.asarray(vertices, dtype=np.float64),
            faces=np.asarray(faces, dtype=np.int64),
        )

        prepared = prepare_mesh_render(source, face_chunk_size=1)

        assert prepared is not None
        np.testing.assert_array_equal(
            prepared.corner_normals,
            np.repeat(np.asarray(expected_face_normals)[:, None, :], 3, axis=1),
        )

    def test_snapshots_source_geometry(self, source_mesh):
        prepared = prepare_mesh_render(source_mesh, face_chunk_size=2)
        assert prepared is not None
        positions = prepared.vertices.copy()
        indices = np.concatenate(tuple(prepared.face_chunks(2)))
        source_mesh.vertices[:] += [100, 200, 300]
        source_mesh.faces[:] = source_mesh.faces[:, ::-1]
        np.testing.assert_array_equal(prepared.vertices, positions)
        np.testing.assert_array_equal(
            np.concatenate(tuple(prepared.face_chunks(3))), indices
        )

    @pytest.mark.parametrize(
        "field",
        ["vertices", "position_ids", "corner_normals"],
        ids=["positions", "weld-ids", "normals"],
    )
    def test_rejects_cached_array_mutation(self, source_mesh, field):
        prepared = prepare_mesh_render(source_mesh)
        assert prepared is not None
        cached = getattr(prepared, field)
        assert cached.flags.writeable is False
        with pytest.raises(ValueError):
            cached.flat[0] = 0

    def test_retains_source_buffers_unchanged(self, source_mesh):
        original = source_mesh.vertices.tobytes(), source_mesh.faces.tobytes()
        prepared = prepare_mesh_render(source_mesh)
        assert prepared is not None
        assert prepared.face_count == 4
        assert prepared.vertices.dtype == np.float32
        assert prepared.position_ids.dtype == np.int64
        assert prepared.corner_normals.dtype == np.float32
        assert (source_mesh.vertices.tobytes(), source_mesh.faces.tobytes()) == original

    @pytest.mark.parametrize(
        "size", [0, -1, True, 1.0], ids=["zero", "negative", "boolean", "float"]
    )
    def test_rejects_invalid_normal_preparation_chunk(self, source_mesh, size):
        with pytest.raises(ValueError, match="invalid_render_chunk"):
            prepare_mesh_render(source_mesh, face_chunk_size=size)

    def test_returns_no_preparation_for_empty_source(self):
        assert prepare_mesh_render(None) is None


class TestPrepareSceneRender:
    def test_snapshots_unique_resources_for_repeated_placements(self, source_mesh):
        transforms = np.tile(np.eye(4), (64, 1, 1))
        transforms[1::2, 0, 0] = -2
        transforms[:, 0, 3] = np.arange(64) * 50
        scene = ExpandedScene(
            (MeshResource("part", source_mesh.vertices, source_mesh.faces),),
            tuple(Instance("part", transform) for transform in transforms),
        )
        original = (
            source_mesh.vertices.tobytes(),
            source_mesh.faces.tobytes(),
            transforms.tobytes(),
        )
        prepared = prepare_scene_render(scene, face_chunk_size=5)
        positions = prepared.vertices.copy()
        indices = np.concatenate(tuple(prepared.face_chunks(5)))
        assert prepared.face_count == 256
        assert (
            source_mesh.vertices.tobytes(),
            source_mesh.faces.tobytes(),
            transforms.tobytes(),
        ) == original
        source_mesh.vertices[:] += [100, 200, 300]
        source_mesh.faces[:] = source_mesh.faces[:, ::-1]
        transforms[:] = np.eye(4)
        np.testing.assert_array_equal(prepared.vertices, positions)
        np.testing.assert_array_equal(
            np.concatenate(tuple(prepared.face_chunks(7))), indices
        )

    def test_preserves_prepared_indices_after_chunk_mutation(self, source_mesh):
        scene = ExpandedScene(
            (MeshResource("part", source_mesh.vertices, source_mesh.faces),),
            (Instance("part", np.eye(4)),) * 2,
        )
        prepared = prepare_scene_render(scene)
        first = tuple(prepared.face_chunks(5))
        expected = np.concatenate(first).copy()
        assert first[0].flags.writeable is False
        with pytest.raises(ValueError):
            first[0][0, 0] = 0
        np.testing.assert_array_equal(
            np.concatenate(tuple(prepared.face_chunks(3))), expected
        )

    def test_refuses_scene_budget_before_cached_preparation(
        self, source_mesh, monkeypatch
    ):
        scene = ExpandedScene(
            (MeshResource("part", source_mesh.vertices, source_mesh.faces),),
            (Instance("part", np.eye(4)),) * 2049,
        )

        def allocate(*args, **kwargs):
            raise AssertionError("refused scene allocated cached render buffers")

        monkeypatch.setattr(np, "empty", allocate)
        with pytest.raises(GeometryError, match="scene_resource_limit"):
            prepare_scene_render(scene)


class TestDeferredNormalHelpers:
    def test_reuses_canonical_welding_without_requantizing(
        self, source_mesh, monkeypatch
    ):
        from printstash_core.mesh import render_geometry

        expected = render_geometry.prepare_mesh_render(source_mesh)
        geometry = render_geometry.prepare_mesh(source_mesh)
        identities = render_geometry.weld_positions(geometry)
        assert not identities.flags.writeable
        monkeypatch.setattr(
            render_geometry,
            "weld_positions",
            lambda *_: pytest.fail("welding repeated"),
        )
        actual = render_geometry.prepare_normals(geometry, position_ids=identities)
        np.testing.assert_array_equal(actual.position_ids, expected.position_ids)
        np.testing.assert_array_equal(actual.corner_normals, expected.corner_normals)

    @pytest.mark.parametrize(
        "identities", [[0, 1], [-1, 0, 1, 2], [0, 1, 2, 4], [0.0, 1.0, 2.0, 3.0]]
    )
    def test_rejects_invalid_shared_identities(self, source_mesh, identities):
        from printstash_core.mesh import render_geometry

        geometry = render_geometry.prepare_mesh(source_mesh)
        with pytest.raises(ValueError, match="invalid_render_welding"):
            render_geometry.prepare_normals(
                geometry, position_ids=np.asarray(identities)
            )


class TestPrepareNormals:
    def test_scopes_face_batches_to_one_render(self, source_mesh):
        batches = []

        class Capture:
            def weld_ids(self, vertices, step):
                return None

            def crease_normals(self, *args):
                return None

            def face_frame(self, points):
                batches.append(points)
                return face_frame_reference(points)

        with (
            pytest.raises(RuntimeError, match="interrupted"),
            normal_kernels(Capture()),
        ):
            captured = prepare_mesh_render(source_mesh, face_chunk_size=1)
            raise RuntimeError("interrupted")

        reference = prepare_mesh_render(source_mesh)

        assert captured is not None and reference is not None
        assert [len(block) for block in batches] == [1, 1, 1, 1]
        np.testing.assert_array_equal(
            np.concatenate(batches), reference.vertices[source_mesh.faces]
        )
        assert captured.corner_normals.tobytes() == reference.corner_normals.tobytes()

    @pytest.mark.parametrize("chunk_size", [1, 2, 8])
    def test_preserves_corner_normal_bits_across_creases(self, chunk_size):
        vertices = np.array([[0, 0, 0], [4, 0, 0], [1, 3, 0], [1, 3, 0.7], [1, 3, 2.1]])
        faces = np.array([[0, 1, 2], [0, 1, 3], [0, 1, 4], [0, 1, 1]])
        source = SimpleNamespace(vertices=vertices, faces=faces)
        geometry = prepare_mesh(source)
        assert geometry is not None

        # Use the previous vectorized arithmetic as an oracle on the same
        # NumPy build. The mesh contains a smooth join, a crease and a zero edge.
        points = geometry.vertices[faces].astype(np.float64)
        edges = points[:, [1, 2, 0]] - points
        cross = np.cross(edges[:, 0], -edges[:, 2])
        lengths = np.linalg.norm(cross, axis=1, keepdims=True)
        face_normals = (cross / np.where(lengths == 0, 1, lengths)).astype(np.float32)
        edge_lengths = np.linalg.norm(edges, axis=2, keepdims=True)
        edges /= np.where(edge_lengths == 0, 1, edge_lengths)
        cosines = -np.sum(edges * edges[:, [2, 0, 1]], axis=2)
        angles = np.arccos(np.clip(cosines, -1, 1)).astype(np.float32)
        identities = weld_positions(geometry)
        expected = _crease_normals(
            face_normals,
            angles.ravel(),
            identities[faces].astype(np.int32).ravel(),
            int(identities.max()) + 1,
        )

        actual = prepare_mesh_render(source, face_chunk_size=chunk_size)

        assert actual is not None
        np.testing.assert_array_equal(
            actual.corner_normals.view(np.uint32), expected.view(np.uint32)
        )

    def test_blends_a_dense_fan_of_faces_at_a_shared_vertex(self):
        # 510 shared faces exceed the pair budget. Their tips meet at a
        # shallow crease, so matching normals must still be averaged.
        vertices = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 1, 0.2]])
        faces = np.tile([[0, 1, 2], [0, 1, 3]], (255, 1))

        result = prepare_mesh_render(SimpleNamespace(vertices=vertices, faces=faces))

        tilted = np.array([0, -0.2, 1]) / np.sqrt(1.04)
        mean = tilted + [0, 0, 1]
        expected = mean / np.linalg.norm(mean)
        np.testing.assert_allclose(
            result.corner_normals[:, 0],
            np.broadcast_to(expected, (510, 3)),
            atol=1e-6,
        )

    def test_rejects_a_geometry_stream_shorter_than_its_declared_face_count(self):
        from printstash_core.mesh.render_geometry import (
            PreparedRenderGeometry,
            prepare_normals,
        )

        vertices = np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0]])
        geometry = PreparedRenderGeometry(
            vertices, 2, lambda _: iter([np.array([[0, 1, 2]])])
        )

        with pytest.raises(ValueError, match="invalid_render_face_count"):
            prepare_normals(geometry)
