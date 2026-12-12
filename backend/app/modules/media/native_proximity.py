"""Optional PyO3 index for closest-surface queries in the verification worker."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from printstash_core.mesh.similarity import GeometryError

from app.modules.media import native_render

if TYPE_CHECKING:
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
