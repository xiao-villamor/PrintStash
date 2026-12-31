"""Focused coverage for the isolated large-STL preview path."""

from __future__ import annotations

import io
import json
import math
import signal
import struct
import time
import zlib
from pathlib import Path
from typing import Any

import pytest

from app.core.config import _overlay
from app.modules.media import (
    mesh_loading,
    mesh_policy,
    mesh_render,
    native_camera,
    native_process,
    native_render,
    stl_streaming,
)
from app.modules.media.mesh_contracts import PreviewCoverage
from app.modules.media.stl_streaming import (
    STLStreamingLimits,
    render_stl_preview_isolated,
)
from tests.fixtures.mesh_analysis import analyze, is_partial_render
from tests.fixtures.native_extension import (
    native_extension_dir as native_extension_dir,
)
from tests.fixtures.native_extension import (
    with_native_extension as with_native_extension,
)

_RECORD = struct.Struct("<12fH")


def _binary_triangle_stl(
    path: Path, count: int = 12, offset: tuple[float, float, float] = (0.0, 0.0, 0.0)
) -> None:
    triangles = []
    for index in range(count):
        x = float(index % 4) + offset[0]
        y = float(index // 4) + offset[1]
        z = offset[2]
        triangles.append(
            _RECORD.pack(
                0.0,
                0.0,
                1.0,
                x,
                y,
                z,
                x + 0.8,
                y,
                z,
                x,
                y + 0.8,
                z,
                0,
            )
        )
    path.write_bytes(
        b"streaming-test".ljust(80, b"\0")
        + struct.pack("<I", count)
        + b"".join(triangles)
    )


def _png_declaring(width: int, height: int) -> bytes:
    """A structurally valid PNG whose header claims *width* x *height* pixels.

    Pillow reads the dimensions out of IHDR and refuses the image before it
    decodes a single row, so a decompression bomb is a few hundred bytes.
    """

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b"\0"))
        + chunk(b"IEND", b"")
    )


def _ascii_triangle_stl(path: Path) -> None:
    path.write_text(
        """solid streaming
facet normal 0 0 1
 outer loop
  vertex 0 0 0
  vertex 1 0 0
  vertex 0 1 0
 endloop
endfacet
endsolid streaming
"""
    )


def _binary_annulus_stl(path: Path, segments: int = 48) -> None:
    """Write a thin ring so the streaming worker's center stays transparent."""
    outer, inner = 10.0, 4.0
    record = struct.Struct("<12fH")
    triangles: list[bytes] = []

    def point(radius: float, index: int) -> tuple[float, float, float]:
        angle = 2.0 * math.pi * index / segments
        return radius * math.cos(angle), radius * math.sin(angle), 0.0

    for index in range(segments):
        next_index = (index + 1) % segments
        outer0, outer1 = point(outer, index), point(outer, next_index)
        inner0, inner1 = point(inner, index), point(inner, next_index)
        triangles.extend(
            [
                record.pack(0.0, 0.0, 1.0, *outer0, *outer1, *inner1, 0),
                record.pack(0.0, 0.0, 1.0, *outer0, *inner1, *inner0, 0),
            ]
        )
    path.write_bytes(
        b"streaming-annulus".ljust(80, b"\0")
        + struct.pack("<I", len(triangles))
        + b"".join(triangles)
    )


def _limits() -> STLStreamingLimits:
    return STLStreamingLimits(
        max_triangles=1_000,
        max_source_bytes=1_000_000,
        max_candidates=1_000_000,
        soft_timeout_seconds=5,
        hard_timeout_seconds=10,
        max_rss_bytes=256 * 1024 * 1024,
        address_space_bytes=512 * 1024 * 1024,
    )


def _valid_png(width: int = 32, height: int = 24) -> bytes:
    from PIL import Image

    output = io.BytesIO()
    Image.new("RGBA", (width, height), (90, 140, 210, 255)).save(output, format="PNG")
    return output.getvalue()


def _manifest(**overrides: object) -> dict[str, object]:
    result: dict[str, object] = {
        "version": 1,
        "status": "complete",
        "width": 32,
        "height": 24,
        "triangle_count": 2,
        "parsed_triangles": 2,
        "scanned_bytes": 184,
        "raster_candidates": 16,
        "bounds_min": [0.0, 0.0, 0.0],
        "bounds_max": [1.0, 1.0, 1.0],
    }
    result.update(overrides)
    return result


class TestEffectiveLimits:
    """The budgets the worker is launched with, and the ceilings they cannot pass."""

    def test_uses_the_configured_timeout(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setitem(_overlay, "mesh_stream_timeout_seconds", 20)

        assert stl_streaming._effective_limits().soft_timeout_seconds == 20.0

    def test_clamps_a_timeout_that_is_too_generous(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "mesh_stream_timeout_seconds", 9999)

        # An operator cannot configure away the isolation this whole module is
        # built on; 45s is the ceiling whatever the setting says.
        assert stl_streaming._effective_limits().soft_timeout_seconds == 45.0

    def test_clamps_a_timeout_that_is_too_small(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "mesh_stream_timeout_seconds", 0)

        assert stl_streaming._effective_limits().soft_timeout_seconds == 1.0

    def test_falls_back_when_the_setting_is_not_a_number(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "mesh_stream_timeout_seconds", "soon")

        # A typo'd setting must not stop previews being generated at all.
        assert stl_streaming._effective_limits().soft_timeout_seconds == 45.0

    def test_gives_the_hard_timeout_room_beyond_the_soft_one(self) -> None:
        limits = stl_streaming._effective_limits()

        # The soft timeout asks the worker to stop; the hard one kills it. They
        # cannot be the same instant or a clean shutdown never happens.
        assert limits.hard_timeout_seconds > limits.soft_timeout_seconds


class TestWorkerMemoryBudget:
    def test_uses_the_shared_per_job_share_when_it_is_smaller(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            native_process, "native_memory_budget_bytes", lambda: 64 * 1024 * 1024
        )

        assert stl_streaming._worker_memory_budget() == 64 * 1024 * 1024

    def test_never_goes_below_a_floor_a_render_can_work_in(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(native_process, "native_memory_budget_bytes", lambda: 1)

        # A budget below this cannot load Pillow, so the worker would die on
        # every file rather than on large ones.
        assert stl_streaming._worker_memory_budget() == 32 * 1024 * 1024

    def test_falls_back_when_there_is_no_shared_budget(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(native_process, "native_memory_budget_bytes", lambda: None)

        assert stl_streaming._worker_memory_budget() > 0


class TestWithinWorkerHardBounds:
    """Caller-supplied budgets can only ever be *tighter* than the built-in ones."""

    def test_accepts_the_defaults(self) -> None:
        assert stl_streaming._within_worker_hard_bounds(STLStreamingLimits()) is True

    @pytest.mark.parametrize(
        "override",
        [
            pytest.param({"max_triangles": 0}, id="triangles-zero"),
            pytest.param({"max_triangles": 10**9}, id="triangles-over-ceiling"),
            pytest.param({"max_source_bytes": 0}, id="source-zero"),
            pytest.param({"max_candidates": 0}, id="candidates-zero"),
            pytest.param({"chunk_triangles": 0}, id="chunk-zero"),
            pytest.param({"chunk_triangles": 99_999}, id="chunk-over-ceiling"),
            pytest.param({"max_lines": 0}, id="lines-zero"),
            pytest.param({"max_line_bytes": 10**6}, id="line-bytes-over-ceiling"),
            pytest.param({"soft_timeout_seconds": 0}, id="soft-timeout-zero"),
            pytest.param({"soft_timeout_seconds": 999}, id="soft-timeout-over-ceiling"),
            pytest.param({"hard_timeout_seconds": 999}, id="hard-timeout-over-ceiling"),
            pytest.param({"max_rss_bytes": 0}, id="rss-zero"),
            pytest.param({"address_space_bytes": 0}, id="address-space-zero"),
            pytest.param(
                {"address_space_bytes": 10**12}, id="address-space-over-ceiling"
            ),
        ],
    )
    def test_refuses_a_budget_that_would_weaken_the_isolation(
        self, override: dict
    ) -> None:
        limits = STLStreamingLimits(**override)

        assert stl_streaming._within_worker_hard_bounds(limits) is False


class TestValidManifest:
    """A worker's manifest is checked before its PNG is trusted."""

    BASE = {
        "version": 1,
        "status": "complete",
        "width": 64,
        "height": 48,
        "triangle_count": 12,
        "parsed_triangles": 12,
        "scanned_bytes": 700,
        "raster_candidates": 100,
        "bounds_min": [0.0, 0.0, 0.0],
        "bounds_max": [1.0, 1.0, 1.0],
    }

    def _check(self, **overrides: object) -> bool:
        return stl_streaming._valid_manifest(
            {**self.BASE, **overrides}, width=64, height=48
        )

    def test_accepts_a_complete_manifest(self) -> None:
        assert self._check() is True

    def test_refuses_something_that_is_not_an_object(self) -> None:
        assert stl_streaming._valid_manifest("not a dict", width=64, height=48) is False

    @pytest.mark.parametrize(
        "override",
        [
            pytest.param({"version": 99}, id="wrong-version"),
            pytest.param({"status": "partial"}, id="not-complete"),
            pytest.param({"width": 100}, id="wrong-width"),
            pytest.param({"height": 100}, id="wrong-height"),
        ],
    )
    def test_refuses_a_manifest_from_a_different_run(self, override: dict) -> None:
        # A stale manifest left by an earlier worker would publish the wrong
        # picture at the wrong size.
        assert self._check(**override) is False

    @pytest.mark.parametrize(
        "key",
        ["triangle_count", "parsed_triangles", "scanned_bytes", "raster_candidates"],
    )
    @pytest.mark.parametrize(
        "value",
        [
            pytest.param(0, id="zero"),
            pytest.param("1", id="string"),
            pytest.param(True, id="bool"),
        ],
    )
    def test_refuses_a_count_it_cannot_use(self, key: str, value: object) -> None:
        assert self._check(**{key: value}) is False

    def test_refuses_a_partial_parse_reported_as_complete(self) -> None:
        # `parsed < total` means the worker stopped early; publishing that PNG
        # would show half a model as if it were the whole thing.
        assert self._check(parsed_triangles=6) is False

    @pytest.mark.parametrize(
        "bounds",
        [
            pytest.param({"bounds_min": "no"}, id="not-a-list"),
            pytest.param({"bounds_min": [0.0, 0.0]}, id="too-short"),
            pytest.param({"bounds_min": [0.0, 0.0, "x"]}, id="not-a-number"),
            pytest.param({"bounds_min": [0.0, 0.0, math.inf]}, id="not-finite"),
            pytest.param({"bounds_min": [0.0, 0.0, True]}, id="bool"),
        ],
    )
    def test_refuses_bounds_it_cannot_use(self, bounds: dict) -> None:
        assert self._check(**bounds) is False

    def test_refuses_bounds_that_are_inside_out(self) -> None:
        # A minimum above its maximum frames nothing and would divide by a
        # negative extent downstream.
        assert (
            self._check(bounds_min=[2.0, 0.0, 0.0], bounds_max=[1.0, 1.0, 1.0]) is False
        )


class TestDecodeResult:
    """The worker's output is read back and re-validated before it is published."""

    def _write(self, tmp_path: Path, manifest: object, png: bytes) -> tuple[Path, Path]:
        manifest_path = tmp_path / "manifest.json"
        manifest_path.write_text(json.dumps(manifest))
        output = tmp_path / "out.png"
        output.write_bytes(png)
        return output, manifest_path

    def _png(self, width: int = 8, height: int = 8) -> bytes:
        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGBA", (width, height), (0, 0, 0, 0)).save(buffer, format="PNG")
        return buffer.getvalue()

    def _manifest(self, **overrides: object) -> dict[str, Any]:
        base = {
            "version": 1,
            "status": "complete",
            "width": 8,
            "height": 8,
            "triangle_count": 12,
            "parsed_triangles": 12,
            "scanned_bytes": 700,
            "raster_candidates": 100,
            "bounds_min": [0.0, 0.0, 0.0],
            "bounds_max": [1.0, 1.0, 1.0],
        }
        base.update(overrides)
        return base

    def _decode(self, tmp_path: Path, manifest: object, png: bytes):
        output, manifest_path = self._write(tmp_path, manifest, png)
        return stl_streaming._decode_result(
            output, manifest_path, width=8, height=8, limits=STLStreamingLimits()
        )

    def test_returns_the_render_when_everything_checks_out(
        self, tmp_path: Path
    ) -> None:
        result = self._decode(tmp_path, self._manifest(), self._png())

        assert result is not None
        assert result.triangle_count == 12

    def test_refuses_a_manifest_that_is_not_json(self, tmp_path: Path) -> None:
        manifest_path = tmp_path / "manifest.json"
        manifest_path.write_text("{not json")
        output = tmp_path / "out.png"
        output.write_bytes(self._png())

        assert (
            stl_streaming._decode_result(
                output, manifest_path, width=8, height=8, limits=STLStreamingLimits()
            )
            is None
        )

    def test_refuses_a_manifest_larger_than_the_cap(self, tmp_path: Path) -> None:
        manifest = self._manifest(padding="x" * (stl_streaming._MAX_MANIFEST_BYTES + 1))

        assert self._decode(tmp_path, manifest, self._png()) is None

    def test_refuses_a_manifest_that_is_missing(self, tmp_path: Path) -> None:
        output = tmp_path / "out.png"
        output.write_bytes(self._png())

        assert (
            stl_streaming._decode_result(
                output,
                tmp_path / "gone.json",
                width=8,
                height=8,
                limits=STLStreamingLimits(),
            )
            is None
        )

    @pytest.mark.parametrize(
        ("field", "limit_field"),
        [
            ("triangle_count", "max_triangles"),
            ("scanned_bytes", "max_source_bytes"),
            ("raster_candidates", "max_candidates"),
        ],
    )
    def test_refuses_a_run_that_exceeded_its_budget(
        self, tmp_path: Path, field: str, limit_field: str
    ) -> None:
        limits = STLStreamingLimits()
        manifest = self._manifest(**{field: getattr(limits, limit_field) + 1})

        # The worker reports what it did; if that is past the budget the parent
        # set, the output is not the one it asked for.
        assert self._decode(tmp_path, manifest, self._png()) is None

    @pytest.mark.parametrize(
        "case", ["png", "wrong_size", "truncated", "animated", "trailing"]
    )
    def test_refuses_invalid_webp_worker_output(self, tmp_path, case):
        from PIL import Image

        canvas = Image.new("RGBA", (16, 8) if case == "wrong_size" else (8, 8), "red")
        data = io.BytesIO()
        if case == "animated":
            canvas.save(
                data,
                format="WEBP",
                save_all=True,
                append_images=[Image.new("RGBA", (8, 8), "blue")],
                duration=100,
            )
        else:
            canvas.save(data, format="PNG" if case == "png" else "WEBP")
        payload = data.getvalue()
        if case == "truncated":
            payload = payload[:-6]
        if case == "trailing":
            payload += b"extra"
        output, manifest = self._write(tmp_path, self._manifest(), payload)
        assert (
            stl_streaming._decode_result(
                output,
                manifest,
                width=8,
                height=8,
                limits=STLStreamingLimits(),
                output_format="WEBP",
            )
            is None
        )

    def test_refuses_bytes_that_are_not_a_png(self, tmp_path: Path) -> None:
        assert self._decode(tmp_path, self._manifest(), b"not a png") is None

    def test_refuses_a_png_larger_than_the_cap(self, tmp_path: Path) -> None:
        oversized = b"\x89PNG\r\n\x1a\n" + b"\0" * stl_streaming._MAX_IMAGE_BYTES

        assert self._decode(tmp_path, self._manifest(), oversized) is None

    def test_refuses_a_png_of_the_wrong_size(self, tmp_path: Path) -> None:
        # The worker was told 8×8; anything else means it rendered something
        # other than what was asked for.
        assert self._decode(tmp_path, self._manifest(), self._png(16, 16)) is None

    def test_refuses_a_png_that_is_only_a_png_header(self, tmp_path: Path) -> None:
        assert (
            self._decode(tmp_path, self._manifest(), b"\x89PNG\r\n\x1a\ntruncated")
            is None
        )

    def test_refuses_a_decompression_bomb_without_raising(self, tmp_path: Path) -> None:
        # A few hundred bytes that declare 30000x30000 pixels. Pillow raises
        # DecompressionBombError — not an OSError — straight out of `open()`, and
        # the bare `except Exception` is the only thing keeping a hostile worker
        # output from taking the ingestion job down with it.
        bomb = _png_declaring(30_000, 30_000)

        assert self._decode(tmp_path, self._manifest(), bomb) is None


@pytest.mark.usefixtures("with_native_extension")
class TestStreamingDepth:
    @pytest.mark.parametrize("chunk", [1, 5, 8, 8192])
    def test_preserves_the_binary_scan_across_block_boundaries(
        self, tmp_path, monkeypatch, chunk
    ):
        from app.modules.media import stl_reader

        path = tmp_path / "source.stl"
        _binary_triangle_stl(path, count=10, offset=(-0.0, -17.25, 1.125))
        data = bytearray(path.read_bytes())
        struct.pack_into("<f", data, 84, math.nan)
        struct.pack_into("<f", data, 84 + 12, -0.0)
        data[-2:] = b"\xff\xff"
        path.write_bytes(data)
        limits = stl_reader.STLReadLimits(chunk_triangles=chunk)
        with monkeypatch.context() as portable:
            portable.setattr(native_render, "kernels", lambda: None)
            expected = stl_reader.scan_stl(path, limits=limits)

        def unexpected(*args):
            pytest.fail("the raw scan must not expand records in NumPy")

        monkeypatch.setattr(stl_reader, "binary_vertices", unexpected)
        monkeypatch.setattr(stl_reader, "coordinate_bounds", unexpected)
        assert stl_reader.scan_stl(path, limits=limits) == expected

    @pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
    def test_refuses_nonfinite_binary_coordinates_on_the_raw_scan(self, tmp_path, bad):
        from app.modules.media import stl_reader

        path = tmp_path / "source.stl"
        _binary_triangle_stl(path, count=2)
        data = bytearray(path.read_bytes())
        struct.pack_into("<f", data, 84 + 50 + 44, bad)
        path.write_bytes(data)

        with pytest.raises(stl_reader.InvalidSTL, match="non-finite coordinate"):
            stl_reader.scan_stl(
                path, limits=stl_reader.STLReadLimits(chunk_triangles=1)
            )

    def test_preserves_an_explicit_block_consumer(self, tmp_path):
        import numpy as np

        from app.modules.media import stl_reader

        path = tmp_path / "source.stl"
        _binary_triangle_stl(path, count=5)
        limits = stl_reader.STLReadLimits(chunk_triangles=2)
        blocks = []
        observed = stl_reader.scan_stl(path, limits=limits, on_block=blocks.append)

        assert observed == stl_reader.scan_stl(path, limits=limits)
        assert [len(block) for block in blocks] == [2, 2, 1]
        assert all(
            block.dtype == np.float64 and block.flags.c_contiguous for block in blocks
        )

    def test_refuses_malformed_input_before_the_depth_pass(self):
        import numpy as np

        module = native_render.kernels()
        assert module is not None
        scan = module.BinaryStlScan()
        frame = module.StreamingDepth(8, 8, 1000, [0.0] * 3, np.eye(3).tolist())
        for block in (b"", bytes(49), bytes(50 * 8193)):
            with pytest.raises(ValueError, match="invalid_binary_stl_block"):
                frame.draw_binary(scan, block, (0.0, 0.0), 1.0, 1000)
        with pytest.raises(ValueError, match="empty_binary_stl_scan"):
            scan.evidence()
        depth = np.empty((8, 8), np.float32)
        frame.write(depth)
        assert np.isposinf(depth).all()

    def test_detects_an_ordered_coordinate_difference_across_passes(
        self, tmp_path, monkeypatch
    ):
        from dataclasses import replace

        from app.modules.media import stl_preview_worker as worker

        path = tmp_path / "mesh.stl"
        _binary_triangle_stl(path, count=4)
        limits = worker._Limits(
            100, 1 << 20, 2_000_000, 2, 1000, 1024, time.monotonic() + 10
        )
        first = worker._read_pass(path, limits, None)
        wrong = replace(first, coordinates_sha256=bytes(32))
        monkeypatch.setattr(native_camera, "_ordered_rotation", lambda _: True)
        output = tmp_path / "preview.png"

        with pytest.raises(worker.STLSourceChanged, match="between passes"):
            worker._render(path, output, 128, 96, limits, wrong)
        assert not output.exists()

    def test_camera_preserves_translated_rotation_bits(self):
        import numpy as np

        rng = np.random.default_rng(884)
        module = native_render.kernels()
        assert module is not None
        rotation = np.array([[0.6, -0.8, 0.0], [0.8, 0.6, 0.0], [0.0, 0.0, 1.0]])
        center = np.array([1e12, 0.25, -1e12])
        points = center + rng.normal(size=(29, 3, 3))
        points[0] = center
        actual = native_camera.rotate_points(points, center, rotation)
        assert actual.tobytes() == ((points - center) @ rotation.T).tobytes()
        assert not np.shares_memory(actual, points)

    def test_incompatible_rotation_keeps_the_portable_view(self, monkeypatch):
        from types import ModuleType

        import numpy as np

        module = ModuleType("incompatible")
        monkeypatch.setattr(
            module, "rotate_points", lambda *args: b"bad", raising=False
        )
        monkeypatch.setattr(
            module,
            "StreamingDepth",
            lambda *args: pytest.fail("invalid matrix order"),
            raising=False,
        )
        monkeypatch.setattr(native_render, "kernels", lambda: module)
        center = np.zeros(3)
        rotation = np.eye(3)
        points = np.ones((8, 3))
        assert native_camera.streaming_depth(8, 8, center, rotation) is None
        assert np.array_equal(
            native_camera.rotate_points(points, center, rotation), points
        )

    @pytest.mark.parametrize("batch", [3, 16, 31, 32, 125_000])
    def test_rounds_depth_at_the_portable_batch_boundary(self, batch, monkeypatch):
        import numpy as np
        from printstash_core.mesh import rasterizer as core

        module = native_render.kernels()
        assert module is not None
        monkeypatch.setattr(core, "_CHUNK_PIXEL_BUDGET", batch)
        frame = module.StreamingDepth(4, 4, batch, [0.0] * 3, np.eye(3).tolist())
        image = np.zeros((4, 4, 3), np.uint8)
        depth = np.full((4, 4), np.inf, np.float32)
        actual = np.empty_like(depth)
        budget = core.RasterBudget(limit=1000)
        step = float(np.spacing(np.float32(1.0)))
        triangle = [[0, 0, 1], [3, 0, 1 + step], [0, 3, 1 + 2 * step]]
        screen = np.array([triangle, triangle, triangle], np.float32)
        screen[1, 1, 2] = 1.0
        for chunk in (screen, screen[:1]):
            expected = core._rasterise_triangles(
                image,
                depth,
                chunk,
                np.ones_like(chunk),
                np.ones_like,
                np.full(3, 255, np.float32),
                4,
                4,
                budget=budget,
            )
            view = chunk.astype(np.float64)
            view[:, :, 0] = (view[:, :, 0] - 2) * 2 + 11
            view[:, :, 1] = (2 - view[:, :, 1]) * 2 - 7
            view[:, :, 2] *= 2
            assert frame.draw(view, (11, -7), 0.5, 1000) == (expected, True)
            frame.write(actual)
            assert actual.tobytes() == depth.tobytes()

    def test_partial_tile_resumes_from_previously_resolved_depth(
        self, tmp_path, monkeypatch
    ):
        from dataclasses import replace

        import numpy as np

        from app.modules.media import stl_preview_worker as worker

        path = tmp_path / "mesh.stl"
        _binary_triangle_stl(path, count=2)
        limits = worker._Limits(
            100, 1 << 20, 20000, 1, 100, 1024, time.monotonic() + 10
        )
        first = worker._read_pass(path, limits, lambda _: None)
        output = tmp_path / "limited.png"
        starts = []
        portable = mesh_render._rasterise_triangles

        def observe(image, depth, *args, budget):
            starts.append((budget.used, depth.tobytes()))
            return portable(image, depth, *args, budget=budget)

        monkeypatch.setattr(mesh_render, "_rasterise_triangles", observe)
        with monkeypatch.context() as reference:
            reference.setattr(native_render, "kernels", lambda: None)
            worker._render(path, output, 40, 30, limits, first)
        assert len(starts) == 2
        second = starts[1]
        assert second[0] > 0 and np.isfinite(np.frombuffer(second[1], np.float32)).any()
        output.unlink()
        starts.clear()

        # These planar fixtures have an axis-aligned camera. Exercise the
        # handoff even if this host declined the general matrix self-check.
        monkeypatch.setattr(native_camera, "_ordered_rotation", lambda _: True)
        # Leave one candidate after the first native chunk. Only the second
        # draw needs the centered partial tile and must see the earlier depth.
        limited = replace(limits, max_candidates=second[0] + 1)
        with pytest.raises(worker._BudgetExceeded, match="candidate budget"):
            worker._render(path, output, 40, 30, limited, first)
        assert starts == [second]
        assert not output.exists()

    def test_streamed_png_matches_the_portable_renderer(self, tmp_path, monkeypatch):
        from app.modules.media import stl_preview_worker as worker
        from app.modules.media import stl_reader

        path = tmp_path / "mesh.stl"
        _binary_annulus_stl(path)
        limits = worker._Limits(
            1000, 1 << 20, 2_000_000, 32, 1000, 1024, time.monotonic() + 10
        )
        first = worker._read_pass(path, limits, lambda _: None)
        output = tmp_path / "render.png"

        def unexpected(*args):
            pytest.fail("binary projection must not materialize Python coordinates")

        with monkeypatch.context() as native:
            native.setattr(native_camera, "_ordered_rotation", lambda _: True)
            native.setattr(stl_reader, "binary_vertices", unexpected)
            native.setattr(worker, "binary_vertices", unexpected)
            native.setattr(
                mesh_render,
                "_rasterise_triangles",
                lambda *a, **k: pytest.fail("unexpected portable draw"),
            )
            actual = worker._render(path, output, 128, 96, limits, first)
        pixels = output.read_bytes()
        monkeypatch.setattr(native_render, "kernels", lambda: None)
        expected = worker._render(path, output, 128, 96, limits, first)

        assert actual == expected
        assert pixels == output.read_bytes()

    @pytest.mark.parametrize(
        "case", ["width", "batch", "strides", "shape", "readonly", "oversized"]
    )
    def test_streaming_depth_rejects_bad_buffers(self, case):
        import numpy as np

        module = native_render.kernels()
        assert module is not None
        with pytest.raises(ValueError, match="invalid_streaming_depth"):
            frame = module.StreamingDepth(
                0 if case == "width" else 8,
                8,
                0 if case == "batch" else 125_000,
                [0.0] * 3,
                np.eye(3).tolist(),
            )
            if case == "strides":
                frame.draw(np.zeros((2, 3, 3), np.float64)[::-1], (0, 0), 1.0, 1000)
            elif case == "oversized":
                frame.draw(np.zeros((8193, 3, 3), np.float64), (0, 0), 1.0, 1000)
            else:
                target = np.zeros((8, 8), np.float32)
                if case == "readonly":
                    target.setflags(write=False)
                frame.write(target.ravel() if case == "shape" else target)


class TestRenderStlPreviewIsolated:
    """Everything checked in the parent, before a worker process is spawned.

    Each of these refusals happens before `fork`. That ordering is the point: a
    worker is a process with its own memory and CPU ceilings, and paying for one
    only to have it fail on an input the parent could have rejected is how a
    preview queue turns into a fork bomb under a directory of junk files.
    """

    @pytest.mark.parametrize(
        ("width", "height"),
        [
            pytest.param(0, 480, id="zero-width"),
            pytest.param(640, 0, id="zero-height"),
            pytest.param(stl_streaming._MAX_RENDER_DIMENSION + 1, 480, id="too-wide"),
            pytest.param(640, stl_streaming._MAX_RENDER_DIMENSION + 1, id="too-tall"),
        ],
    )
    def test_refuses_a_resolution_it_will_not_render(
        self, tmp_path: Path, width: int, height: int
    ) -> None:
        source = tmp_path / "cube.stl"
        _binary_triangle_stl(source)

        assert render_stl_preview_isolated(source, width=width, height=height) is None

    def test_refuses_a_file_that_is_not_an_stl(self, tmp_path: Path) -> None:
        source = tmp_path / "cube.3mf"
        _binary_triangle_stl(source)

        # The worker only speaks STL; the suffix is the only thing the parent has
        # to go on before it spends a process on the file.
        assert render_stl_preview_isolated(source) is None

    def test_refuses_a_budget_that_would_weaken_the_isolation(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "cube.stl"
        _binary_triangle_stl(source)

        # A caller may only ever tighten the built-in ceilings. An unbounded
        # address space would defeat the isolation the worker exists to provide.
        assert (
            render_stl_preview_isolated(
                source, limits=STLStreamingLimits(address_space_bytes=10**12)
            )
            is None
        )

    def test_refuses_a_source_that_is_no_longer_there(self, tmp_path: Path) -> None:
        # A queued preview races the library: the artifact can be purged between
        # the job being enqueued and the render starting.
        assert render_stl_preview_isolated(tmp_path / "gone.stl") is None

    @pytest.mark.parametrize("grid", [False, True])
    def test_streams_directly_to_the_published_webp(self, tmp_path, monkeypatch, grid):
        from PIL import Image
        from printstash_core.mesh.preview_profile import PreviewAppearance

        from app.modules.media import stl_preview_worker as worker
        from app.modules.media import thumbnail

        path = tmp_path / "mesh.stl"
        _binary_annulus_stl(path)
        limits = worker._Limits(
            1000, 1 << 20, 2_000_000, 32, 1000, 1024, time.monotonic() + 10
        )
        first = worker._read_pass(path, limits, lambda _: None)
        output = tmp_path / "preview"
        appearance = PreviewAppearance(floor_grid=grid)
        candidates = worker._render(path, output, 320, 240, limits, first, appearance)
        expected = thumbnail.to_webp(output.read_bytes(), width=320)
        writes = []
        save = Image.Image.save

        def observe(self, target, format=None, **options):
            writes.append(format)
            return save(self, target, format=format, **options)

        monkeypatch.setattr(Image.Image, "save", observe)
        assert (
            worker._render(
                path, output, 320, 240, limits, first, appearance, output_format="WEBP"
            )
            == candidates
        )
        actual = output.read_bytes()
        assert actual == expected
        assert thumbnail.to_webp(actual, width=320, renderer_encoded=True) == expected
        assert writes == ["WEBP"]

    def test_binary_streaming_preview_is_complete(self, tmp_path: Path) -> None:
        from PIL import Image

        path = tmp_path / "mesh.stl"
        _binary_triangle_stl(path)
        result = render_stl_preview_isolated(
            path, width=96, height=72, limits=_limits()
        )

        assert result is not None
        assert result.triangle_count == 12
        assert result.parsed_triangles == 12
        assert result.bounds_min == (0.0, 0.0, 0.0)
        assert result.bounds_max == pytest.approx((3.8, 2.8, 0.0), abs=1e-6)
        with Image.open(io.BytesIO(result.image)) as image:
            assert image.format == "PNG"
            assert image.size == (96, 72)

    def test_ascii_streaming_preview_is_complete(self, tmp_path: Path) -> None:
        path = tmp_path / "mesh.stl"
        _ascii_triangle_stl(path)
        result = render_stl_preview_isolated(
            path, width=96, height=72, limits=_limits()
        )

        assert result is not None
        assert result.triangle_count == 1
        assert result.bounds_max == (1.0, 1.0, 0.0)

    def test_ascii_streaming_accepts_complete_file_without_endsolid(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "mesh-no-endsolid.stl"
        _ascii_triangle_stl(path)
        path.write_bytes(path.read_bytes().replace(b"endsolid streaming\n", b""))

        result = render_stl_preview_isolated(
            path, width=96, height=72, limits=_limits()
        )

        assert result is not None
        assert result.triangle_count == 1

    def test_streaming_renderer_rasterizes_at_requested_resolution(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A 320x240 result must not be rendered on a half-size work canvas."""
        from app.modules.media import stl_preview_worker

        path = tmp_path / "direct-resolution.stl"
        _binary_triangle_stl(path)
        limits = stl_preview_worker._Limits(
            max_triangles=1_000,
            max_source_bytes=1_000_000,
            max_candidates=1_000_000,
            chunk_triangles=128,
            max_lines=10_000,
            max_line_bytes=64 * 1024,
            deadline=time.monotonic() + 5,
        )
        first = stl_preview_worker._read_pass(path, limits, lambda _vertices: None)
        observed: list[tuple[tuple[int, ...], tuple[int, ...], int, int]] = []

        def fake_rasterise(
            image: object,
            zbuffer: object,
            _triangles: object,
            _normals: object,
            _shade: object,
            _base_color: object,
            raster_width: int,
            raster_height: int,
            *,
            budget: Any = None,
        ) -> int:
            import numpy as np

            observed.append(
                (
                    np.asarray(image).shape,
                    np.asarray(zbuffer).shape,
                    raster_width,
                    raster_height,
                )
            )
            np.asarray(image)[0, 0] = 200
            np.asarray(zbuffer)[0, 0] = 0.0
            if budget is not None:
                budget.used += 1
            return 1

        from app.modules.media import mesh_render

        monkeypatch.setattr(native_render, "kernels", lambda: None)
        monkeypatch.setattr(mesh_render, "_rasterise_triangles", fake_rasterise)
        output = tmp_path / "direct-resolution.png"
        assert stl_preview_worker._render(path, output, 320, 240, limits, first) > 0
        assert observed
        assert all(
            image_shape == (240, 320, 3)
            and zbuffer_shape == (240, 320)
            and raster_width == 320
            and raster_height == 240
            for image_shape, zbuffer_shape, raster_width, raster_height in observed
        )

    def test_a_streaming_preview_is_byte_identical_on_a_second_run(
        self,
        tmp_path: Path,
    ) -> None:
        import numpy as np
        from PIL import Image

        path = tmp_path / "deterministic.stl"
        _binary_triangle_stl(path, count=12)
        first = render_stl_preview_isolated(
            path, width=160, height=120, limits=_limits()
        )
        second = render_stl_preview_isolated(
            path, width=160, height=120, limits=_limits()
        )

        assert first is not None and second is not None
        assert first.image == second.image
        pixels = np.asarray(Image.open(io.BytesIO(first.image)).convert("RGBA"))
        assert pixels[0, 0, 3] == 0
        assert int((pixels[:, :, 3] > 200).sum()) > 0

    @pytest.mark.parametrize("floor_grid", [False, True], ids=["plain", "with-grid"])
    def test_streaming_preview_preserves_true_annulus_hole(
        self, tmp_path: Path, floor_grid: bool
    ) -> None:
        import numpy as np
        from PIL import Image
        from printstash_core.mesh.floor_grid import GRID_ALPHA
        from printstash_core.mesh.preview_profile import (
            PreviewAppearance,
            appearance_scope,
        )

        path = tmp_path / "annulus.stl"
        _binary_annulus_stl(path)
        with appearance_scope(PreviewAppearance(floor_grid=floor_grid)):
            result = render_stl_preview_isolated(
                path, width=160, height=120, limits=_limits()
            )

        assert result is not None
        pixels = np.asarray(Image.open(io.BytesIO(result.image)).convert("RGBA"))
        alpha = pixels[:, :, 3]
        center = alpha[alpha.shape[0] // 2, alpha.shape[1] // 2]
        grid_alpha_ceiling = int(GRID_ALPHA * 255)
        if floor_grid:
            assert 32 <= center <= grid_alpha_ceiling
        else:
            assert center < 32
        assert float((alpha > grid_alpha_ceiling).mean()) > 0.10

    def test_translated_mesh_is_centered_in_preview(self, tmp_path: Path) -> None:
        import numpy as np
        from PIL import Image

        path = tmp_path / "translated.stl"
        _binary_triangle_stl(path, offset=(10_000.0, -20_000.0, 300.0))
        result = render_stl_preview_isolated(
            path, width=160, height=120, limits=_limits()
        )

        assert result is not None
        pixels = np.asarray(Image.open(io.BytesIO(result.image)).convert("RGBA"))
        ys, xs = np.where(pixels[:, :, 3] > 20)
        assert 0.25 < float(xs.mean() / pixels.shape[1]) < 0.75
        assert 0.25 < float(ys.mean() / pixels.shape[0]) < 0.75

    def test_forced_over_cap_ascii_uses_streaming_renderer(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "over-cap-ascii.stl"
        facet = """facet normal 0 0 1
     outer loop
      vertex 0 0 0
      vertex 1 0 0
      vertex 0 1 0
     endloop
    endfacet
    """
        path.write_text("solid ascii\n" + facet * 2 + "endsolid ascii\n")
        monkeypatch.setattr(mesh_policy, "exceeds_cap", lambda _path: True)
        monkeypatch.setattr(
            mesh_loading,
            "load_mesh",
            lambda _path: (_ for _ in ()).throw(AssertionError("must not load")),
        )

        result = analyze(path, width=96, height=72)
        geometry = result.geometry

        assert is_partial_render(result)
        assert result.coverage.preview is PreviewCoverage.COMPLETE
        assert geometry["triangle_count"] == 2

    @pytest.mark.parametrize(
        "contents",
        [
            b"solid broken\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\n",
            b"solid broken\nfacet normal nan 0 1\nouter loop\n",
        ],
    )
    def test_malformed_ascii_never_produces_a_preview(
        self, tmp_path: Path, contents: bytes
    ) -> None:
        path = tmp_path / "broken.stl"
        path.write_bytes(contents)

        assert render_stl_preview_isolated(path, limits=_limits()) is None

    @pytest.mark.parametrize("case", ["truncated", "nonfinite"])
    def test_binary_streaming_rejects_truncated_or_nonfinite_source(
        self, tmp_path: Path, case: str
    ) -> None:
        path = tmp_path / f"broken-{case}.stl"
        if case == "truncated":
            _binary_triangle_stl(path, count=1)
            path.write_bytes(path.read_bytes()[:-1])
        else:
            path.write_bytes(
                b"streaming-test".ljust(80, b"\0")
                + struct.pack("<I", 1)
                + _RECORD.pack(
                    0.0,
                    0.0,
                    1.0,
                    float("nan"),
                    0.0,
                    0.0,
                    1.0,
                    0.0,
                    0.0,
                    0.0,
                    1.0,
                    0.0,
                    0,
                )
            )

        assert render_stl_preview_isolated(path, limits=_limits()) is None

    def test_streaming_rejects_source_budget_before_starting_worker(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "too-large.stl"
        _binary_triangle_stl(path)
        limits = STLStreamingLimits(max_source_bytes=10)

        assert render_stl_preview_isolated(path, limits=limits) is None

    def test_streaming_rejects_candidate_budget_instead_of_publishing_partial_output(
        self,
        tmp_path: Path,
    ) -> None:
        path = tmp_path / "candidate-budget.stl"
        _binary_triangle_stl(path)
        limits = STLStreamingLimits(
            max_triangles=100,
            max_source_bytes=1_000_000,
            max_candidates=1,
            max_rss_bytes=256 * 1024 * 1024,
            address_space_bytes=512 * 1024 * 1024,
        )

        assert (
            render_stl_preview_isolated(path, width=96, height=72, limits=limits)
            is None
        )

    @pytest.mark.parametrize(
        "reason",
        ["timeout", "resource_limit", "worker_failed"],
        ids=["deadline", "memory", "crash"],
    )
    def test_preserves_supervisor_refusal_without_output(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        reason: str,
    ) -> None:
        from app.modules.media import mesh_isolation
        from app.modules.media.mesh_contracts import ThumbnailFailureReason
        from app.runtime.native_runtime import current_permit

        path = tmp_path / "refused.stl"
        _binary_triangle_stl(path, count=1)
        source = path.read_bytes()

        def refused(*args, **kwargs):
            raise mesh_isolation.MeshWorkerError(ThumbnailFailureReason(reason))

        monkeypatch.setattr(mesh_isolation, "supervise_result", refused)

        result = render_stl_preview_isolated(path, limits=_limits())

        assert result is None
        assert current_permit() is None
        assert path.read_bytes() == source

    @pytest.mark.parametrize(
        ("ppids", "expected_parent_pid", "prctl_result"),
        [
            ((4343, 4343), 4242, 0),
            ((4242, 4343), 4242, 0),
            ((4242, 1), 4242, 0),
            ((4242, 4242), 4242, -1),
        ],
    )
    def test_worker_rejects_pdeathsig_install_race_or_failure(
        self,
        monkeypatch: pytest.MonkeyPatch,
        ppids: tuple[int, int],
        expected_parent_pid: int,
        prctl_result: int,
    ) -> None:
        import ctypes
        import resource

        from app.modules.media import stl_preview_worker

        observed: list[tuple[object, ...]] = []

        class FakeLibc:
            def prctl(self, *args: object) -> int:
                observed.append(args)
                return prctl_result

        ppid_values = iter(ppids)
        monkeypatch.setattr(stl_preview_worker.sys, "platform", "linux")
        monkeypatch.setattr(stl_preview_worker.os, "getppid", lambda: next(ppid_values))
        monkeypatch.setattr(resource, "setrlimit", lambda *_args: None)
        monkeypatch.setattr(ctypes, "CDLL", lambda _name: FakeLibc())

        with pytest.raises(stl_preview_worker._InvalidSTL):
            stl_preview_worker._apply_worker_limits(
                address_space=512 * 1024 * 1024,
                cpu_seconds=5,
                expected_parent_pid=expected_parent_pid,
            )

        if ppids[0] == expected_parent_pid:
            assert observed == [(1, signal.SIGKILL, 0, 0, 0)]
        else:
            assert observed == []

    def test_worker_accepts_legitimate_pid_one_parent(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Container PID 1 is valid when it is the verified launching parent."""
        import ctypes
        import resource

        from app.modules.media import stl_preview_worker

        observed: list[tuple[object, ...]] = []

        class FakeLibc:
            def prctl(self, *args: object) -> int:
                observed.append(args)
                return 0

        ppid_values = iter((1, 1))
        monkeypatch.setattr(stl_preview_worker.sys, "platform", "linux")
        monkeypatch.setattr(stl_preview_worker.os, "getppid", lambda: next(ppid_values))
        monkeypatch.setattr(resource, "setrlimit", lambda *_args: None)
        monkeypatch.setattr(ctypes, "CDLL", lambda _name: FakeLibc())

        stl_preview_worker._apply_worker_limits(
            address_space=512 * 1024 * 1024,
            cpu_seconds=5,
            expected_parent_pid=1,
        )

        assert observed == [(1, signal.SIGKILL, 0, 0, 0)]


class TestMeshProcessing:
    def test_over_cap_mesh_processing_uses_streaming_before_sampling(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "over-cap.stl"
        _binary_triangle_stl(path)
        monkeypatch.setitem(_overlay, "mesh_max_render_triangles", 1)
        result = analyze(path, width=96, height=72)
        geometry = result.geometry

        assert is_partial_render(result)
        assert result.coverage.preview is PreviewCoverage.COMPLETE
        assert geometry["triangle_count"] == 12


class TestLimits:
    def test_worker_rejects_invalid_expected_parent_pid_before_limits(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import ctypes
        import resource

        from app.modules.media import stl_preview_worker

        calls: list[str] = []
        monkeypatch.setattr(stl_preview_worker.os, "getppid", lambda: 1)
        monkeypatch.setattr(
            resource,
            "setrlimit",
            lambda *_args: calls.append("setrlimit"),
        )
        monkeypatch.setattr(ctypes, "CDLL", lambda _name: calls.append("CDLL"))

        with pytest.raises(stl_preview_worker._InvalidSTL, match="invalid"):
            stl_preview_worker._apply_worker_limits(
                address_space=512 * 1024 * 1024,
                cpu_seconds=5,
                expected_parent_pid=0,
            )

        assert calls == []


class TestRender:
    def test_normal_stl_render_exception_uses_streaming_before_sampling(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from types import SimpleNamespace

        import numpy as np

        path = tmp_path / "normal-render-fails.stl"
        _binary_triangle_stl(path)
        monkeypatch.setitem(_overlay, "mesh_max_render_triangles", 1_000)
        monkeypatch.setattr(
            mesh_loading,
            "load_mesh",
            lambda _path: SimpleNamespace(
                vertices=np.zeros((3, 3)),
                bounds=np.array([[0.0, 0.0, 0.0], [4.0, 3.0, 0.0]]),
                faces=np.zeros((12, 3), dtype=np.int64),
                volume=0.0,
            ),
        )
        monkeypatch.setattr(
            mesh_render,
            "render_mesh_thumbnail",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                RuntimeError("renderer crash")
            ),
        )

        result = analyze(path, width=96, height=72)

        assert is_partial_render(result)
        assert result.coverage.preview is PreviewCoverage.COMPLETE


class TestDecode:
    @pytest.mark.parametrize(
        "case", ["invalid", "wrong_size", "manifest_only", "png_only"]
    )
    def test_decode_rejects_invalid_or_unpaired_preview(
        self, tmp_path: Path, case: str
    ) -> None:
        from app.modules.media import stl_streaming

        output = tmp_path / "preview.png"
        manifest = tmp_path / "result.json"
        if case != "manifest_only":
            output.write_bytes(b"not-a-png" if case == "invalid" else _valid_png(1, 1))
        if case != "png_only":
            manifest.write_text(json.dumps(_manifest()))

        assert (
            stl_streaming._decode_result(
                output,
                manifest,
                width=32,
                height=24,
                limits=_limits(),
            )
            is None
        )


class TestManifest:
    @pytest.mark.parametrize("case", ["missing", "partial", "oversized", "malformed"])
    def test_decode_rejects_missing_or_incomplete_manifest(
        self, tmp_path: Path, case: str
    ) -> None:
        from app.modules.media import stl_streaming

        output = tmp_path / "preview.png"
        manifest = tmp_path / "result.json"
        output.write_bytes(_valid_png())
        if case == "missing":
            pass
        elif case == "partial":
            manifest.write_text(json.dumps(_manifest(status="running")))
        elif case == "oversized":
            manifest.write_bytes(b"x" * (stl_streaming._MAX_MANIFEST_BYTES + 1))
        else:
            manifest.write_bytes(b"{not-json")

        assert (
            stl_streaming._decode_result(
                output,
                manifest,
                width=32,
                height=24,
                limits=_limits(),
            )
            is None
        )

    @pytest.mark.parametrize("case", ["nonfinite_bounds", "over_budget_count"])
    def test_decode_rejects_forged_manifest_values(
        self, tmp_path: Path, case: str
    ) -> None:
        from app.modules.media import stl_streaming

        output = tmp_path / "preview.png"
        manifest = tmp_path / "result.json"
        output.write_bytes(_valid_png())
        if case == "nonfinite_bounds":
            values = _manifest(bounds_min=[float("nan"), 0.0, 0.0])
        else:
            values = _manifest(triangle_count=2, parsed_triangles=2)
        manifest.write_text(json.dumps(values))
        limits = (
            _limits()
            if case == "nonfinite_bounds"
            else STLStreamingLimits(
                max_triangles=1,
                max_source_bytes=1_000_000,
                max_candidates=1_000_000,
            )
        )

        assert (
            stl_streaming._decode_result(
                output,
                manifest,
                width=32,
                height=24,
                limits=limits,
            )
            is None
        )
