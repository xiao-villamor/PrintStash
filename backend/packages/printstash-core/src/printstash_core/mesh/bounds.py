"""Coordinate extrema for referenced vertices and batches of triangles."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray


def coordinate_bounds[T: (np.float32, np.float64)](
    points: NDArray[T],
) -> tuple[NDArray[T], NDArray[T]]:
    """Reduce XYZ independently without copying the array into column order."""
    import numpy as np

    axes = tuple(range(points.ndim - 1))
    if points.size < 3 * 512 or not points.flags.c_contiguous:
        return points.min(axis=axes), points.max(axis=axes)
    columns = points.reshape(-1, points.shape[-1]).T
    lower = np.array([axis.min() for axis in columns])
    upper = np.array([axis.max() for axis in columns])
    # Different reduction orders can pick different signed zeros or NaN
    # payloads. Keep the original order for the affected extrema.
    if not lower.all() or not np.isfinite(lower).all():
        lower = points.min(axis=axes)
    if not upper.all() or not np.isfinite(upper).all():
        upper = points.max(axis=axes)
    return lower, upper
