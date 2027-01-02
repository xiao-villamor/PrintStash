"""Verify the work envelope independently of client-provided mesh coordinates."""

import math
import time
from dataclasses import dataclass
from pathlib import Path

from app.core.cancellation import checkpoint
from app.core.errors import ErrorKind, OperationError
from app.modules.media import stl_reader
from app.schemas.slicing import (
    MAX_PLATE_TRIANGLES,
    MAX_SOURCE_BYTES,
    BrimType,
    PlateObject,
    SlicePlan,
)

_EPS = 1e-5


@dataclass(frozen=True)
class _Footprint:
    x: float
    y: float
    width: float
    depth: float
    height: float

    def overlaps(self, other: "_Footprint", gap: float) -> bool:
        return (
            abs(self.x - other.x) < (self.width + other.width) / 2 + gap - _EPS
            and abs(self.y - other.y) < (self.depth + other.depth) / 2 + gap - _EPS
        )


def _reject() -> OperationError:
    return OperationError("slicing_invalid_plate", kind=ErrorKind.UNPROCESSABLE)


def _measure(
    path: Path, item: PlateObject, limits: stl_reader.STLReadLimits
) -> _Footprint:
    import numpy as np

    rx, ry, rz = map(math.radians, (item.rx, item.ry, item.rz))
    cx, cy, cz = map(math.cos, (rx, ry, rz))
    sx, sy, sz = map(math.sin, (rx, ry, rz))
    rotation = np.array(
        [
            [cy * cz, cz * sy * sx - sz * cx, cz * sy * cx + sz * sx],
            [cy * sz, sz * sy * sx + cz * cx, sz * sy * cx - cz * sx],
            [-sy, cy * sx, cy * cx],
        ]
    )
    low = np.full(3, np.inf)
    high = np.full(3, -np.inf)
    try:
        for facets in stl_reader.iter_stl_blocks(path, limits, require_plain=True):
            checkpoint()
            points = np.einsum("ij,kj->ki", rotation, facets.reshape((-1, 3)))
            low = np.minimum(low, points.min(axis=0))
            high = np.maximum(high, points.max(axis=0))
    except stl_reader.STLAttributes as exc:
        raise OperationError(
            "slicing_unsupported_color", kind=ErrorKind.UNPROCESSABLE
        ) from exc
    except (OSError, stl_reader.InvalidSTL) as exc:
        raise OperationError(
            "slicing_invalid_source", kind=ErrorKind.UNPROCESSABLE
        ) from exc
    width, depth, height = map(float, (high - low) * (item.scale / 100))
    if not all(math.isfinite(value) and value > 0 for value in (width, depth, height)):
        raise OperationError("slicing_invalid_source", kind=ErrorKind.UNPROCESSABLE)
    return _Footprint(item.x, item.y, width, depth, height)


def check_plate(plan: SlicePlan, files: list[Path]) -> float:
    """Return the height of the tallest placed object, in millimeters."""
    limits = stl_reader.STLReadLimits(
        max_triangles=MAX_PLATE_TRIANGLES,
        max_source_bytes=MAX_SOURCE_BYTES,
        max_line_bytes=1024,
        deadline=time.monotonic() + 15,
    )
    profile = plan.profile
    bed = profile.bed
    settings = plan.configuration.settings
    brim = (
        settings.brim_width
        if settings.brim_type in (BrimType.AUTOMATIC, BrimType.OUTER)
        else 0
    )
    margin = brim
    if settings.skirt_loops:
        if profile.skirt_distance_mm is None:
            raise _reject()
        margin += (
            profile.skirt_distance_mm + settings.skirt_loops * profile.nozzle_mm * 1.5
        )
    placed: list[_Footprint] = []
    for item in plan.configuration.objects:
        piece = _measure(files[item.source], item, limits)
        x = piece.width / 2 + margin
        y = piece.depth / 2 + margin
        if (
            piece.height < profile.initial_layer_height_mm / 2
            or piece.height > bed.height + _EPS
            or 2 * (abs(item.x) + x) > bed.width + _EPS
            or 2 * (abs(item.y) + y) > bed.depth + _EPS
            or any(
                item.x + x > zone.left
                and item.x - x < zone.right
                and item.y + y > zone.front
                and item.y - y < zone.back
                for zone in bed.exclusions
            )
            or any(piece.overlaps(previous, max(2, 2 * brim)) for previous in placed)
        ):
            raise _reject()
        placed.append(piece)
    return max(piece.height for piece in placed)
