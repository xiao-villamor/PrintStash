"""Optional native CPU kernels for generated studio images.

The image ships ``printstash_native`` (``backend/rust``, PyO3). When it is
present and speaks this adapter's ``ABI``, CPU renders can use native studio
normals, floor grid and cover rasterisation. The NumPy reference lives in
``printstash_core``. Both produce the same bytes:

* vertex groups keep the sorted position IDs of the extent-relative grid;
* face normals and angle cosines preserve float64 intermediates and the
  component sum order. NumPy computes angles and resolves crease thresholds
  that depend on the running BLAS implementation;
* the floor grid evaluates its per-column and per-row vectors with the
  reference expressions (NumPy promotion included) and keeps ``hypot``/``pow``
  in NumPy on the compact candidates;
* the rasteriser keeps face order, depth ties and float64 normal arithmetic.
  The fused path batches winning pixels within a face chunk. It runs only
  after a per-process shader check (OpenBLAS ``@`` and ``pow`` vary by CPU).
  A failed check keeps the original pixel batches and NumPy shading.

Nothing here decides *whether* a render happens on the CPU: GPU eligibility,
supersampling, limits and cancellation stay with their owners. Importing this
module never imports the extension; :func:`kernels` does, once per process.
"""

from __future__ import annotations

import math
import os
import sys
import time
from dataclasses import asdict, dataclass, field, replace
from functools import cache
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any

from printstash_core.mesh import rasterizer as core
from printstash_core.mesh.floor_grid import (
    CELL_SIZES,
    GRID_ALPHA,
    GRID_RGB,
    paint_reference,
)
from printstash_core.mesh.render_geometry import face_frame_reference

from app.core.logging import get_logger
from app.modules.media.mesh_telemetry import NativeRenderState, RendererStats

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray
    from printstash_core.mesh.similarity.fingerprint import EdgeCounter

logger = get_logger(__name__)

# The kernel contract this adapter implements; see ``backend/rust/src/python.rs``.
ABI = 2
_REQUIRED = (
    "AsciiStlReader",
    "cover_spans",
    "cover_depth_normals",
    "cover_depth_shade",
    "floor_grid_candidates",
    "preview_shade",
)
# The rasteriser's frame is bounded by the largest studio raster (640 × 480 at
# 2x, or 1280 × 960 at 1x); anything larger keeps the reference.
_MAX_WIDTH, _MAX_HEIGHT = 1280, 960
# A template waits this long for its shader verification subprocess.
_VERIFY_SECONDS = 60
# Normals compared by the shader self-check, and how many per comparison.
_SELF_CHECK_NORMALS = 200_000
_SELF_CHECK_BATCH = 16_384


@dataclass
class NativeStats:
    """What this process did; a fork starts from its template's counters."""

    pid: int = field(default_factory=os.getpid)
    state: NativeRenderState | None = None
    reason: str | None = None
    import_ns: int = 0
    raster_native: int = 0
    raster_reference: int = 0
    grid_native: int = 0
    grid_reference: int = 0
    shade_native_blocks: int = 0
    shade_numpy_blocks: int = 0
    self_checks: int = 0
    self_check_ns: int = 0
    self_check_failures: int = 0
    # Verdicts obtained from a verification subprocess on this process's behalf.
    delegated_checks: int = 0
    delegated_check_ns: int = 0
    shader_cache_hits: int = 0
    # ASCII STL sources read by the native reader or the Python reader.
    ascii_native_reads: int = 0
    ascii_reference_reads: int = 0
    # Hits on a verdict another process (the worker template) computed.
    inherited_shader_hits: int = 0


_stats = NativeStats()
_module: ModuleType | None = None
# Shader parameters -> (verdict, pid that computed it).
_verified: dict[tuple[Any, ...], tuple[bool, int]] = {}


def stats() -> dict[str, Any]:
    """A snapshot of this process's counters (``pid`` names the process)."""
    snapshot = asdict(_stats)
    snapshot["pid"] = os.getpid()
    return snapshot


def record_ascii(*, native: bool) -> None:
    """Count one ASCII STL source read (``native_stl``)."""
    if native:
        _stats.ascii_native_reads += 1
    else:
        _stats.ascii_reference_reads += 1


def counters() -> NativeStats:
    """An immutable copy of this process's counters, for :func:`renderer_since`."""
    return replace(_stats)


def renderer_since(before: NativeStats) -> RendererStats | None:
    """This process's routing since ``before``; ``None`` if never consulted."""
    after = _stats
    if after.state is None:
        return None
    delta = {
        name: getattr(after, name) - getattr(before, name)
        for name in (
            "raster_native",
            "raster_reference",
            "grid_native",
            "grid_reference",
            "shade_native_blocks",
            "shade_numpy_blocks",
            "shader_cache_hits",
            "inherited_shader_hits",
        )
    }
    return RendererStats(
        state=after.state,
        shader_checks=after.self_checks - before.self_checks,
        shader_check_ns=after.self_check_ns - before.self_check_ns,
        prior_import_ns=before.import_ns,
        prior_shader_check_ns=before.self_check_ns + before.delegated_check_ns,
        **delta,
    )


def kernels() -> ModuleType | None:
    """The compatible extension, or ``None`` after recording why it is unused."""
    global _module
    if _stats.state is not None:
        return _module
    started = time.perf_counter_ns()
    try:
        module = import_module("printstash_native")
    except ImportError as exc:
        _settle(NativeRenderState.MISSING, None, started, type(exc).__name__)
        return None
    abi = getattr(module, "ABI", None)
    missing = [name for name in _REQUIRED if not callable(getattr(module, name, None))]
    if abi != ABI or missing:
        reason = f"abi={abi!r}" if abi != ABI else "missing=" + ",".join(missing)
        _settle(NativeRenderState.INCOMPATIBLE, None, started, reason)
        return None
    _settle(NativeRenderState.NATIVE, module, started, None)
    return module


def _settle(
    state: NativeRenderState,
    module: ModuleType | None,
    started: int,
    reason: str | None,
) -> None:
    global _module
    _module = module
    _stats.state = state
    _stats.reason = reason
    _stats.import_ns = time.perf_counter_ns() - started
    logger.info(
        "native_render state=%s reason=%s import_ms=%.2f pid=%d",
        state.value,
        reason,
        _stats.import_ns / 1e6,
        os.getpid(),
    )


def _default_shader() -> tuple[Any, Any]:
    import numpy as np
    from printstash_core.mesh.preview_profile import STUDIO_LOOKS, preview_appearance

    look = STUDIO_LOOKS[preview_appearance().look]
    return (
        core.make_preview_shade(look.albedo, look.lighting),
        np.array([255, 255, 255], dtype=np.float32),
    )


def warm() -> None:
    """Load the kernels and adopt a verdict for the default studio shader.

    The worker template calls this once, so every job forked from it inherits
    the verdict instead of repeating the self-check. The check itself runs in
    a short-lived subprocess of the same interpreter, environment and CPU: it
    calls NumPy's BLAS, whose first call reserves buffers that would enlarge
    the template's address space (which bounds which jobs it may fork). If the
    subprocess gives no verdict, none is recorded and each job checks itself.
    """
    import subprocess

    if kernels() is None:
        return
    params = _shader_key(*_default_shader())
    if params is None or params in _verified:
        return
    started = time.perf_counter_ns()
    try:
        reply = subprocess.run(  # nosec B603 - fixed argv; no shell
            [sys.executable, "-m", __name__, "--verify-default"],
            # The directory holding the ``app`` package, wherever we run from.
            cwd=Path(__file__).resolve().parents[3],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_VERIFY_SECONDS,
            check=False,
        )
    except OSError, subprocess.TimeoutExpired:
        logger.exception("native_render_shader_verification_failed")
        return
    verdict = reply.stdout.strip().splitlines()[-1:] if reply.returncode == 0 else []
    if verdict not in ([b"verified=true"], [b"verified=false"]):
        logger.warning(
            "native_render_shader_verification_unusable returncode=%d error=%r",
            reply.returncode,
            reply.stderr.strip().splitlines()[-1:],
        )
        return
    ok = verdict == [b"verified=true"]
    elapsed = time.perf_counter_ns() - started
    # The subprocess, not this process, ran the check: forks count it inherited.
    _verified[params] = (ok, -1)
    _stats.delegated_checks += 1
    _stats.delegated_check_ns += elapsed
    _stats.self_check_failures += not ok
    logger.info(
        "native_render_shader_check identical=%s ms=%.2f pid=%d delegated=true",
        ok,
        elapsed / 1e6,
        os.getpid(),
    )


def _verify_default() -> bool:
    """Run the default shader's self-check here (the ``--verify-default`` child)."""
    module = kernels()
    if module is None:
        raise RuntimeError("native_render_kernels_unavailable")
    shade, base_color = _default_shader()
    params = _shader_key(shade, base_color)
    if params is None:
        raise RuntimeError("native_render_default_shader_unrecognised")
    return _self_check(module, shade, base_color, params)


# ---------------------------------------------------------------------------
# Floor grid
# ---------------------------------------------------------------------------


def edge_counter() -> EdgeCounter | None:
    """Adapt indexed faces for both fingerprinting and verification."""
    import numpy as np

    compute = getattr(kernels(), "indexed_edges", None)
    if compute is None:
        return None

    def count(faces: NDArray[np.int64], vertices: int) -> tuple[int, bool, bool]:
        return compute(
            np.require(faces, dtype=np.int64, requirements=["C", "A"]), vertices
        )

    return count


def weld_ids(vertices: NDArray[np.float32], step: float) -> NDArray[np.int64] | None:
    """Pack relative studio coordinates only within the native grid's domain."""
    import numpy as np

    weld = getattr(kernels(), "weld_ids", None)
    if (
        weld is None
        or vertices.dtype != np.float32
        or not vertices.flags.c_contiguous
        or not 1 <= len(vertices) <= 6_000_000
        or not math.isfinite(step)
        or step <= 0
    ):
        return None
    # A variable-length packet header can leave a contiguous view at an
    # unaligned offset. PyO3 needs aligned floats even for read-only access.
    ids = weld(np.require(vertices, requirements=["ALIGNED"]), step)
    return None if ids is None else np.frombuffer(ids, dtype=np.int64)


def face_frame(
    points: NDArray[np.float32],
) -> tuple[NDArray[np.float32], NDArray[np.float64]]:
    """Keep the reference for older extensions and custom batch sizes."""
    import numpy as np

    frame = getattr(kernels(), "face_frame", None)
    if (
        frame is None
        or points.dtype != np.float32
        or not points.flags.c_contiguous
        or not 1 <= len(points) <= 64_000
    ):
        return face_frame_reference(points)
    normals, cosines = frame(np.require(points, requirements=["ALIGNED"]))
    return (
        np.frombuffer(normals, dtype=np.float32).reshape(len(points), 3),
        np.frombuffer(cosines, dtype=np.float64).reshape(len(points), 3),
    )


@cache
def _ordered_crease_sums(max_degree: int) -> bool:
    """Only enable streaming sums when masked matrix products add in order."""
    import numpy as np

    for degree in range(2, max_degree + 1):
        i = np.arange(degree)
        mask = (i[:, None] + i[None, :]) % 5 != 3
        terms = np.linspace(-1, 1, degree * 3, dtype=np.float32).reshape(degree, 3)
        terms[1::3] *= np.float32(1e-7)
        ordered = np.cumsum(mask[:, :, None] * terms, axis=1)[:, -1]
        if not np.array_equal(mask @ terms, ordered):
            return False
    return True


def crease_normals(
    face_normals: NDArray[np.float32],
    angles: NDArray[np.float32],
    corner_positions: NDArray[np.int32],
    position_count: int,
    crease: float,
    coplanar: float,
) -> tuple[NDArray[np.float32], NDArray[np.uint32]] | None:
    """Keep legacy builds and custom geometry outside the native limits portable."""
    import numpy as np

    module = kernels()
    compute = getattr(module, "crease_normals", None)
    if (
        module is None
        or compute is None
        or not 1 <= len(face_normals) <= 2_000_000
        or not 1 <= position_count <= 6_000_000
        or not all(
            a.flags.c_contiguous for a in (face_normals, angles, corner_positions)
        )
        or not _ordered_crease_sums(module.MAX_CREASE_DEGREE)
    ):
        return None
    output, pending = compute(
        face_normals, angles, corner_positions, position_count, crease, coplanar
    )
    return np.frombuffer(output, np.float32).reshape(-1, 3), np.frombuffer(
        pending, np.uint32
    )


def paint_floor_grid(
    rgba: NDArray[np.uint8],
    rotation: Any,
    bounds_min: Any,
    bounds_max: Any,
    view_center: Any,
    scale: float,
    *,
    scale_y: float | None = None,
    samples: float = 1,
) -> None:
    """``paint_reference`` with the per-pixel pass in the extension."""
    import numpy as np

    module = kernels()
    height, width = rgba.shape[:2]
    footprint = (np.asarray(bounds_max) - bounds_min)[:2]
    depth = rotation[2]
    if module is None or depth[2] >= -1e-6:
        _stats.grid_reference += 1
        paint_reference(
            rgba,
            rotation,
            bounds_min,
            bounds_max,
            view_center,
            scale,
            scale_y=scale_y,
            samples=samples,
        )
        return
    plane = bounds_min[2]
    cell = next(
        (size for size in CELL_SIZES if size >= max(footprint) / 5), CELL_SIZES[-1]
    )
    center = (np.asarray(bounds_max)[:2] + np.asarray(bounds_min)[:2]) * 0.5
    radius = footprint * 0.5 + 1.5 * cell
    sy = scale if scale_y is None else scale_y
    right = rotation[0] - depth * rotation[0, 2] / depth[2]
    up = rotation[1] - depth * rotation[1, 2] / depth[2]
    origin = depth * plane / depth[2]
    pixel = np.hypot(right / scale, up / sy) * samples
    # The reference's own per-axis expressions, so NumPy applies the same
    # promotion to Python or NumPy scalar operands.
    columns = np.arange(width, dtype=np.float32) + 0.5
    screen_x = (columns - width * 0.5) / scale + view_center[0]
    rows = np.arange(0, height, dtype=np.float32) + 0.5
    screen_y = (height * 0.5 - rows) / sy + view_center[1]
    edge_x = np.abs(columns / width - 0.5) * 2
    edge_y = np.abs(rows / height - 0.5) * 2
    floats = (np.float32, np.float64)
    if not (
        rgba.dtype == np.uint8
        and rgba.ndim == 3
        and rgba.shape[2] == 4
        and rgba.flags.c_contiguous
        and origin.dtype == right.dtype == up.dtype == pixel.dtype == np.float64
        and center.dtype in floats
        and radius.dtype in floats
        and screen_x.dtype in floats
        and screen_y.dtype in floats
        and edge_x.dtype == edge_y.dtype == np.float32
    ):
        _stats.grid_reference += 1
        paint_reference(
            rgba,
            rotation,
            bounds_min,
            bounds_max,
            view_center,
            scale,
            scale_y=scale_y,
            samples=samples,
        )
        return
    _stats.grid_native += 1
    index, radial_x, radial_y, edge, lines = module.floor_grid_candidates(
        rgba,
        np.ascontiguousarray(screen_x, dtype=np.float64),
        np.ascontiguousarray(screen_y, dtype=np.float64),
        edge_x,
        edge_y,
        (float(origin[0]), float(origin[1])),
        (float(right[0]), float(right[1])),
        (float(up[0]), float(up[1])),
        (float(center[0]), float(center[1])),
        (float(radius[0]), float(radius[1])),
        float(cell),
        (float(max(pixel[0], 1e-6)), float(max(pixel[1], 1e-6))),
    )
    target = np.frombuffer(index, dtype=np.uint32)
    if not len(target):
        return
    radial = np.hypot(
        np.frombuffer(radial_x, dtype=np.float64),
        np.frombuffer(radial_y, dtype=np.float64),
    )
    fade = np.clip((1 - radial) / 0.6, 0, 1) ** 1.1
    fade *= np.frombuffer(edge, dtype=np.float32)
    alpha = (np.frombuffer(lines, dtype=np.float64) * fade * GRID_ALPHA * 255).astype(
        np.uint8
    )
    visible = alpha > 0
    flat = rgba.reshape(-1, 4)
    flat[target[visible], :3] = GRID_RGB
    flat[target[visible], 3] = alpha[visible]


# ---------------------------------------------------------------------------
# Studio shader verification
# ---------------------------------------------------------------------------


def _shader_key(shade: Any, base_color: Any) -> tuple[Any, ...] | None:
    """The preview shader's constants, or ``None`` for any other shader."""
    import numpy as np

    if type(shade) is not core.PreviewShade:
        return None
    vectors = []
    for value in (
        shade.key_dir,
        shade.fill_dir,
        shade.half,
        shade.key_colour,
        shade.fill_colour,
        shade.rim_colour,
        shade.body,
    ):
        if not (
            isinstance(value, np.ndarray)
            and value.dtype == np.float64
            and value.shape == (3,)
        ):
            return None
        vectors.append(tuple(float(component) for component in value))
    light = shade.lighting
    scalars = (
        light.ambient,
        light.key.strength,
        light.fill.strength,
        light.rim_strength,
        light.rim_power,
        light.specular_strength,
        light.specular_power,
    )
    if not all(type(value) is float for value in scalars):
        return None
    if not (base_color.dtype == np.float32 and base_color.shape == (3,)):
        return None
    return (tuple(vectors), scalars, tuple(float(c) for c in base_color))


def _shader_params(shade: Any, base_color: Any) -> tuple[Any, ...] | None:
    """The preview shader's constants when native shading is verified for them."""
    module = _module
    params = None if module is None else _shader_key(shade, base_color)
    if module is None or params is None:
        return None
    verdict = _verified.get(params)
    if verdict is None:
        started = time.perf_counter_ns()
        ok = _self_check(module, shade, base_color, params)
        elapsed = time.perf_counter_ns() - started
        _verified[params] = (ok, os.getpid())
        _stats.self_checks += 1
        _stats.self_check_ns += elapsed
        _stats.self_check_failures += not ok
        logger.info(
            "native_render_shader_check identical=%s ms=%.2f pid=%d",
            ok,
            elapsed / 1e6,
            os.getpid(),
        )
    else:
        ok, owner = verdict
        _stats.shader_cache_hits += 1
        _stats.inherited_shader_hits += owner != os.getpid()
    return params if ok else None


def _self_check(
    module: ModuleType, shade: Any, base_color: Any, params: tuple[Any, ...]
) -> bool:
    """The extension's shader must give NumPy's exact bytes on this CPU.

    The same 200,007 normals are compared in small batches: every comparison
    is per normal, and small temporaries keep a worker template's address
    space (which bounds which jobs it may fork) from growing.
    """
    import numpy as np

    rng = np.random.default_rng(20261205)
    axes = np.array(
        [
            [0, 0, 1],
            [0, 0, -1],
            [1, 0, 0],
            [0, 1, 0],
            [0, 0, 0],
            [-1, 0, 0],
            [0.6, 0.0, 0.8],
        ],
        dtype=np.float64,
    )
    remaining = _SELF_CHECK_NORMALS
    batches = [axes]
    while remaining:
        count = min(remaining, _SELF_CHECK_BATCH)
        remaining -= count
        normals = rng.normal(size=(count, 3))
        normals /= np.linalg.norm(normals, axis=1, keepdims=True)
        batches.append(normals)
        if not remaining:
            batches.append(-normals[:1000])
    for normals in batches:
        normals = np.ascontiguousarray(normals)
        expected = np.clip(base_color * shade(normals), 0, 255).astype(np.uint8)
        native = np.frombuffer(module.preview_shade(normals, params), dtype=np.uint8)
        if not np.array_equal(expected, native.reshape(-1, 3)):
            return False
    return True


# ---------------------------------------------------------------------------
# Cover rasteriser
# ---------------------------------------------------------------------------


@cache
def _ordered_rotation(module: ModuleType) -> bool:
    """Check both the corner matrix and batched products on this CPU."""
    import numpy as np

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


def rotate_points(points: Any, center: Any, rotation: Any) -> Any:
    """Rotate a camera frame or a bounded sample with the checked order."""
    import numpy as np

    module = kernels()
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


def streaming_depth(width: int, height: int, center: Any, rotation: Any) -> Any:
    """One bounded depth buffer and camera across all chunks of a streamed STL."""
    if not (1 <= width <= _MAX_WIDTH and 1 <= height <= _MAX_HEIGHT):
        return None
    module = kernels()
    create = getattr(module, "StreamingDepth", None)
    if create is None or module is None or not _ordered_rotation(module):
        return None
    return create(
        width, height, core._CHUNK_PIXEL_BUDGET, center.tolist(), rotation.tolist()
    )


def rasterise(
    img: Any,
    zbuf: Any,
    tri: Any,
    normals: Any,
    shade: Any,
    base_color: Any,
    width: int,
    height: int,
    *,
    budget: core.RasterBudget | None = None,
) -> int:
    """``core._rasterise_triangles`` with spans, depth and normals in the extension."""
    import numpy as np

    module = kernels()
    if (
        module is None
        or budget is not None
        or tri.dtype != np.float32
        or zbuf.dtype != np.float64
        or normals.dtype != np.float64
        or not zbuf.flags.c_contiguous
        or not img.flags.c_contiguous
        or not 1 <= width <= _MAX_WIDTH
        or not 1 <= height <= _MAX_HEIGHT
    ):
        _stats.raster_reference += 1
        return core._rasterise_triangles(
            img, zbuf, tri, normals, shade, base_color, width, height, budget=budget
        )
    _stats.raster_native += 1
    if len(tri) == 0:
        return 0
    params = _shader_params(shade, base_color)
    # Only the verified per-pixel shader may skip overwritten fragments.
    # Older modules and arbitrary callbacks retain the ordered block path.
    draw = getattr(module, "raster_cover", None)
    if (
        params is not None
        and draw is not None
        and len(tri) <= 64_000
        and img.shape == (height, width, 3)
        and zbuf.shape == (height, width)
        and tri.flags.c_contiguous
        and normals.flags.c_contiguous
    ):
        result = draw(tri, normals, zbuf, img, params)
        if result is not None:
            candidates, batches = result
            _stats.shade_native_blocks += batches
            return candidates
    if len(tri) > 1:
        first = core._first_triangle_indices(tri)
        if first is not None:
            tri, normals = tri[first], normals[first]
    xs, ys = tri[:, :, 0], tri[:, :, 1]
    x0 = np.clip(np.floor(xs.min(axis=1)).astype(np.int64), 0, width - 1)
    x1 = np.clip(np.ceil(xs.max(axis=1)).astype(np.int64), 0, width - 1)
    y0 = np.clip(np.floor(ys.min(axis=1)).astype(np.int64), 0, height - 1)
    y1 = np.clip(np.ceil(ys.max(axis=1)).astype(np.int64), 0, height - 1)
    a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
    denom = (b[:, 1] - c[:, 1]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (
        a[:, 1] - c[:, 1]
    )
    keep = (np.abs(denom) > 1e-9) & (x1 >= x0) & (y1 >= y0)
    if not keep.any():
        return 0
    tri = np.ascontiguousarray(tri[keep])
    denom = np.ascontiguousarray(denom[keep])
    normals = normals[keep]
    bounds = np.ascontiguousarray(
        np.column_stack((x0, x1, y0, y1))[keep], dtype=np.int32
    )
    row_ends = np.cumsum(bounds[:, 3] - bounds[:, 2] + 1, dtype=np.int64)
    flat_img, flat_z = img.reshape(-1, 3), zbuf.reshape(-1)
    slots = np.full(flat_z.size, -1, dtype=np.int32)
    count = 0
    first_face = 0
    while first_face < len(tri):
        consumed = int(row_ends[first_face - 1]) if first_face else 0
        last_face = max(
            first_face + 1,
            int(
                np.searchsorted(
                    row_ends, consumed + core._SPAN_ROW_BUDGET, side="right"
                )
            ),
        )
        block = tri[first_face:last_face]
        block_denom = denom[first_face:last_face]
        block_normals = np.ascontiguousarray(normals[first_face:last_face])
        spans = np.zeros((int(row_ends[last_face - 1]) - consumed, 4), dtype=np.uint32)
        if module.cover_spans(block, bounds[first_face:last_face], spans) != len(spans):
            raise RuntimeError("native_render_span_rows")
        pixels = np.cumsum(spans[:, 3], dtype=np.int64)
        start = 0
        while start < len(spans):
            done = int(pixels[start - 1]) if start else 0
            end = max(
                start + 1,
                int(
                    np.searchsorted(
                        pixels, done + core._CHUNK_PIXEL_BUDGET, side="right"
                    )
                ),
            )
            candidates = int(pixels[end - 1]) - done
            count += candidates
            if candidates:
                rows = np.ascontiguousarray(spans[start:end])
                capacity = min(candidates, flat_z.size)
                if params is not None:
                    _stats.shade_native_blocks += 1
                    module.cover_depth_shade(
                        block,
                        block_denom,
                        rows,
                        width,
                        flat_z,
                        slots,
                        block_normals,
                        capacity,
                        flat_img,
                        params,
                    )
                else:
                    _stats.shade_numpy_blocks += 1
                    pixels_hit, unit = module.cover_depth_normals(
                        block,
                        block_denom,
                        rows,
                        width,
                        flat_z,
                        slots,
                        block_normals,
                        capacity,
                    )
                    target = np.frombuffer(pixels_hit, dtype=np.uint32)
                    if len(target):
                        colour = shade(
                            np.frombuffer(unit, dtype=np.float64).reshape(-1, 3)
                        )
                        flat_img[target] = np.clip(base_color * colour, 0, 255).astype(
                            np.uint8
                        )
            start = end
        first_face = last_face
    return count


def main(argv: list[str]) -> int:
    """``--require``: exit non-zero unless the kernels load here (image build).

    ``--verify-default``: print the default shader's self-check verdict.
    """
    if argv == ["--verify-default"]:
        print(f"verified={'true' if _verify_default() else 'false'}")
        return 0
    if argv != ["--require"]:
        print("usage: python -m app.modules.media.native_render --require")
        return 2
    warm()
    snapshot = stats()
    print(snapshot)
    return 0 if snapshot["state"] == NativeRenderState.NATIVE else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
