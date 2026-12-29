"""Place rectangular footprints on beds: pure, deterministic shelf packing.

Sizes are whole micrometres internally, so sums are exact and equal inputs
always give equal layouts. A copy may turn 90 degrees on the bed. Each bed is
filled shelf by shelf, deepest copies first. Copies keep the orientation they
were modelled in unless turning them needs fewer beds.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

_UNITS = 1000
_NOISE_UNITS = 0.1


@dataclass(frozen=True)
class Bed:
    width_mm: float
    depth_mm: float
    spacing_mm: float

    def __post_init__(self) -> None:
        if not (self.width_mm > 0 and self.depth_mm > 0 and self.spacing_mm >= 0):
            raise ValueError("bed sizes must be positive")


@dataclass(frozen=True)
class Footprint:
    """The bed area one copy covers, in millimetres."""

    width_mm: float
    depth_mm: float

    def __post_init__(self) -> None:
        if not (
            math.isfinite(self.width_mm)
            and math.isfinite(self.depth_mm)
            and self.width_mm >= 0
            and self.depth_mm >= 0
        ):
            raise ValueError("footprints must be finite and nonnegative")


@dataclass(frozen=True)
class Placement:
    """Where a copy's front-left corner stands on its bed."""

    item: int
    x_mm: float
    y_mm: float
    turned: bool


@dataclass(frozen=True)
class Layout:
    """The beds in order, and the items larger than the bed either way round."""

    beds: tuple[tuple[Placement, ...], ...]
    too_large: tuple[int, ...]


class _Orientation(Enum):
    AS_MODELLED = "as_modelled"
    WIDE = "wide"
    DEEP = "deep"


@dataclass(frozen=True)
class _Copy:
    item: int
    width: int
    depth: int
    turned: bool


@dataclass
class _Shelf:
    y: int
    depth: int
    used: int


@dataclass(frozen=True)
class _Placed:
    copy: _Copy
    x: int
    y: int


def _units(millimetres: float) -> int:
    return max(0, math.ceil(millimetres * _UNITS - _NOISE_UNITS))


def arrange(footprints: Sequence[tuple[Footprint, int]], bed: Bed) -> Layout:
    """Lay out ``(footprint, copies)`` items on as few beds as the shelves allow."""
    width, depth = (math.floor(size * _UNITS) for size in (bed.width_mm, bed.depth_mm))
    spacing = _units(bed.spacing_mm)
    sizes = [
        (_units(footprint.width_mm), _units(footprint.depth_mm))
        for footprint, _copies in footprints
    ]
    fits = [
        (across <= width and along <= depth) or (along <= width and across <= depth)
        for across, along in sizes
    ]
    copies = [
        (item, *sizes[item])
        for item, (_footprint, count) in enumerate(footprints)
        for _ in range(count if fits[item] else 0)
    ]
    candidates = [
        _shelves(
            [_oriented(*copy, orientation, width, depth) for copy in copies],
            width,
            depth,
            spacing,
        )
        for orientation in _Orientation
    ]
    best = min(candidates, key=len)
    return Layout(
        beds=tuple(_centred(placed, width, depth) for placed in best),
        too_large=tuple(item for item, fit in enumerate(fits) if not fit),
    )


def _oriented(
    item: int,
    across: int,
    along: int,
    orientation: _Orientation,
    width: int,
    depth: int,
) -> _Copy:
    turned = {
        _Orientation.AS_MODELLED: False,
        _Orientation.WIDE: along > across,
        _Orientation.DEEP: across > along,
    }[orientation]
    size = (along, across) if turned else (across, along)
    if size[0] > width or size[1] > depth:
        turned, size = not turned, (size[1], size[0])
    return _Copy(item, *size, turned)


def _shelves(
    copies: list[_Copy], width: int, depth: int, spacing: int
) -> list[list[_Placed]]:
    beds: list[list[_Placed]] = []
    shelves: list[list[_Shelf]] = []
    for copy in sorted(copies, key=lambda copy: (-copy.depth, -copy.width, copy.item)):
        for placed, open_shelves in zip(beds, shelves, strict=True):
            spot = _spot(open_shelves, copy, width, depth, spacing)
            if spot is not None:
                placed.append(spot)
                break
        else:
            shelves.append([_Shelf(0, copy.depth, copy.width)])
            beds.append([_Placed(copy, 0, 0)])
    return beds


def _spot(
    shelves: list[_Shelf], copy: _Copy, width: int, depth: int, spacing: int
) -> _Placed | None:
    for shelf in shelves:
        x = shelf.used + spacing
        if copy.depth <= shelf.depth and x + copy.width <= width:
            shelf.used = x + copy.width
            return _Placed(copy, x, shelf.y)
    y = shelves[-1].y + shelves[-1].depth + spacing
    if y + copy.depth > depth:
        return None
    shelves.append(_Shelf(y, copy.depth, copy.width))
    return _Placed(copy, 0, y)


def _extent(placed: list[_Placed]) -> tuple[int, int]:
    return (
        max(spot.x + spot.copy.width for spot in placed),
        max(spot.y + spot.copy.depth for spot in placed),
    )


def _centred(placed: list[_Placed], width: int, depth: int) -> tuple[Placement, ...]:
    used_width, used_depth = _extent(placed)
    left, front = (width - used_width) // 2, (depth - used_depth) // 2
    return tuple(
        Placement(
            spot.copy.item,
            (spot.x + left) / _UNITS,
            (spot.y + front) / _UNITS,
            spot.copy.turned,
        )
        for spot in placed
    )
