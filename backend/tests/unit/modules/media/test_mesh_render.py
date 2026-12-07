"""Choosing a camera and a shading model so a preview looks like the object.

The software rasteriser produces the thumbnail a user scans a library by, so
"correct" here means recognisable rather than geometrically defensible. Two
decisions carry that, and both have a wrong answer that still renders.

**The view.** A flat plate photographed from above is a rectangle; a solid part
from the front is a silhouette. So the camera is chosen from the geometry — front
for a Z-flat mesh, a broad-face view for an X-flat one, a Z-up hero angle for a
solid — and a front-facing flat mesh must *not* fall back to the silhouette path,
which is the case that produced featureless grey squares.

**The shading.** A smooth surface has to render as a gradient, or a curved part
looks faceted; hard edges have to stay flat, or a mechanical part looks melted.
Those two pull in opposite directions, which is why both are asserted rather than
just one.

These are pixel-level assertions on real geometry because there is no other way
to catch "it renders, and it looks wrong".
"""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from app.modules.media import mesh_render


def _tilt_matrix() -> np.ndarray:
    # Flat meshes are viewed face-on but tipped 25° around screen-X
    # (see mesh_render._front_rotation_for_thin_axis).
    tilt = np.radians(25.0)
    ct, st = np.cos(tilt), np.sin(tilt)
    return np.array([[1, 0, 0], [0, ct, -st], [0, st, ct]], dtype=np.float64)


class TestSelectViewRotation:
    def test_flat_z_mesh_keeps_the_full_broad_face_on_a_diagonal(self) -> None:
        verts = np.array(
            [
                [-5.0, -5.0, -0.2],
                [5.0, -5.0, -0.2],
                [5.0, 5.0, 0.2],
                [-5.0, 5.0, 0.2],
            ],
            dtype=np.float64,
        )

        rotation = mesh_render._select_view_rotation(verts, np)
        view = verts @ rotation.T

        azimuth = np.radians(-35.0)
        c, s = np.cos(azimuth), np.sin(azimuth)
        diagonal = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])
        expected = _tilt_matrix() @ diagonal @ np.diag([1.0, 1.0, -1.0])
        np.testing.assert_allclose(rotation, expected, atol=1e-12)
        assert np.ptp(view[:, 0]) > np.ptp(verts[:, 0])

    def test_solid_mesh_uses_z_up_hero_view(self) -> None:
        # A chunky/solid mesh gets the 3/4 "hero" view, not the flat front view.
        # Print models are Z-up, so object +Z must map to (mostly) screen-up — the
        # old view looked down the Z axis and showed the top of upright models (e.g.
        # the gathered top of a dumpling) instead of their front.
        verts = np.array(
            [
                [-1.0, -1.0, -1.0],
                [1.0, -1.0, -1.0],
                [1.0, 1.0, -1.0],
                [-1.0, 1.0, -1.0],
                [-1.0, -1.0, 1.0],
                [1.0, -1.0, 1.0],
                [1.0, 1.0, 1.0],
                [-1.0, 1.0, 1.0],
            ],
            dtype=np.float64,
        )

        rotation = mesh_render._select_view_rotation(verts, np)

        # A proper rotation, and not the flat front-view fallback.
        np.testing.assert_allclose(rotation @ rotation.T, np.eye(3), atol=1e-9)
        assert np.linalg.det(rotation) > 0.99
        assert not np.allclose(rotation, np.diag([1.0, 1.0, -1.0]))

        # Object +Z lands (mostly) on screen-up, not pointing into the screen.
        z_on_screen = rotation @ np.array([0.0, 0.0, 1.0])
        assert z_on_screen[1] > 0.8  # up
        assert abs(z_on_screen[0]) < 0.2  # not tipped sideways

    def test_flat_x_mesh_uses_broad_face_view(self) -> None:
        verts = np.array(
            [
                [-0.1, -2.0, -3.0],
                [0.1, -2.0, -3.0],
                [0.1, 2.0, 3.0],
                [-0.1, 2.0, 3.0],
            ],
            dtype=np.float64,
        )

        rotation = mesh_render._select_view_rotation(verts, np)

        expected = _tilt_matrix().T @ np.array(
            [
                [0.0, 1.0, 0.0],
                [0.0, 0.0, 1.0],
                [-1.0, 0.0, 0.0],
            ],
            dtype=np.float64,
        )
        np.testing.assert_allclose(rotation, expected, atol=1e-12)

    def test_front_facing_flat_mesh_does_not_fall_back_to_silhouette(
        self, monkeypatch
    ) -> None:
        mesh = SimpleNamespace(
            vertices=np.array(
                [
                    [-1.0, -1.0, 0.0],
                    [1.0, -1.0, 0.0],
                    [1.0, 1.0, 0.0],
                    [-1.0, 1.0, 0.0],
                ],
                dtype=np.float64,
            ),
            faces=np.array([[0, 1, 2], [0, 2, 3]], dtype=np.int64),
        )
        warnings: list[str] = []

        def capture_warning(message: str, *args, **kwargs) -> None:
            warnings.append(message % args if args else message)

        monkeypatch.setattr(mesh_render.logger, "warning", capture_warning)

        png = mesh_render.render_thumbnail(
            lambda _path: mesh, Path("front-facing.stl"), width=80, height=80
        )

        assert png is not None
        assert png.startswith(b"\x89PNG")
        assert not any("no visible triangles" in message for message in warnings)


def _unique_opaque_colours(png: bytes) -> int:
    """Number of distinct RGB shades among the opaque pixels of a thumbnail."""
    import io

    from PIL import Image

    arr = np.asarray(Image.open(io.BytesIO(png)).convert("RGBA"))
    opaque = arr[arr[:, :, 3] > 200][:, :3]
    return len(np.unique(opaque.reshape(-1, 3), axis=0))


class TestRenderThumbnail:
    def test_smooth_surface_renders_a_gradient_not_facets(self) -> None:
        # Crease-aware Gouraud shading: a sphere must shade as a smooth gradient
        # (thousands of shades), not a handful of flat facets. Guards the original
        # faceted-thumbnail regression.
        import trimesh

        png = mesh_render.render_mesh_thumbnail(
            trimesh.creation.uv_sphere(radius=5.0, count=[48, 48]), "sphere"
        )
        assert png is not None
        assert _unique_opaque_colours(png) > 2000

    def test_hard_edges_stay_flat_not_melted(self) -> None:
        # The flip side: a cube must keep flat, distinct faces (a crease at each
        # edge), so it has far fewer shades than a smooth body of similar size.
        # Guards against smoothing rounding mechanical parts into a blob.
        import trimesh

        box = mesh_render.render_mesh_thumbnail(
            trimesh.creation.box(extents=[10.0, 12.0, 10.0]), "box"
        )
        sphere = mesh_render.render_mesh_thumbnail(
            trimesh.creation.uv_sphere(radius=6.0, count=[48, 48]), "sphere"
        )
        assert box is not None and sphere is not None
        assert _unique_opaque_colours(box) * 3 < _unique_opaque_colours(sphere)

    def test_chunked_render_produces_valid_png(self, monkeypatch) -> None:
        import io

        import trimesh
        from PIL import Image

        mesh = trimesh.creation.icosphere(subdivisions=4, radius=10.0)  # 5120 faces
        _set_chunk_size(monkeypatch, 500)  # forces ~11 chunks
        png = mesh_render.render_mesh_thumbnail(
            mesh, "sphere.stl", width=120, height=90
        )

        assert png is not None and png.startswith(_PNG_MAGIC)
        img = Image.open(io.BytesIO(png))
        assert img.size == (120, 90)
        alpha = np.array(img.convert("RGBA"))[:, :, 3]
        assert alpha.max() == 255  # the model actually painted pixels

    def test_chunk_size_does_not_change_output(self, monkeypatch) -> None:
        # A single-pass render and a many-chunk render of the same mesh must be
        # visually identical — the shared z-buffer makes chunk order irrelevant and
        # the smooth-normal table is welded globally before shading.
        import io

        import trimesh
        from PIL import Image

        mesh = trimesh.creation.icosphere(subdivisions=4, radius=10.0)

        _set_chunk_size(monkeypatch, 10_000_000)  # one chunk
        one = mesh_render.render_mesh_thumbnail(mesh, "sphere.stl")
        _set_chunk_size(monkeypatch, 137)  # many small chunks
        many = mesh_render.render_mesh_thumbnail(mesh, "sphere.stl")

        assert one is not None and many is not None
        a = np.array(Image.open(io.BytesIO(one)).convert("RGBA"), dtype=np.int16)
        b = np.array(Image.open(io.BytesIO(many)).convert("RGBA"), dtype=np.int16)
        # Allow a hair of tolerance for float-summation-order differences in the
        # chunked weld; in practice this is bit-identical.
        assert np.abs(a - b).max() <= 1

    def test_small_mesh_renders_in_a_single_chunk(self) -> None:
        import io

        import trimesh
        from PIL import Image

        mesh = trimesh.creation.box(extents=(10, 20, 30))
        png = mesh_render.render_mesh_thumbnail(mesh, "box.stl", width=64, height=64)
        assert png is not None and png.startswith(_PNG_MAGIC)
        assert Image.open(io.BytesIO(png)).size == (64, 64)

    def test_raster_budget_is_cumulative_across_calls(self) -> None:
        img = np.zeros((16, 16, 3), dtype=np.uint8)
        zbuf = np.full((16, 16), np.inf, dtype=np.float64)
        triangle = np.array([[[0.0, 0.0, 0.0], [9.0, 0.0, 0.0], [0.0, 9.0, 0.0]]])
        normals = np.zeros((1, 3, 3), dtype=np.float64)
        budget = mesh_render.RasterBudget(limit=16)

        mesh_render._rasterise_triangles(
            img,
            zbuf,
            triangle,
            normals,
            lambda n: np.ones((n.shape[0], 3)),
            np.ones(3),
            16,
            16,
            budget=budget,
        )
        mesh_render._rasterise_triangles(
            img,
            zbuf,
            triangle,
            normals,
            lambda n: np.ones((n.shape[0], 3)),
            np.ones(3),
            16,
            16,
            budget=budget,
        )

        assert budget.used == 16
        assert np.isfinite(zbuf).any()

    def test_normal_renderer_keeps_large_face_at_1280(self) -> None:
        from PIL import Image

        mesh = SimpleNamespace(
            vertices=np.array(
                [[-100.0, -100.0, 0.0], [100.0, -100.0, 0.0], [0.0, 100.0, 0.0]]
            ),
            faces=np.array([[0, 1, 2]], dtype=np.int64),
        )

        png = mesh_render.render_mesh_thumbnail(mesh, "large-face.stl", 1280, 1280)

        assert png is not None
        alpha = np.asarray(Image.open(io.BytesIO(png)).convert("RGBA"))[:, :, 3]
        assert alpha.max() == 255
        assert (alpha > 200).mean() > 0.10

    def test_huge_mesh_never_allocates_full_face_arrays(self, monkeypatch) -> None:
        # Spy on the rasteriser: every chunk it receives must be bounded by the
        # configured chunk size, proving per-face arrays are built per-chunk and a
        # full (F, 3, 3) array is never materialised.
        import trimesh

        mesh = trimesh.creation.icosphere(subdivisions=5, radius=10.0)  # 20480 faces
        chunk = 1000
        _set_chunk_size(monkeypatch, chunk)

        seen_max = {"n": 0}
        real = mesh_render._rasterise_triangles

        def _spy(img, zbuf, tri, vert_nrm, shade, base_color, width, height):
            seen_max["n"] = max(seen_max["n"], int(tri.shape[0]))
            return real(img, zbuf, tri, vert_nrm, shade, base_color, width, height)

        monkeypatch.setattr(mesh_render, "_rasterise_triangles", _spy)
        png = mesh_render.render_mesh_thumbnail(mesh, "big.stl", width=64, height=64)

        assert png is not None
        assert len(mesh.faces) > chunk  # the mesh really needed more than one chunk
        assert 0 < seen_max["n"] <= chunk


# ---------------------------------------------------------------------------
# Face-chunked rendering: peak memory is O(chunk_size), not O(total_faces),
# and the chunking is visually transparent (issue #29).
# ---------------------------------------------------------------------------

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _set_chunk_size(monkeypatch, n: int) -> None:
    from app.core.config import _overlay

    monkeypatch.setitem(_overlay, "mesh_render_face_chunk_size", n)


class TestFailedPreview:
    def test_empty_geometry_has_no_preview(self):
        assert mesh_render.render_mesh_thumbnail(None, "empty.stl") is None


class TestDeferredPreparation:
    @staticmethod
    def mesh(count):
        return SimpleNamespace(
            vertices=np.asarray([[0.0, 0, 0], [10, 0, 0], [0, 10, 0]]),
            faces=np.tile([[0, 1, 2]], (count, 1)).astype(np.int64),
        )

    @pytest.mark.parametrize(
        "faces", [1, 19_999, 20_000], ids=["one", "small", "large"]
    )
    def test_selects_gpu_before_cpu_normals(self, monkeypatch, faces):
        from printstash_core.mesh import render_geometry

        from app.modules.media.gpu_normals import VisualRender
        from app.runtime.compute import client

        monkeypatch.setattr(client, "available", lambda **_: True)
        monkeypatch.setattr(
            render_geometry,
            "_prepare_normals",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError("CPU normals computed before GPU selection")
            ),
        )
        prepared = mesh_render.prepare_preview_render(self.mesh(faces))
        assert isinstance(prepared, VisualRender)
        assert not hasattr(prepared, "corner_normals")
        assert not hasattr(prepared, "position_ids")
        assert prepared._canonical is None

    def test_preserves_small_analytic_preparation(self, monkeypatch):
        from printstash_core.mesh.render_geometry import PreparedRender

        from app.runtime.compute import client

        monkeypatch.setattr(client, "available", lambda **_: True)

        prepared = mesh_render.prepare_mesh_render(self.mesh(1))

        assert isinstance(prepared, PreparedRender)

    def test_keeps_cpu_recovery_canonical(self, monkeypatch):
        from printstash_core.mesh.render_geometry import PreparedRender

        from app.runtime.compute import client

        monkeypatch.setattr(client, "available", lambda **_: False)
        assert isinstance(
            mesh_render.prepare_mesh_render(self.mesh(20_000)), PreparedRender
        )

    @pytest.mark.parametrize("mode", ["visual", "deferred"], ids=str)
    def test_preserves_parser_fallback_custody(self, monkeypatch, mode):
        from printstash_core.mesh.render_geometry import PreparedRender, prepare_mesh

        from app.modules.media.gpu_normals import VisualRender, defer

        geometry = prepare_mesh(self.mesh(2))
        prepared = VisualRender(geometry) if mode == "visual" else defer(geometry)
        seen = []

        def render(canonical, *_args, **_kwargs):
            assert isinstance(canonical, PreparedRender)
            assert canonical.vertices is prepared.vertices
            seen.append(canonical)
            return None

        monkeypatch.setattr(mesh_render._core, "render_prepared_pixels", render)
        mesh_render.render_prepared_pixels(prepared, "model", compute=False)
        mesh_render.render_prepared_pixels(prepared, "model", compute=False)
        assert seen[0] is seen[1]
        np.testing.assert_array_equal(seen[0].corner_normals, [[[0, 0, 1]] * 3] * 2)


class TestAcceleratedEncoding:
    def test_renders_cpu_fallback_after_compute_refusal(self, monkeypatch):
        from PIL import Image
        from printstash_core.mesh.render_geometry import prepare_mesh_render

        from app.modules.media import compute_render

        prepared = prepare_mesh_render(TestDeferredPreparation.mesh(1))

        attempts = []

        def refused(*args):
            attempts.append(args[0])
            return None

        monkeypatch.setattr(compute_render, "render", refused)

        encoded = mesh_render.render_prepared_thumbnail(
            prepared, "fallback", 64, 48, output_format="WEBP"
        )

        assert len(attempts) == 1
        assert attempts[0] is prepared
        assert encoded is not None
        with Image.open(io.BytesIO(encoded)) as image:
            assert image.size == (64, 48)
            assert image.getchannel("A").getbbox() is not None

    def test_preserves_accelerated_encoding_policy(self, monkeypatch):
        from PIL import Image
        from printstash_core.mesh.render_geometry import prepare_mesh_render

        from app.modules.media import compute_render

        rgba = np.random.default_rng(31).integers(0, 256, (12, 16, 4), dtype=np.uint8)
        rgba[0, :, 3] = 0
        pixels = mesh_render.RenderedPixels(16, 12, rgba.tobytes())
        monkeypatch.setattr(compute_render, "render", lambda *_: (pixels,))
        prepared = prepare_mesh_render(TestDeferredPreparation.mesh(1))
        for output_format in ("PNG", "WEBP"):
            encoded = mesh_render.render_prepared_thumbnail(
                prepared, "model", 16, 12, output_format=output_format
            )
            expected = mesh_render._core.encode_rendered_pixels(
                pixels, output_format=output_format
            )
            assert encoded == expected
            decoded = np.asarray(Image.open(io.BytesIO(encoded)).convert("RGBA"))
            if output_format == "PNG":
                np.testing.assert_array_equal(decoded, rgba)
            else:
                np.testing.assert_array_equal(decoded[:, :, 3], rgba[:, :, 3])


class TestStudioSupersample:
    @pytest.mark.parametrize("value", ["1x", "1.5x", "2x"])
    def test_parses_the_worker_wire_value(self, monkeypatch, value) -> None:
        from printstash_core.mesh.preview_profile import ThumbnailSupersample

        monkeypatch.setattr(
            mesh_render,
            "settings",
            SimpleNamespace(model_thumbnail_supersample=value),
        )

        assert mesh_render.studio_supersample() is ThumbnailSupersample(value)

    def test_covers_use_the_configured_supersample(self, monkeypatch) -> None:
        from printstash_core.mesh.preview_profile import ThumbnailSupersample

        from app.core.config import _overlay

        sizes: list[tuple[int, int]] = []
        draw = mesh_render._rasterise_triangles

        def recording(img, zbuf, tri, normals, shade, base_color, width, height):
            sizes.append((width, height))
            return draw(img, zbuf, tri, normals, shade, base_color, width, height)

        monkeypatch.setattr(mesh_render, "_rasterise_triangles", recording)
        monkeypatch.setitem(
            _overlay, "model_thumbnail_supersample", ThumbnailSupersample.X1_5
        )
        import trimesh

        webp = mesh_render.render_mesh_thumbnail(
            trimesh.creation.box(), "box", 640, 480, output_format="WEBP"
        )

        assert webp is not None
        assert sizes and set(sizes) == {(960, 720)}

    def test_matte_renders_keep_the_profile_supersample(self, monkeypatch) -> None:
        from printstash_core.mesh.preview_profile import ThumbnailSupersample

        from app.core.config import _overlay

        sizes: list[tuple[int, int]] = []
        draw = mesh_render._rasterise_triangles

        def recording(img, zbuf, tri, normals, shade, base_color, width, height):
            sizes.append((width, height))
            return draw(img, zbuf, tri, normals, shade, base_color, width, height)

        monkeypatch.setattr(mesh_render, "_rasterise_triangles", recording)
        monkeypatch.setitem(
            _overlay, "model_thumbnail_supersample", ThumbnailSupersample.X1
        )
        import trimesh

        prepared = mesh_render.prepare_encoder_render(trimesh.creation.box())
        assert prepared is not None
        assert (
            mesh_render.render_prepared_thumbnail(
                prepared, "box", 320, 240, matte=True, output_format="WEBP"
            )
            is not None
        )
        assert sizes and set(sizes) == {(640, 480)}
