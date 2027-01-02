"""Containment of linear and circular G-code paths in an approved build volume."""

import math
from itertools import pairwise

from .profiles import Bed, Exclusion, Rectangle

_Point = tuple[float, float]
_EPSILON = 1e-9


def _segment_hits(a: _Point, b: _Point, region: Rectangle) -> bool:
    enter, leave = 0.0, 1.0
    for start, end, low, high in (
        (a[0], b[0], region.left, region.right),
        (a[1], b[1], region.front, region.back),
    ):
        if start < low and end < low or start > high and end > high:
            return False
        delta = end - start
        if delta:
            near, far = (low, high) if delta > 0 else (high, low)
            enter = max(enter, (near - start) / delta)
            leave = min(leave, (far - start) / delta)
    return enter <= leave


def _quadrant_hits(
    a: _Point, b: _Point, center: _Point, radius: float, region: Rectangle, error: float
) -> bool:
    cx, cy = center
    left = max(min(a[0], b[0]), region.left) - cx
    right = min(max(a[0], b[0]), region.right) - cx
    front = max(min(a[1], b[1]), region.front) - cy
    back = min(max(a[1], b[1]), region.back) - cy
    if left > right + error or front > back + error:
        return False
    nearest = math.hypot(max(left, -right, 0), max(front, -back, 0))
    farthest = math.hypot(max(-left, right), max(-front, back))
    return nearest - error <= radius <= farthest + error


class TravelBounds:
    def __init__(self, bed: Bed, *, calibration: bool = False):
        self.calibration = calibration
        self.axes = {
            b"X": (bed.origin_x, bed.origin_x + bed.bounds.width),
            b"Y": (bed.origin_y, bed.origin_y + bed.bounds.depth),
            b"Z": (0.0, bed.height),
        }
        dx, dy = bed.tool_offset
        margin = -_EPSILON if calibration else _EPSILON
        self.exclusions = tuple(
            Exclusion(
                zone.left - dx - margin,
                zone.front - dy - margin,
                zone.right - dx + margin,
                zone.back - dy + margin,
                zone.bottom - _EPSILON,
                zone.top + _EPSILON,
            )
            for zone in bed.exclusions
        )

    def contains(self, point: dict[bytes, float]) -> bool:
        return all(
            self.axes[axis][0] <= value <= self.axes[axis][1]
            for axis, value in point.items()
        )

    def allows(
        self,
        op: bytes,
        move: dict[bytes, float],
        start: dict[bytes, float],
        end: dict[bytes, float],
        extruding: bool,
    ) -> bool:
        if not self.contains(end):
            return False
        exclusions = self.exclusions
        if exclusions and (not extruding or self.calibration) and b"Z" in start:
            low, high = sorted((start[b"Z"], end[b"Z"]))
            exclusions = tuple(
                zone for zone in exclusions if zone.bottom <= high and low <= zone.top
            )
        if op in (b"G2", b"G3"):
            if b"R" in move or not {b"X", b"Y"} <= start.keys():
                raise ValueError(
                    "Expected a planar arc with a known start and center offsets"
                )
            return self._arc_inside(
                (start[b"X"], start[b"Y"]),
                (end[b"X"], end[b"Y"]),
                move,
                op == b"G3",
                exclusions,
            )
        if not exclusions or b"X" not in end or b"Y" not in end:
            return True
        b = end[b"X"], end[b"Y"]
        a = (start[b"X"], start[b"Y"]) if b"X" in start and b"Y" in start else b
        return not any(_segment_hits(a, b, region) for region in exclusions)

    def _arc_inside(
        self,
        a: _Point,
        b: _Point,
        move: dict[bytes, float],
        counterclockwise: bool,
        exclusions: tuple[Exclusion, ...],
    ) -> bool:
        i, j = move.get(b"I", 0.0), move.get(b"J", 0.0)
        cx, cy = a[0] + i, a[1] + j
        ex, ey = b[0] - cx, b[1] - cy
        radius = math.hypot(i, j)
        error = abs(radius - math.hypot(ex, ey))
        turns = move.get(b"P", 0.0)
        if not radius or error > 0.005 or not turns.is_integer() or turns < 0:
            raise ValueError("Inconsistent arc geometry")
        direction = 1 if counterclockwise else -1
        initial = math.atan2(-j, -i)
        sweep = direction * (math.atan2(ey, ex) - initial) % math.tau
        if math.dist(a, b) <= 0.0001 or turns or not sweep:
            sweep = math.tau
            b = a
        extrema = []
        for angle, x, y in (
            (0, cx + radius, cy),
            (math.pi / 2, cx, cy + radius),
            (math.pi, cx - radius, cy),
            (3 * math.pi / 2, cx, cy - radius),
        ):
            distance = direction * (angle - initial) % math.tau
            if distance <= sweep:
                if not self.contains({b"X": x, b"Y": y}):
                    return False
                extrema.append((distance, (x, y)))
        points = [a, *(point for _, point in sorted(extrema)), b]
        return not any(
            _quadrant_hits(p, q, (cx, cy), radius, region, error + _EPSILON)
            for p, q in pairwise(points)
            for region in exclusions
        )
