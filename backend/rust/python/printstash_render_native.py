"""Python adapters for the experimental PyO3 render kernels (pilot).

`paint_floor_grid` mirrors `printstash_core.mesh.floor_grid.paint_floor_grid`
and `rasterise` mirrors the STL cover callback, with the per-pixel loops in
Rust. Both are byte-identical to the NumPy references:

* the floor grid evaluates its per-column/row vectors with the reference
  expressions (NumPy promotion included) and keeps `hypot`/`pow` in NumPy;
* the cover callback sorts unique hits and interpolates normals in Rust and
  shades in Rust only after a load-time self-check against NumPy on this CPU
  (OpenBLAS `@` and `pow` differ between CPUs); otherwise NumPy shades.

The application does not import this module.
"""

from __future__ import annotations

import logging
from ctypes import CDLL, c_size_t, c_void_p
from functools import lru_cache

import numpy as np
import printstash_native
from printstash_core.mesh import rasterizer as core
from printstash_core.mesh.floor_grid import CELL_SIZES, GRID_ALPHA, GRID_RGB
from printstash_core.mesh.floor_grid import paint_floor_grid as _reference

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _spans_library():
    native = CDLL(printstash_native.__file__)
    native.stl_cover_spans.argtypes = [c_void_p, c_void_p, c_size_t, c_void_p, c_size_t]
    native.stl_cover_spans.restype = c_size_t
    return native


_FLOATS = (np.float32, np.float64)


def paint_floor_grid(
    rgba,
    rotation,
    bounds_min,
    bounds_max,
    view_center,
    scale,
    *,
    scale_y=None,
    samples=1,
):
    height, width = rgba.shape[:2]
    footprint = (np.asarray(bounds_max) - bounds_min)[:2]
    depth = rotation[2]
    if depth[2] >= -1e-6:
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
    columns = np.arange(width, dtype=np.float32) + 0.5
    screen_x = (columns - width * 0.5) / scale + view_center[0]
    rows = np.arange(0, height, dtype=np.float32) + 0.5
    screen_y = (height * 0.5 - rows) / sy + view_center[1]
    edge_x = np.abs(columns / width - 0.5) * 2
    edge_y = np.abs(rows / height - 0.5) * 2
    supported = (
        rgba.dtype == np.uint8
        and rgba.ndim == 3
        and rgba.shape[2] == 4
        and rgba.flags.c_contiguous
        and origin.dtype == right.dtype == up.dtype == pixel.dtype == np.float64
        and center.dtype in _FLOATS
        and radius.dtype in _FLOATS
        and screen_x.dtype in _FLOATS
        and screen_y.dtype in _FLOATS
        and edge_x.dtype == edge_y.dtype == np.float32
    )
    if not supported:
        return _reference(
            rgba,
            rotation,
            bounds_min,
            bounds_max,
            view_center,
            scale,
            scale_y=scale_y,
            samples=samples,
        )
    index, rx, ry, edge, lines = printstash_native.floor_grid_candidates(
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
    index = np.frombuffer(index, dtype=np.uint32)
    if not len(index):
        return
    radial = np.hypot(
        np.frombuffer(rx, dtype=np.float64), np.frombuffer(ry, dtype=np.float64)
    )
    fade = np.clip((1 - radial) / 0.6, 0, 1) ** 1.1
    fade *= np.frombuffer(edge, dtype=np.float32)
    alpha = (np.frombuffer(lines, dtype=np.float64) * fade * GRID_ALPHA * 255).astype(
        np.uint8
    )
    visible = alpha > 0
    flat = rgba.reshape(-1, 4)
    target = index[visible]
    flat[target, :3] = GRID_RGB
    flat[target, 3] = alpha[visible]


_SHADE_CODE = next(
    c
    for c in core.make_preview_shade.__code__.co_consts
    if getattr(c, "co_name", None) == "shade"
)
_verified = {}


def _shader_params(shade, base_color):

    if getattr(shade, "__code__", None) is not _SHADE_CODE:
        return None
    cells = dict(
        zip(
            shade.__code__.co_freevars,
            (c.cell_contents for c in shade.__closure__),
            strict=True,
        )
    )
    vectors = []
    for name in (
        "key_dir",
        "fill_dir",
        "half",
        "key_colour",
        "fill_colour",
        "rim_colour",
        "body",
    ):
        v = cells[name]
        if not (
            isinstance(v, np.ndarray) and v.dtype == np.float64 and v.shape == (3,)
        ):
            return None
        vectors.append(tuple(float(x) for x in v))
    light = cells["lighting"]
    scalars = (
        light.ambient,
        light.key.strength,
        light.fill.strength,
        light.rim_strength,
        light.rim_power,
        light.specular_strength,
        light.specular_power,
    )
    if not all(type(x) is float for x in scalars):
        return None
    if not (base_color.dtype == np.float32 and base_color.shape == (3,)):
        return None
    params = (tuple(vectors), scalars, tuple(float(x) for x in base_color))
    if params not in _verified:
        _verified[params] = _self_check(shade, base_color, params)
    return params if _verified[params] else None


def _self_check(shade, base_color, params):
    """Rust y NumPy deben dar los mismos bytes en esta máquina (BLAS y pow varían por CPU)."""

    rng = np.random.default_rng(20261205)
    n = rng.normal(size=(200_000, 3))
    n /= np.linalg.norm(n, axis=1, keepdims=True)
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
    n = np.ascontiguousarray(np.concatenate([axes, n, -n[:1000]]))
    expected = np.clip(base_color * shade(n), 0, 255).astype(np.uint8)
    native = np.frombuffer(
        printstash_native.preview_shade(n, params), dtype=np.uint8
    ).reshape(-1, 3)
    ok = bool(np.array_equal(expected, native))
    logger.info("preview_shade_self_check identical=%s", ok)
    return ok


def rasterise(img, zbuf, tri, normals, shade, base_color, width, height):
    """Use native spans only for the qualified float32 STL cover path."""

    if (
        tri.dtype != np.float32
        or zbuf.dtype != np.float64
        or normals.dtype != np.float64
        or not zbuf.flags.c_contiguous
        or width > 1280
        or height > 960
    ):
        return core._rasterise_triangles(
            img, zbuf, tri, normals, shade, base_color, width, height
        )
    if len(tri) == 0:
        return 0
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
    tri, denom, normals = tri[keep], denom[keep], normals[keep]
    bounds = np.ascontiguousarray(
        np.column_stack((x0, x1, y0, y1))[keep], dtype=np.int32
    )
    row_ends = np.cumsum(bounds[:, 3] - bounds[:, 2] + 1, dtype=np.int64)
    flat_img, flat_z = img.reshape(-1, 3), zbuf.reshape(-1)
    slots = np.full(flat_z.size, -1, dtype=np.int32)
    lib = _spans_library()
    params = _shader_params(shade, base_color) if flat_img.flags.c_contiguous else None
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
        written = lib.stl_cover_spans(
            block.ctypes.data,
            bounds[first_face:last_face].ctypes.data,
            len(block),
            spans.ctypes.data,
            len(spans),
        )
        if written != len(spans):
            raise RuntimeError("invalid native row count")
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
                capacity = min(candidates, flat_z.size)
                if params is not None:
                    printstash_native.cover_depth_shade(
                        block,
                        block_denom,
                        np.ascontiguousarray(spans[start:end]),
                        width,
                        flat_z,
                        slots,
                        block_normals,
                        capacity,
                        flat_img,
                        params,
                    )
                    start = end
                    continue
                target, unit = printstash_native.cover_depth_normals(
                    block,
                    block_denom,
                    np.ascontiguousarray(spans[start:end]),
                    width,
                    flat_z,
                    slots,
                    block_normals,
                    capacity,
                )
                target = np.frombuffer(target, dtype=np.uint32)
                if len(target):
                    color = shade(np.frombuffer(unit, dtype=np.float64).reshape(-1, 3))
                    flat_img[target] = np.clip(base_color * color, 0, 255).astype(
                        np.uint8
                    )
            start = end
        first_face = last_face
    return count
