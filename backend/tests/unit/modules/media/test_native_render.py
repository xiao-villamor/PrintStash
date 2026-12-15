"""The optional native render kernels: fallback, compatibility and byte parity.

``TestNativeKernels`` builds ``printstash_native`` from ``backend/rust``
(see ``tests/fixtures/native_extension.py``); the others run without it.
"""

from __future__ import annotations

import hashlib
import sys
from types import ModuleType

import numpy as np
import pytest
from printstash_core.mesh import rasterizer as core
from printstash_core.mesh.floor_grid import paint_reference
from printstash_core.mesh.preview_profile import ThumbnailSupersample
from printstash_core.mesh.render_geometry import (
    PreparedRenderGeometry,
    face_frame_reference,
    prepare_mesh_render,
    weld_positions,
)

from app.core.config import _overlay
from app.modules.media import mesh_render, native_camera, native_render
from app.modules.media.mesh_telemetry import NativeRenderState
from tests.fixtures.native_extension import importable
from tests.fixtures.native_extension import (
    native_extension_dir as native_extension_dir,
)
from tests.fixtures.native_extension import (
    with_native_extension as with_native_extension,
)


@pytest.fixture(autouse=True)
def fresh_process_state(monkeypatch):
    """Each test sees a process that has not consulted the kernels yet."""
    monkeypatch.setattr(native_render, "_stats", native_render.NativeStats())
    monkeypatch.setattr(native_render, "_module", None)
    monkeypatch.setattr(native_render, "_verified", {})
    monkeypatch.setattr(native_render, "_template_checks", None)


def _torus(around: int = 48, section: int = 24, layers: int = 1):
    import trimesh

    torus = trimesh.creation.torus(4, 1, around, section)
    mesh = trimesh.util.concatenate(
        [torus.copy().apply_translation([0, 0, 0.12 * k]) for k in range(layers)]
    )
    assert isinstance(mesh, trimesh.Trimesh)
    return mesh


def _cover(mesh) -> str:
    image = mesh_render.render_mesh_thumbnail(
        mesh, "fixture", 640, 480, output_format="WEBP"
    )
    assert image is not None
    return hashlib.sha256(image).hexdigest()


def _reference_cover(mesh) -> str:
    image = core.render_mesh_thumbnail(
        mesh,
        "fixture",
        640,
        480,
        rasterise_triangles=core._rasterise_triangles,
        output_format="WEBP",
        supersample=mesh_render.studio_supersample(),
    )
    assert image is not None
    return hashlib.sha256(image).hexdigest()


def _fake_extension(**attributes: object) -> ModuleType:
    module = ModuleType("printstash_native")
    for name, value in attributes.items():
        setattr(module, name, value)
    return module


class TestFallback:
    def test_defers_a_tall_frame_to_the_host_filter_order(self, monkeypatch):
        rgba = np.arange(10 * 4 * 4, dtype=np.uint8).reshape(10, 4, 4)

        def unexpected():
            pytest.fail("the fixed horizontal-first kernel cannot handle tall images")

        monkeypatch.setattr(native_render, "kernels", unexpected)
        result = core.postprocess_rgba(rgba, 2, 5, finish_2x=native_camera._finish_2x)

        assert result == core.postprocess_rgba(rgba, 2, 5)

    @pytest.mark.parametrize("reason", ["missing", "incompatible"])
    def test_retains_pillow_without_matching_native_reduction(
        self, reason, monkeypatch
    ):
        module = (
            _fake_extension(finish_studio_2x=lambda *_: b"incorrect")
            if reason == "incompatible"
            else _fake_extension()
        )
        monkeypatch.setattr(native_render, "kernels", lambda: module)
        pixels = np.full((24, 32, 4), [245, 100, 25, 144], np.uint8)

        result = core.postprocess_rgba(
            pixels, 16, 12, finish_2x=native_camera._finish_2x
        )

        assert result == core.postprocess_rgba(pixels, 16, 12)

    @pytest.mark.parametrize(
        "reason", ["missing", "strided", "unrepresentable", "infinite"]
    )
    def test_keeps_numpy_when_positions_cannot_be_packed(
        self, reason, monkeypatch
    ) -> None:
        module = _fake_extension()
        vertices = np.arange(30, dtype=np.float32).reshape(-1, 3)
        if reason == "unrepresentable":
            module.weld_ids = lambda *_: None
        elif reason != "missing":
            module.weld_ids = lambda *_: pytest.fail("unusable vertices")
            if reason == "strided":
                vertices = vertices[::-1]
            else:
                vertices *= np.float32(1e20)
        monkeypatch.setattr(native_render, "kernels", lambda: module)
        geometry = PreparedRenderGeometry(vertices, 0, lambda _: iter(()))

        with np.errstate(over="ignore"):
            expected = weld_positions(geometry)
            with mesh_render._cpu_kernels(studio=True):
                actual = weld_positions(geometry)

        np.testing.assert_array_equal(actual, expected)
        assert not actual.flags.writeable

    @pytest.mark.parametrize("reason", ["missing", "strided", "oversized"])
    def test_keeps_the_reference_for_unsupported_face_batches(
        self, reason, monkeypatch
    ) -> None:
        module = _fake_extension()
        points = np.arange(18, dtype=np.float32).reshape(-1, 3, 3)
        if reason != "missing":
            module.face_frame = lambda *_: pytest.fail("unusable batch")
            points = (
                points[:, ::-1]
                if reason == "strided"
                else np.tile(points, (32_001, 1, 1))
            )
        monkeypatch.setattr(native_render, "kernels", lambda: module)

        actual = native_render.face_frame(points)

        for result, expected in zip(actual, face_frame_reference(points), strict=True):
            assert result.tobytes() == expected.tobytes()

    def test_a_missing_module_renders_the_reference(self, monkeypatch) -> None:
        monkeypatch.setitem(sys.modules, "printstash_native", None)
        mesh = _torus()

        assert _cover(mesh) == _reference_cover(mesh)
        snapshot = native_render.stats()
        assert snapshot["state"] is NativeRenderState.MISSING
        assert snapshot["raster_native"] == snapshot["grid_native"] == 0

    @pytest.mark.parametrize(
        ("attributes", "reason"),
        [
            ({"ABI": 1}, "abi=1"),
            (
                {"ABI": 2, "AsciiStlReader": len, "cover_spans": len},
                "missing=cover_depth_normals",
            ),
        ],
        ids=["other-abi", "missing-kernel"],
    )
    def test_an_incompatible_module_renders_the_reference(
        self, monkeypatch, attributes, reason
    ) -> None:
        monkeypatch.setitem(
            sys.modules, "printstash_native", _fake_extension(**attributes)
        )
        mesh = _torus()

        assert _cover(mesh) == _reference_cover(mesh)
        assert native_render.kernels() is None
        snapshot = native_render.stats()
        assert snapshot["state"] is NativeRenderState.INCOMPATIBLE
        assert snapshot["reason"].startswith(reason)

    def test_reports_no_renderer_until_consulted(self) -> None:
        assert native_render.renderer_since(native_render.counters()) is None

    def test_reports_the_fallback_state_for_a_render(self, monkeypatch) -> None:
        monkeypatch.setitem(sys.modules, "printstash_native", None)
        before = native_render.counters()
        _cover(_torus())

        renderer = native_render.renderer_since(before)
        assert renderer is not None
        assert renderer.state is NativeRenderState.MISSING
        assert renderer.raster_native == renderer.shader_checks == 0

    def test_require_fails_without_the_module(self, monkeypatch, capsys) -> None:
        monkeypatch.setitem(sys.modules, "printstash_native", None)

        assert native_render.main(["--require"]) == 1


class TestTemplateChecks:
    @pytest.mark.parametrize("reply", [None, -9, 32, 255, 4])
    def test_leaves_local_checks_intact_after_incomplete_verification(
        self, monkeypatch, reply
    ):
        extension = _fake_extension()
        monkeypatch.setattr(native_render, "kernels", lambda: extension)

        native_camera.warm_template(lambda _probe: reply)

        assert native_render.template_checks(extension) is None
        assert native_render._verified == {}
        assert native_render.counters().delegated_checks == 0

    def test_binds_inherited_checks_to_the_loaded_extension(self, monkeypatch):
        extension = _fake_extension()
        monkeypatch.setattr(native_render, "kernels", lambda: extension)
        allowed = native_render.StudioCheck.ROTATION

        native_camera.warm_template(lambda _probe: int(allowed))

        assert native_camera._ordered_rotation(extension)
        assert not native_camera._ordered_rotation(_fake_extension())

    def test_keeps_legacy_shaders_eligible_without_optional_kernels(self, monkeypatch):
        extension = _fake_extension()
        monkeypatch.setattr(native_render, "kernels", lambda: extension)
        monkeypatch.setattr(native_render, "_verify_default", lambda: True)

        native_camera.warm_template(lambda probe: probe())

        assert (
            native_render.template_checks(extension) == native_render.StudioCheck.SHADER
        )

    @pytest.mark.parametrize(
        "shader,points,vertices,pillow,creases",
        [
            (True, True, True, False, False),
            (True, True, False, True, True),
            (True, False, False, True, True),
            (False, True, True, True, True),
            (False, False, False, False, False),
        ],
    )
    def test_declines_mismatched_host_kernels_independently(
        self, monkeypatch, shader, points, vertices, pillow, creases
    ):
        extension = _fake_extension(
            MAX_CREASE_DEGREE=32, crease_normals=lambda *_: None
        )
        monkeypatch.setattr(native_render, "kernels", lambda: extension)
        with monkeypatch.context() as checks:
            checks.setattr(native_render, "_verify_default", lambda: shader)
            checks.setattr(native_camera, "_ordered_rotation", lambda _: points)
            checks.setattr(native_camera, "_ordered_vertices", lambda _: vertices)
            checks.setattr(native_camera, "_matches_pillow", lambda _: pillow)
            checks.setattr(native_render, "_ordered_crease_sums", lambda _: creases)
            native_camera.warm_template(lambda probe: probe())

        assert native_camera._ordered_rotation(extension) is points
        assert native_camera._ordered_vertices(extension) is vertices
        assert native_camera._matches_pillow(extension) is pillow
        assert native_render._can_stream_creases(extension) is creases
        assert next(iter(native_render._verified.values())) == (shader, -1)


class TestDelegatedVerification:
    def test_explains_its_usage(self, capsys) -> None:
        assert native_render.main([]) == 2
        assert "usage:" in capsys.readouterr().out

    def test_the_verify_child_refuses_without_the_module(self, monkeypatch) -> None:
        monkeypatch.setitem(sys.modules, "printstash_native", None)

        with pytest.raises(RuntimeError, match="native_render_kernels_unavailable"):
            native_render.main(["--verify-default"])

    def test_warm_starts_no_check_without_the_module(self, monkeypatch) -> None:
        import subprocess

        monkeypatch.setitem(sys.modules, "printstash_native", None)
        monkeypatch.setattr(
            subprocess, "run", lambda *_a, **_k: pytest.fail("no check to delegate")
        )

        native_render.warm()

        assert native_render._verified == {}

    def test_warm_records_no_verdict_when_the_check_cannot_start(
        self, monkeypatch
    ) -> None:
        import subprocess

        started: list[object] = []

        def unavailable(*args, **_kwargs):
            started.append(args)
            raise OSError("interpreter missing")

        monkeypatch.setattr(native_render, "kernels", lambda: _fake_extension())
        monkeypatch.setattr(subprocess, "run", unavailable)

        native_render.warm()

        assert started
        assert native_render._verified == {}
        assert native_render.counters().delegated_checks == 0

    def test_warm_records_no_verdict_from_a_failed_check(self, monkeypatch) -> None:
        import subprocess

        monkeypatch.setattr(native_render, "kernels", lambda: _fake_extension())
        started: list[object] = []

        def failed(*args, **_kwargs):
            started.append(args)
            return subprocess.CompletedProcess(
                [], 1, stdout=b"verified=true\n", stderr=b"Traceback\nboom\n"
            )

        monkeypatch.setattr(subprocess, "run", failed)

        native_render.warm()

        assert started
        assert native_render._verified == {}
        assert native_render.counters().delegated_checks == 0


class TestShaderRecognition:
    def test_recognises_the_studio_shader_by_its_fields(self) -> None:
        look = next(iter(core.STUDIO_LOOKS.values()))
        shade = core.make_preview_shade(look.albedo, look.lighting)

        key = native_render._shader_key(shade, np.full(3, 255, np.float32))

        assert key is not None
        vectors, scalars, base = key
        assert vectors[0] == tuple(shade.key_dir) and vectors[-1] == tuple(shade.body)
        assert scalars[0] == look.lighting.ambient
        assert base == (255.0, 255.0, 255.0)

    def test_any_other_shader_keeps_numpy_shading(self) -> None:
        look = next(iter(core.STUDIO_LOOKS.values()))
        shade = core.make_preview_shade(look.albedo, look.lighting)

        class Tinted(core.PreviewShade):
            pass

        tinted = Tinted(**{f: getattr(shade, f) for f in shade.__dataclass_fields__})
        base = np.full(3, 255, np.float32)
        assert native_render._shader_key(lambda n: n, base) is None
        assert native_render._shader_key(tinted, base) is None
        assert native_render._shader_key(shade, base.astype(np.float64)) is None


@pytest.mark.usefixtures("with_native_extension")
class TestNativeKernels:
    def test_reuses_each_host_check_across_covers(self, monkeypatch):
        module = native_render.kernels()
        assert module is not None
        mesh = _torus()
        expected = _reference_cover(mesh)
        checks = (
            native_camera._ordered_rotation,
            native_camera._ordered_vertices,
            native_camera._matches_pillow,
            native_render._ordered_crease_sums,
        )

        # Simulate the verifier in one process. Its local caches must not
        # supply any results to the template or to the two subsequent jobs.
        def isolate(probe):
            result = probe()
            for check in checks:
                check.cache_clear()
            return result

        native_camera.warm_template(isolate)
        assert native_render.template_checks(module) is not None
        before = native_render.counters()

        def unexpected(*_a, **_kw):
            pytest.fail("qualification repeated")

        monkeypatch.setattr(native_render, "_verify_default", unexpected)
        monkeypatch.setattr(native_render, "_self_check", unexpected)
        monkeypatch.setattr(native_render, "_ordered_crease_sums", unexpected)
        monkeypatch.setattr(module, "rotate_vertices", unexpected)
        monkeypatch.setattr(module, "rotate_points", unexpected)

        for _ in range(2):
            assert _cover(mesh) == expected
        after = native_render.counters()
        assert after.delegated_checks == before.delegated_checks == 1
        assert after.self_checks == before.self_checks
        assert after.inherited_shader_hits > before.inherited_shader_hits

    @pytest.mark.parametrize("width,height", [(1, 1), (2, 4), (19, 11), (640, 480)])
    def test_matches_pillow_at_partial_alpha_edges(self, width, height):
        module = native_render.kernels()
        assert module is not None
        rng = np.random.default_rng(817)
        rgba = rng.integers(0, 256, (2 * height, 2 * width, 4), dtype=np.uint8)
        rgba[: height // 2, :, 3] = 0
        rgba[height:, :width, 3] = 255
        weights = core.vignette_weights(width, height)
        rgba.flags.writeable = False
        expected = core.postprocess_rgba(
            rgba, width, height, supersample=ThumbnailSupersample.X2
        )

        assert native_camera._finish_2x(rgba, weights) == expected.rgba

    @pytest.mark.parametrize(
        "reason", ["size", "frame", "stride", "weight", "dimension", "nan"]
    )
    def test_rejects_bad_studio_reduction_buffers(self, reason):
        module = native_render.kernels()
        assert module is not None
        width = 641 if reason == "size" else 10
        rgba = np.zeros((12, 2 * width, 4), np.uint8)
        weights = np.ones((6, width), np.float32)
        if reason == "frame":
            rgba = rgba[:-1]
        if reason == "stride":
            rgba = rgba[:, ::-1]
        if reason == "weight":
            weights = weights[::-1]
        if reason == "dimension":
            weights = weights.reshape(-1)
        if reason == "nan":
            weights[0, 0] = np.nan

        with pytest.raises(ValueError, match="invalid_studio_view"):
            module.finish_studio_2x(rgba, weights)

    def test_welds_unaligned_packet_vertices(self) -> None:
        vertices = np.array([[2, 0, 0], [1, 0, 0], [2, 0, 0]], dtype=np.float32)
        packet = b"\0" + vertices.tobytes()
        positions = np.frombuffer(packet, dtype=np.float32, offset=1).reshape(-1, 3)

        result = native_render.weld_ids(positions, 1.0)

        np.testing.assert_array_equal(result, [1, 0, 1])

    def test_unaligned_face_coordinates_preserve_the_reference_frame(self) -> None:
        triangle = np.eye(3, dtype=np.float32)
        packet = b"\0" + triangle.tobytes()
        points = np.frombuffer(packet, dtype=np.float32, offset=1).reshape(1, 3, 3)

        actual = native_render.face_frame(points)

        for result, expected in zip(actual, face_frame_reference(points), strict=True):
            assert result.tobytes() == expected.tobytes()

    def test_studio_position_ids_match_the_sorted_numpy_groups(
        self, monkeypatch
    ) -> None:
        module = native_render.kernels()
        assert module is not None
        original = module.weld_ids
        sizes = []

        def capture(vertices, step):
            sizes.append(len(vertices))
            return original(vertices, step)

        monkeypatch.setattr(module, "weld_ids", capture)
        vertices = (
            np.random.default_rng(128).normal(size=(30_000, 3)).astype(np.float32)
        )
        vertices[1::3] = vertices[::3]
        vertices[2::3] = vertices[::3] + 1e-5
        geometry = PreparedRenderGeometry(vertices, 0, lambda _: iter(()))
        reference = weld_positions(geometry)

        with mesh_render._cpu_kernels(studio=True):
            result = weld_positions(geometry)

        assert sizes == [len(vertices)]
        assert result.dtype == np.int64 and not result.flags.writeable
        np.testing.assert_array_equal(result, reference)

    def test_respects_the_signed_grid_limits_at_rounding_ties(self) -> None:
        vertices = np.zeros((8, 3), np.float32)
        vertices[:, 0] = [1.5, 0.5, -0.5, -1.5, -2.5, 2.5, -(2**20), 2**20 - 1]

        result = native_render.weld_ids(vertices, 1.0)

        np.testing.assert_array_equal(result, [3, 2, 2, 1, 1, 3, 0, 4])
        vertices[-1, 0] += 1
        assert native_render.weld_ids(vertices, 1.0) is None

    @pytest.mark.parametrize(
        ("shape", "step"),
        [
            ((0, 3), 1.0),
            ((2, 4), 1.0),
            ((6_000_001, 3), 1.0),
            ((2, 3), 0.0),
            ((2, 3), np.inf),
            ((2, 3), np.nan),
        ],
    )
    def test_rejects_invalid_weld_inputs(self, shape, step) -> None:
        module = native_render.kernels()
        assert module is not None

        with pytest.raises(ValueError, match="invalid_weld_input"):
            module.weld_ids(np.empty(shape, np.float32), step)

    def test_face_frames_match_numpy_bits(self) -> None:
        triangles = (
            np.random.default_rng(413).normal(size=(64_000, 3, 3)).astype(np.float32)
        )
        triangles[0] = 0
        triangles[1, 1] = triangles[1, 0]
        triangles[2] = triangles[3, ::-1]
        triangles[4] = np.eye(3) * np.finfo(np.float32).max
        triangles[5] = np.eye(3) * np.finfo(np.float32).tiny
        before = triangles.tobytes()
        triangles.flags.writeable = False

        actual = native_render.face_frame(triangles)

        for result, expected in zip(
            actual, face_frame_reference(triangles), strict=True
        ):
            assert (result.shape, result.dtype) == (expected.shape, expected.dtype)
            assert result.tobytes() == expected.tobytes()
        assert triangles.tobytes() == before

    @pytest.mark.parametrize(
        "shape", [(0, 3, 3), (2, 9), (3, 3, 2), (64_001, 3, 3), (2, 3, 3)]
    )
    def test_rejects_invalid_face_batches(self, shape) -> None:
        module = native_render.kernels()
        assert module is not None
        points = np.zeros(shape, np.float32)
        if shape == (2, 3, 3):
            points = points[::-1]

        with pytest.raises(ValueError, match="invalid_face_batch"):
            module.face_frame(points)

    def test_only_studio_preparation_uses_native_faces(self, monkeypatch) -> None:
        module = native_render.kernels()
        assert module is not None
        original = module.face_frame
        sizes = []

        def capture(points):
            sizes.append(len(points))
            return original(points)

        monkeypatch.setattr(module, "face_frame", capture)
        mesh = _torus()
        with mesh_render._cpu_kernels(studio=True):
            studio = prepare_mesh_render(mesh)
        with mesh_render._cpu_kernels(studio=False):
            reference = prepare_mesh_render(mesh)

        assert sizes == [len(mesh.faces)]
        assert studio is not None and reference is not None
        assert studio.corner_normals.tobytes() == reference.corner_normals.tobytes()

    @pytest.mark.parametrize("supersample", list(ThumbnailSupersample))
    def test_covers_match_the_reference_bytes(self, monkeypatch, supersample) -> None:
        monkeypatch.setitem(_overlay, "model_thumbnail_supersample", supersample)
        mesh = _torus(180, 90, layers=3)

        native = _cover(mesh)
        snapshot = native_render.stats()

        assert native == _reference_cover(mesh)
        assert snapshot["state"] is NativeRenderState.NATIVE
        assert snapshot["raster_native"] > 0 and snapshot["raster_reference"] == 0
        assert snapshot["grid_native"] == 1
        assert snapshot["shade_native_blocks"] > 0

    def test_studio_batches_keep_all_scanlines_in_the_extension(self, monkeypatch):
        module = native_render.kernels()
        assert module is not None

        def no_intermediate(*_args):
            pytest.fail("the camera exported an intermediate buffer")

        monkeypatch.setattr(module, "cover_spans", no_intermediate)
        monkeypatch.setattr(module, "cover_depth_shade", no_intermediate)
        # An identity transform does not depend on host matrix accumulation.
        monkeypatch.setattr(native_camera, "_ordered_vertices", lambda _: True)
        mesh = prepare_mesh_render(_torus())
        assert mesh is not None
        rotation = np.eye(3)

        def render(renderer):
            return core.render_prepared_pixels(
                mesh,
                "fixture",
                80,
                60,
                view_rotation=rotation,
                face_chunk_size=137,
                rasterise_triangles=renderer,
            )

        expected = render(core._rasterise_triangles)
        with mesh_render._cpu_kernels(studio=True) as renderer:
            actual = render(renderer)
        assert actual is not None and actual == expected
        assert native_render.stats()["raster_native"] > 1

    @pytest.mark.parametrize("reason", ["missing", "incompatible"])
    def test_unavailable_studio_camera_keeps_the_block_renderer(
        self, monkeypatch, reason
    ):
        module = native_render.kernels()
        assert module is not None
        if reason == "missing":
            monkeypatch.delattr(module, "StudioView")
        else:
            monkeypatch.setattr(native_camera, "_ordered_vertices", lambda _: False)
        mesh = _torus()
        assert _cover(mesh) == _reference_cover(mesh)
        assert native_render.stats()["raster_native"] > 0

    def test_keeps_the_native_filter_when_the_host_declines_camera_math(
        self, monkeypatch
    ):
        module = native_render.kernels()
        assert module is not None
        assert native_camera._matches_pillow(module)
        original = module.finish_studio_2x
        sizes = []

        def observe(frame, brightness):
            sizes.append(frame.shape)
            return original(frame, brightness)

        monkeypatch.setattr(native_camera, "_ordered_vertices", lambda _: False)
        monkeypatch.setattr(module, "finish_studio_2x", observe)
        mesh = prepare_mesh_render(_torus())
        assert mesh is not None
        expected = core.render_prepared_pixels(
            mesh, "reference", 80, 60, supersample=ThumbnailSupersample.X2
        )
        with mesh_render._cpu_kernels(studio=True) as renderer:
            actual = core.render_prepared_pixels(
                mesh,
                "fallback",
                80,
                60,
                rasterise_triangles=renderer,
                supersample=ThumbnailSupersample.X2,
            )

        assert actual is not None and actual == expected
        assert sizes == [(120, 160, 4)]

    def test_studio_camera_keeps_first_winners_at_equal_depth(self):
        module = native_render.kernels()
        assert module is not None
        points = np.array([[-2, 2, 0], [2, 2, 0], [-2, -2, 0], [3, 2, 0]], np.float32)
        params = native_render._shader_key(*native_render._default_shader())
        camera = module.StudioView(points, np.eye(3).tolist(), 1, 8, 8, params)
        assert tuple(camera.bounds()) == (-2.0, 3.0, -2.0, 2.0)
        first = np.array([[0, 1, 2]], np.int64)
        up = np.array([[[0.0, 0.0, 1.0]] * 3], np.float32)
        count, charged, batches = camera.draw(first, up, (0, 0), 1.0)
        assert count == batches == 1 and charged > 0
        frame, painted = camera.finish()
        assert painted
        before = np.frombuffer(frame, np.uint8).reshape(8, 8, 4)
        tied = np.array([[0, 1, 2], [0, 1, 2], [0, 3, 2]], np.int64)
        other = np.array([[[1.0, 0.0, 0.0]] * 3] * 3, np.float32)
        count, _, _ = camera.draw(tied, other, (0, 0), 1.0)
        assert count == 3
        final = np.frombuffer(camera.finish()[0], np.uint8).reshape(8, 8, 4)
        mask = before[..., 3] != 0
        assert np.array_equal(before[mask], final[mask])

    @pytest.mark.parametrize(
        "reason",
        ["strided", "length", "shape", "index", "negative", "oversize", "scale"],
    )
    def test_studio_camera_rejects_bad_batches_before_painting(self, reason):
        module = native_render.kernels()
        assert module is not None
        points = np.array([[-2, 2, 1], [2, 2, 1], [-2, -2, 1]], np.float32)
        params = native_render._shader_key(*native_render._default_shader())
        camera = module.StudioView(points, np.eye(3).tolist(), 1, 8, 8, params)
        n = 64_001 if reason == "oversize" else 2
        faces = np.tile(np.array([[0, 1, 2]], np.int64), (n, 1))
        normals = np.ones((n, 3, 3), np.float32)
        if reason == "index":
            faces[1, 2] = 3
        if reason == "negative":
            faces[1, 2] = -1
        if reason == "length":
            normals = normals[:1]
        if reason == "shape":
            normals = normals.reshape(n, 9)
        if reason == "strided":
            faces = faces[::-1]
        with pytest.raises(ValueError, match="invalid_studio_view"):
            camera.draw(faces, normals, (0, 0), 0.0 if reason == "scale" else 1.0)
        frame, painted = camera.finish()
        assert not painted and not any(frame)

    @pytest.mark.parametrize("extreme", [np.nan, np.inf, np.finfo(np.float32).max])
    def test_studio_camera_declines_extreme_positions(self, extreme):
        module = native_render.kernels()
        assert module is not None
        points = np.eye(3, dtype=np.float32)
        points[1, 0] = extreme
        params = native_render._shader_key(*native_render._default_shader())
        with pytest.raises(ValueError, match="invalid_studio_view"):
            module.StudioView(points, np.eye(3).tolist(), 1, 8, 8, params)

    def test_verifies_each_shader_once_per_process(self) -> None:
        mesh = _torus()
        before = native_render.counters()
        _cover(mesh)
        first = native_render.renderer_since(before)
        middle = native_render.counters()
        _cover(mesh)
        second = native_render.renderer_since(middle)

        assert first is not None and second is not None
        assert first.shader_checks == 1 and first.shader_check_ns > 0
        assert second.shader_checks == 0 and second.shader_cache_hits > 0
        assert second.prior_shader_check_ns == first.shader_check_ns

    def test_counts_a_verdict_from_another_process_as_inherited(
        self, monkeypatch
    ) -> None:
        native_render.warm()
        params, (verdict, _owner) = next(iter(native_render._verified.items()))
        native_render._verified[params] = (verdict, -1)
        before = native_render.counters()

        _cover(_torus())

        renderer = native_render.renderer_since(before)
        assert renderer is not None
        assert renderer.shader_checks == 0
        assert renderer.inherited_shader_hits > 0

    def test_a_failed_self_check_keeps_numpy_shading(self, monkeypatch) -> None:
        monkeypatch.setattr(native_render, "_self_check", lambda *args: False)
        mesh = _torus()

        assert _cover(mesh) == _reference_cover(mesh)
        snapshot = native_render.stats()
        assert snapshot["shade_native_blocks"] == 0
        assert snapshot["shade_numpy_blocks"] > 0
        assert snapshot["self_check_failures"] == 1

    def test_budgeted_fallback_rendering_keeps_the_reference(self) -> None:
        native_render.kernels()
        frame = np.zeros((40, 40, 3), np.uint8)
        depth = np.full((40, 40), np.inf)
        triangle = np.array([[[2, 2, 0], [30, 4, 0], [8, 30, 0]]], np.float32)
        normals = np.tile(np.array([0, 0, 1.0]), (1, 3, 1))
        shade = core.make_preview_shade(
            (0.5, 0.5, 0.5), core.STUDIO_LOOKS["sky"].lighting
        )

        native_render.rasterise(
            frame,
            depth,
            triangle,
            normals,
            shade,
            np.full(3, 255, np.float32),
            40,
            40,
            budget=core.RasterBudget(),
        )

        assert native_render.stats()["raster_reference"] == 1

    def test_floor_grid_matches_the_reference(self) -> None:
        rng = np.random.default_rng(7)
        native_render.kernels()
        for case in range(40):
            q, r = np.linalg.qr(rng.normal(size=(3, 3)))
            rotation = q * np.sign(np.diag(r))
            if rotation[2, 2] >= -1e-6:
                rotation = rotation * np.array([1, -1, -1])[:, None]
            low = rng.normal(size=3).astype(np.float32) * 10
            high = (low + np.abs(rng.normal(size=3)) * 10).astype(np.float32)
            if case % 2:
                low, high = low.astype(np.float64), high.astype(np.float64)
            frame = np.zeros((96, 128, 4), np.uint8)
            frame[rng.random((96, 128)) < 0.3, 3] = 255
            expected, actual = frame.copy(), frame.copy()
            args = (rotation, low, high, (0.0, 0.0), 6.0)
            paint_reference(expected, *args, samples=1.5)
            native_render.paint_floor_grid(actual, *args, samples=1.5)
            np.testing.assert_array_equal(expected, actual)
        assert native_render.stats()["grid_native"] > 0

    def test_require_succeeds_with_the_module(self, capsys) -> None:
        assert native_render.main(["--require"]) == 0

    def test_ships_only_the_kernels_the_application_calls(self) -> None:
        module = native_render.kernels()

        assert module is not None
        assert not hasattr(module, "verify_zip_selection")
        assert not hasattr(module, "visit_zip_fixture")

    def test_shades_only_final_depth_winners(self) -> None:
        module = native_render.kernels()
        assert module is not None
        params = native_render._shader_key(*native_render._default_shader())
        triangles = np.array(
            [[[0, 0, z], [4, 0, z], [0, 4, z]] for z in (2, 1, 1)], np.float32
        )
        # Visit the bottom row first. Pixel 3 improves once, then ties.
        spans = np.array(
            [[0, 1, 0, 2], [0, 0, 1, 1], [1, 1, 1, 1], [2, 1, 1, 1]], np.uint32
        )
        depth = np.full(4, np.inf)
        slots = np.full(4, -1, np.int32)
        image = np.zeros((4, 3), np.uint8)
        normals = np.repeat(np.eye(3)[:, None], 3, axis=1)

        hits = module.cover_depth_shade(
            triangles,
            np.full(3, 16, np.float32),
            spans,
            2,
            depth,
            slots,
            normals,
            4,
            image,
            params,
        )

        colors = np.frombuffer(
            module.preview_shade(np.eye(3), params), np.uint8
        ).reshape(3, 3)
        assert hits == 3
        assert not np.array_equal(colors[1], colors[2])
        np.testing.assert_array_equal(
            image, [[0, 0, 0], colors[0], colors[0], colors[1]]
        )
        np.testing.assert_array_equal(depth, [np.inf, 2.0, 2.0, 1.0])
        np.testing.assert_array_equal(slots, [-1] * 4)

    def test_refuses_span_bounds_larger_than_the_output(self) -> None:
        module = native_render.kernels()
        assert module is not None
        triangle = np.array([[[0, 0, 1], [2, 0, 1], [0, 2, 1]]], np.float32)
        spans = np.zeros((1, 4), np.uint32)

        with pytest.raises(ValueError, match="rows exceed the output"):
            module.cover_spans(triangle, np.array([[0, 1, 0, 1]], np.int32), spans)

    @pytest.mark.parametrize(
        "span",
        [(1, 0, 0, 1), (0, 2, 0, 1), (0, 0, 1, 2)],
        ids=["unknown-face", "row-below-frame", "past-the-right-edge"],
    )
    def test_refuses_a_span_outside_the_frame(self, span) -> None:
        module = native_render.kernels()
        assert module is not None
        triangle = np.array([[[0, 0, 1], [2, 0, 1], [0, 2, 1]]], np.float32)
        depth = np.full(4, np.inf)

        # A ValueError, not PyO3's PanicException (a BaseException).
        with pytest.raises(ValueError, match="outside the frame"):
            module.cover_depth_normals(
                triangle,
                np.array([4.0], np.float32),
                np.array([span], np.uint32),
                2,
                depth,
                np.full(4, -1, np.int32),
                np.zeros((1, 3, 3)),
                4,
            )
        assert np.isinf(depth).all()


class TestGpuRoute:
    def test_a_gpu_render_never_consults_the_native_kernels(self, monkeypatch) -> None:
        from app.modules.media import compute_render

        frame = core.RenderedPixels(640, 480, bytes(640 * 480 * 4))
        monkeypatch.setattr(compute_render, "render", lambda *args, **kwargs: (frame,))
        prepared = mesh_render.prepare_mesh_render(_torus())
        assert prepared is not None

        image = mesh_render.render_prepared_thumbnail(
            prepared, "fixture", 640, 480, output_format="WEBP"
        )

        assert image == core.encode_rendered_pixels(frame, output_format="WEBP")
        assert native_render.stats()["state"] is None


class TestImportable:
    """The import scope native tests use must not outlive them (#730)."""

    def test_unloads_a_module_imported_inside_it(self, monkeypatch, tmp_path):
        (tmp_path / "printstash_native.py").write_text("ABI = -1\n")
        monkeypatch.delitem(sys.modules, "printstash_native", raising=False)

        with pytest.MonkeyPatch.context() as scoped:
            with importable(scoped, tmp_path):
                import printstash_native  # noqa: F401

        assert "printstash_native" not in sys.modules

    def test_restores_a_module_loaded_before_it(self, monkeypatch, tmp_path):
        (tmp_path / "printstash_native.py").write_text("ABI = -1\n")
        earlier = ModuleType("printstash_native")
        monkeypatch.setitem(sys.modules, "printstash_native", earlier)

        with pytest.MonkeyPatch.context() as scoped:
            with importable(scoped, tmp_path):
                import printstash_native

                assert printstash_native is not earlier

        assert sys.modules["printstash_native"] is earlier
