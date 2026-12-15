"""Optional native reading of preview arrays from common OBJ sources.

``read_obj_preview`` (``backend/rust/src/obj_preview.rs``) applies the
grammar, limits and deadline of ``visual_loading``'s Python reader and keeps
its vertex and face order. A refusal maps to the same ``GeometryError`` code,
and a read error to ``OSError``. Syntax that only the Python reader
interprets declines: the caller then reads the whole source with that
reader against the same deadline. Forward references, the source snapshot
and empty arrays stay with the caller's shared checks.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, BinaryIO

from printstash_core.mesh.similarity import GeometryError

from app.modules.media import native_render

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

# The kernel contract this adapter implements; see ``backend/rust/src/python/obj.rs``.
OBJ_PREVIEW_ABI = 1
_DECLINED = -4
_FAILURES: dict[int, Callable[[], Exception]] = {
    -1: lambda: OSError("native OBJ read failed"),
    -2: lambda: GeometryError("resource_limit"),
    -3: lambda: GeometryError("invalid_source"),
}


@dataclass(frozen=True)
class ObjReadLimits:
    max_line_bytes: int
    max_lines: int
    max_source_bytes: int
    max_triangles: int
    deadline: float


def read_preview(
    source: BinaryIO, limits: ObjReadLimits
) -> tuple[NDArray[np.float64], NDArray[np.int64]] | None:
    """Positions and triangle indices of ``source``, or ``None`` for the Python reader.

    ``source`` stays open and unmoved: the native reader reads a private
    duplicate of its descriptor from offset zero.
    """
    import numpy as np

    module = native_render.kernels()
    if module is None or getattr(module, "OBJ_PREVIEW_ABI", None) != OBJ_PREVIEW_ABI:
        native_render.record_obj(native_render.ObjRead.REFERENCE)
        return None
    remaining = max(0, int((limits.deadline - time.monotonic()) * 1e9))
    preview = module.read_obj_preview(
        source.fileno(),
        limits.max_line_bytes,
        limits.max_lines,
        limits.max_source_bytes,
        limits.max_triangles,
        remaining,
    )
    if isinstance(preview, int):
        if preview == _DECLINED:
            native_render.record_obj(native_render.ObjRead.DECLINED)
            return None
        native_render.record_obj(native_render.ObjRead.NATIVE)
        raise _FAILURES[preview]()
    native_render.record_obj(native_render.ObjRead.NATIVE)
    positions = np.empty((preview.vertex_count, 3), dtype=np.float64)
    preview.take_positions(positions)
    indices = np.empty((preview.triangle_count, 3), dtype=np.int64)
    preview.take_indices(indices)
    return positions, indices
