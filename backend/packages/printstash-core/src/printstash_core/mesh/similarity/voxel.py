"""Bounded orthographic surface voxelization, with optional closed-solid fill.

All meshes use one supplied physical cube. Triangle intersections are computed
at voxel-column centers; duplicate intersections along shared edges count once.
Open surfaces retain surface occupancy without inventing an enclosed volume.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .fingerprint import GeometryError
from .time_budget import check_deadline

if TYPE_CHECKING:
    from collections.abc import Iterator

    import numpy as np
    from numpy.typing import NDArray


# Each projected column expands into three 3D points plus barycentric
# scratch. Bound that allocation independently of the grid resolution.
_MAX_BATCH_COLUMNS = 16_384


def voxelize(
    vertices: NDArray[np.float64],
    faces: NDArray[np.int64],
    *,
    half_width: float,
    resolution: int = 64,
    fill: bool = True,
    deadline: float | None = None,
) -> NDArray[np.bool_]:
    import numpy as np

    if resolution not in (16, 32, 64) or not np.isfinite(half_width) or half_width <= 0:
        raise GeometryError("invalid_voxel_recipe")
    check_deadline(deadline)
    triangles = (vertices[faces] / half_width + 1) * (resolution / 2)
    # Open surfaces combine all three projections. Only a solid needs the
    # dominant axis, and thus the full set of face normals.
    axis = 0
    if fill:
        normal = np.cross(
            triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]
        )
        axis = int(np.argmax(np.abs(normal).sum(axis=0)))
        del normal
    grid = _project(
        triangles, axis=axis, resolution=resolution, fill=fill, deadline=deadline
    )
    if not fill:
        # One projection misses faces parallel to its rays. Open-surface
        # descriptors use all three, without pretending that a shell is a solid.
        for other in range(3):
            if other != axis:
                grid |= _project(
                    triangles,
                    axis=other,
                    resolution=resolution,
                    fill=False,
                    deadline=deadline,
                )
    return grid


def _projection_batches(
    triangles: NDArray[np.float64],
    axes: list[int],
    resolution: int,
    deadline: float | None,
) -> Iterator[
    tuple[NDArray[np.float64], NDArray[np.int64], NDArray[np.int64], NDArray[np.int64]]
]:
    """Group facets by the number of columns in their clipped bounding boxes."""
    import numpy as np

    capacity = max(_MAX_BATCH_COLUMNS, resolution**2)
    for start in range(0, len(triangles), 4096):
        check_deadline(deadline)
        tri = triangles[start : start + 4096, :, axes]
        # Clip before the integer cast. Even a facet far outside the grid
        # must have a bounded, possibly empty, range of columns.
        low = np.clip(np.ceil(tri[:, :, :2].min(axis=1) - 0.5), 0, resolution).astype(
            np.int64
        )
        high = np.clip(
            np.floor(tri[:, :, :2].max(axis=1) - 0.5), -1, resolution - 1
        ).astype(np.int64)
        sizes = np.maximum(high - low + 1, 0)
        counts = sizes[:, 0] * sizes[:, 1]
        ends = np.cumsum(counts)
        first = 0
        while first < len(tri):
            check_deadline(deadline)
            # Even a full-plane facet fits, so the upper bound always advances.
            base = ends[first] - counts[first]
            last = int(np.searchsorted(ends, base + capacity, side="right"))
            if ends[last - 1] > base:
                rows = slice(first, last)
                yield tri[rows], low[rows], sizes[rows], counts[rows]
            first = last


def _intersections(
    tri: NDArray[np.float64],
    low: NDArray[np.int64],
    sizes: NDArray[np.int64],
    counts: NDArray[np.int64],
    resolution: int,
) -> tuple[NDArray[np.int64], NDArray[np.float64]]:
    """Retain only crossings between batches, releasing projection scratch."""
    import numpy as np

    owners = np.repeat(np.arange(len(tri)), counts)
    local = np.arange(int(counts.sum())) - np.repeat(np.cumsum(counts) - counts, counts)
    # Empty projected faces generate no owners and cannot divide by zero.
    xy = low[owners] + np.column_stack(
        (local % sizes[owners, 0], local // sizes[owners, 0])
    )
    a, b, c = tri[owners, 0], tri[owners, 1], tri[owners, 2]
    x, y = xy[:, 0] + 0.5, xy[:, 1] + 0.5
    denominator = (b[:, 1] - c[:, 1]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (
        a[:, 1] - c[:, 1]
    )
    valid = np.abs(denominator) > 1e-12
    safe = np.where(valid, denominator, 1)
    u = (
        (b[:, 1] - c[:, 1]) * (x - c[:, 0]) + (c[:, 0] - b[:, 0]) * (y - c[:, 1])
    ) / safe
    v = (
        (c[:, 1] - a[:, 1]) * (x - c[:, 0]) + (a[:, 0] - c[:, 0]) * (y - c[:, 1])
    ) / safe
    inside = valid & (u >= -1e-10) & (v >= -1e-10) & (u + v <= 1 + 1e-10)
    z = (u * a[:, 2] + v * b[:, 2] + (1 - u - v) * c[:, 2])[inside]
    ids = (xy[:, 0] * resolution + xy[:, 1])[inside]
    return ids, z


def _project(
    triangles: NDArray[np.float64],
    *,
    axis: int,
    resolution: int,
    fill: bool,
    deadline: float | None,
) -> NDArray[np.bool_]:
    import numpy as np

    axes = [i for i in range(3) if i != axis] + [axis]
    columns: list[NDArray[np.int64]] = []
    depths: list[NDArray[np.float64]] = []
    total = 0
    for tri, low, sizes, counts in _projection_batches(
        triangles, axes, resolution, deadline
    ):
        ids, z = _intersections(tri, low, sizes, counts, resolution)
        total += len(z)
        if total > 2_000_000:
            raise GeometryError("voxel_resource_limit")
        columns.append(ids)
        depths.append(z)
    grid = np.zeros((resolution * resolution, resolution), dtype=np.bool_)
    if total:
        ids, z = np.concatenate(columns), np.concatenate(depths)
        del columns, depths
        order = np.lexsort((z, ids))
        ids, z = ids[order], z[order]
        unique = np.r_[True, (np.diff(ids) != 0) | (np.abs(np.diff(z)) > 1e-7)]
        ids, z = ids[unique], z[unique]
        if fill:
            events = np.zeros((resolution * resolution, resolution + 1), dtype=np.int32)
            boundary = np.clip(np.ceil(z - 0.5), 0, resolution).astype(np.int64)
            np.add.at(events, (ids, boundary), 1)
            grid |= np.cumsum(events[:, :resolution], axis=1) % 2 == 1
        surface = np.clip(np.floor(z), 0, resolution - 1).astype(np.int64)
        grid[ids, surface] = True
    return grid.reshape((resolution,) * 3).transpose(np.argsort(axes))
