"""Optional PyO3 indexes for cloud alignment and closest-surface queries."""

from __future__ import annotations

import time
from functools import lru_cache
from typing import TYPE_CHECKING

from printstash_core.mesh.similarity import GeometryError

from app.modules.media import native_render

if TYPE_CHECKING:
    from typing import Literal

    import numpy as np
    from numpy.typing import NDArray
    from printstash_core.mesh.similarity import cloud
    from printstash_core.mesh.similarity.proximity import Array, IndexFactory


def _remaining(deadline: float | None) -> int | None:
    if deadline is None:
        return None
    return max(0, int((deadline - time.monotonic()) * 1_000_000_000))


def index_factory() -> IndexFactory | None:
    """Use the native index only when its float64 reduction order matches NumPy."""
    module = native_render.kernels()
    if module is None or not callable(getattr(module, "SurfaceIndex", None)):
        return None

    import numpy as np

    # A different summation order can change a distance tie and thus all
    # subsequent ICP iterations. Cancellation distinguishes (x + z) + y.
    probe = np.array([[1e20, 1.0, -1e20]])
    ones = np.ones_like(probe)
    if (
        np.einsum("ij,ij->i", probe, ones)[0] != 1.0
        or np.einsum("pti,ti->pt", probe[None], ones)[0, 0] != 1.0
        or np.einsum("pti,pti->pt", probe[None], ones[None])[0, 0] != 1.0
    ):
        return None

    class NativeIndex:
        def __init__(self, triangles: Array, deadline: float | None):
            try:
                self.index = module.SurfaceIndex(
                    np.ascontiguousarray(triangles), _remaining(deadline)
                )
            except (TimeoutError, ValueError) as exc:
                raise GeometryError(str(exc)) from exc

        def closest(
            self, points: Array, max_work: int, deadline: float | None
        ) -> tuple[Array, Array]:
            try:
                distances, nearest = self.index.closest(
                    np.ascontiguousarray(points, dtype=np.float64),
                    max_work,
                    _remaining(deadline),
                )
            except (TimeoutError, ValueError) as exc:
                raise GeometryError(str(exc)) from exc
            return (
                np.frombuffer(distances, dtype=np.float64),
                np.frombuffer(nearest, dtype=np.float64).reshape(-1, 3),
            )

    return NativeIndex


def cloud_index_factory() -> cloud.IndexFactory | None:
    module = native_render.kernels()
    build = getattr(module, "CloudIndex", None)
    return _compatible_cloud_index(build) if callable(build) else None


@lru_cache(maxsize=1)
def _compatible_cloud_index(build: type) -> cloud.IndexFactory | None:
    """Check the running SciPy distance reduction once per extension."""
    import numpy as np
    from printstash_core.mesh.similarity.cloud import CLOUD_POINTS
    from scipy.spatial import KDTree

    class NativeCloudIndex:
        def __init__(self, target: Array):
            # A deferred tie must see the same snapshot as the native tree.
            self.points = np.array(target, dtype=np.float64, order="C", copy=True)
            self.index = build(self.points)
            self.portable = None

        def query(
            self, samples: Array, *, workers: Literal[1]
        ) -> tuple[Array, NDArray[np.int64]]:
            shape = samples.shape[:-1]
            result = self.index.query(np.ascontiguousarray(samples).reshape(-1, 3))
            if result is None:
                # Equidistant targets can send ICP down different paths.
                if self.portable is None:
                    self.portable = KDTree(self.points)
                distances, indices = self.portable.query(samples, workers=workers)
                return np.asarray(distances), np.asarray(indices, dtype=np.int64)
            distances, indices = result
            return (
                np.frombuffer(distances, dtype=np.float64).reshape(shape),
                np.frombuffer(indices, dtype=np.int64).reshape(shape),
            )

    rng = np.random.default_rng(42)
    points = rng.standard_normal((CLOUD_POINTS, 3))
    samples = rng.standard_normal((256, 3))
    expected = KDTree(points).query(samples, workers=1)
    result = NativeCloudIndex(points).query(samples, workers=1)
    if not all(np.array_equal(a, b) for a, b in zip(expected, result, strict=True)):
        return None
    return NativeCloudIndex
