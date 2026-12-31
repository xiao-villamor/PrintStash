"""Optional studio and streamed cameras, qualified against the host BLAS."""

from __future__ import annotations

from collections.abc import Callable
from functools import cache
from types import ModuleType
from typing import TYPE_CHECKING, Any

from printstash_core.mesh import rasterizer as core
from printstash_core.mesh.render_geometry import PreparedRender

from . import native_render
from .native_render import StudioCheck

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray


def _check_studio(module: ModuleType) -> StudioCheck:
    """Run the same host comparisons that independent workers use."""
    checks = StudioCheck(0)
    if native_render._verify_default():
        checks |= StudioCheck.SHADER
    if _ordered_rotation(module):
        checks |= StudioCheck.ROTATION
        if _ordered_vertices(module):
            checks |= StudioCheck.VERTICES
    if _matches_pillow(module):
        checks |= StudioCheck.PILLOW
    if hasattr(module, "crease_normals") and native_render._ordered_crease_sums(
        module.MAX_CREASE_DEGREE
    ):
        checks |= StudioCheck.CREASE_SUMS
    return checks


def warm_template(
    isolate: Callable[[Callable[[], int]], int | None],
) -> None:
    """Only reuse a complete check made with the template's own imports."""

    def verify(module: ModuleType) -> StudioCheck | None:
        mask = isolate(lambda: int(_check_studio(module)))
        if mask is None or mask < 0:
            return None
        try:
            checks = StudioCheck(mask)
        except ValueError:
            return None
        if StudioCheck.VERTICES in checks and StudioCheck.ROTATION not in checks:
            return None
        return checks

    native_render.warm(verify)


@cache
def _ordered_rotation(module: ModuleType) -> bool:
    """Check both the corner matrix and batched products on this CPU."""
    import numpy as np

    checks = native_render.template_checks(module)
    if checks is not None:
        return StudioCheck.ROTATION in checks
    if not hasattr(module, "rotate_points"):
        return False
    rng = np.random.default_rng(20261214)
    rotation = rng.normal(size=(3, 3))
    center = np.array([3.5, -1.25, 0.125])
    for shape in ((8, 3), (37, 3, 3)):
        points = rng.normal(size=shape)
        points[0] = center
        result = module.rotate_points(
            points.reshape(-1, 3), center.tolist(), rotation.tolist()
        )
        if result != ((points - center) @ rotation.T).tobytes():
            return False
    return True


def rotate_points(
    points: core.FloatArray, center: core.FloatArray, rotation: core.FloatArray
) -> core.FloatArray:
    """Rotate a camera frame or a bounded sample with the checked order."""
    import numpy as np

    module = native_render.kernels()
    if (
        module is None
        or not _ordered_rotation(module)
        or points.dtype != np.float64
        or not points.flags.c_contiguous
        or not 1 <= points.size // 3 <= 192_000
    ):
        return (points - center) @ rotation.T
    result = module.rotate_points(
        points.reshape(-1, 3), center.tolist(), rotation.tolist()
    )
    return np.frombuffer(result, dtype=np.float64).reshape(points.shape)


def streaming_depth(
    width: int, height: int, center: core.FloatArray, rotation: core.FloatArray
) -> Any:
    """One bounded depth buffer and camera across all chunks of a streamed STL."""
    if not (
        1 <= width <= native_render.MAX_WIDTH
        and 1 <= height <= native_render.MAX_HEIGHT
    ):
        return None
    module = native_render.kernels()
    create = getattr(module, "StreamingDepth", None)
    if create is None or module is None or not _ordered_rotation(module):
        return None
    return create(
        width, height, core._CHUNK_PIXEL_BUDGET, center.tolist(), rotation.tolist()
    )


@cache
def _ordered_vertices(module: ModuleType) -> bool:
    """Verify the float32 vertex product as well as float64 corner normals."""
    import numpy as np

    checks = native_render.template_checks(module)
    if checks is not None:
        return StudioCheck.VERTICES in checks
    if not hasattr(module, "rotate_vertices") or not _ordered_rotation(module):
        return False
    rng = np.random.default_rng(20261214)
    rotation = rng.normal(size=(3, 3)).astype(np.float32)
    for count in (3, 17, 513):
        points = rng.normal(size=(count, 3)).astype(np.float32)
        points[0] = -0.0
        if (
            module.rotate_vertices(points, rotation.tolist())
            != (points @ rotation.T).tobytes()
        ):
            return False
    return True


@cache
def _matches_pillow(module: ModuleType) -> bool:
    """Check both clipped borders and straight-alpha rounding on this host."""
    import numpy as np
    from printstash_core.mesh.preview_profile import ThumbnailSupersample

    checks = native_render.template_checks(module)
    if checks is not None:
        return StudioCheck.PILLOW in checks
    if not hasattr(module, "finish_studio_2x"):
        return False
    rng = np.random.default_rng(20261215)
    probe = rng.integers(0, 256, (26, 34, 4), dtype=np.uint8)
    probe[:6, :, 3] = 0
    probe[-6:, :, 3] = 255
    expected = core.postprocess_rgba(probe, 17, 13, supersample=ThumbnailSupersample.X2)
    return (
        module.finish_studio_2x(probe, core.vignette_weights(17, 13)) == expected.rgba
    )


def _finish_2x(frame: core.UInt8Array, brightness: NDArray[np.float32]) -> bytes | None:
    # Pillow can filter tall frames vertically first. Rounding between
    # passes makes the two orders observably different at alpha edges.
    height, width = brightness.shape
    if (
        height > 2 * width
        or width * 2 > native_render.MAX_WIDTH
        or height * 2 > native_render.MAX_HEIGHT
    ):
        return None
    module = native_render.kernels()
    if module is None or not _matches_pillow(module):
        return None
    return module.finish_studio_2x(frame, brightness)


class StudioRasteriser:
    """A checked native frame for studio geometry, with the block fallback."""

    finish_2x = staticmethod(_finish_2x)

    def __call__(
        self,
        img: core.UInt8Array,
        zbuf: core.FloatArray,
        tri: core.FloatArray,
        vert_nrm: core.FloatArray,
        shade: core.Shade,
        base_color: core.FloatArray,
        width: int,
        height: int,
    ) -> int:
        return native_render.rasterise(
            img, zbuf, tri, vert_nrm, shade, base_color, width, height
        )

    def draw_studio(
        self,
        geometry: PreparedRender,
        rotation: core.FloatArray,
        handedness: float,
        width: int,
        height: int,
        margin: float,
        chunk: int,
        shade: core.Shade,
        base_color: core.FloatArray,
    ) -> core.CameraFrame | None:
        import numpy as np

        module = native_render.kernels()
        if (
            module is None
            or not hasattr(module, "StudioView")
            or not 1 <= width <= native_render.MAX_WIDTH
            or not 1 <= height <= native_render.MAX_HEIGHT
            or chunk > 64_000
            or not 3 <= len(geometry.vertices) <= 6_000_000
            or geometry.vertices.dtype != np.float32
            or not geometry.vertices.flags.c_contiguous
            or geometry.corner_normals.dtype != np.float32
            or not _ordered_vertices(module)
        ):
            return None
        params = native_render._shader_params(shade, base_color)
        if params is None:
            return None
        # A recovered packet starts after a variable-length JSON header.
        # Contiguous NumPy views can still be unaligned for Rust's typed buffers.
        try:
            camera = module.StudioView(
                np.require(geometry.vertices, requirements=["A"]),
                rotation.tolist(),
                handedness,
                width,
                height,
                params,
            )
        except ValueError:
            # The compact native camera declines extreme coordinate ranges.
            return None
        middle, scale = core.camera_framing(camera.bounds(), width, height, margin)
        start = visible = chunks = batches = 0
        for faces in geometry.face_chunks(chunk):
            end = start + len(faces)
            if faces.dtype != np.int64 or not 1 <= len(faces) <= chunk:
                return None
            count, _, shaded = camera.draw(
                np.require(faces, requirements=["C", "A"]),
                np.require(geometry.corner_normals[start:end], requirements=["C", "A"]),
                middle,
                scale,
            )
            start = end
            visible += count
            batches += shaded
            chunks += 1
        if start != geometry.face_count:
            raise ValueError("invalid_render_face_count")
        if not visible:
            # The portable path owns the all-back-facing silhouette.
            return None
        rgba, painted = camera.finish()
        native_render.record_studio(chunks, batches)
        pixels = np.frombuffer(rgba, np.uint8).reshape(height, width, 4)
        return core.CameraFrame(pixels, painted, middle, scale)
