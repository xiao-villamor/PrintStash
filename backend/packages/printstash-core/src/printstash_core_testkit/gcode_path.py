# pyright: basic
"""Where a G-code file lays filament, and when, for the emulated camera."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from functools import cache

import numpy as np

ARC_STEP_MM = 1.5
DEFAULT_BED = (220.0, 220.0)


@dataclass(frozen=True, eq=False)
class Toolpath:
    """The extruding segments of a file, in the order the printer runs them."""

    start: np.ndarray = field(default_factory=lambda: np.empty((0, 3)))
    end: np.ndarray = field(default_factory=lambda: np.empty((0, 3)))
    clock: np.ndarray = field(default_factory=lambda: np.empty(0))
    seconds: float = 0.0
    bed: tuple[float, float] = DEFAULT_BED

    def laid(self, done: float) -> int:
        """How many segments exist after this fraction of the printing time."""
        if done >= 1.0:
            return len(self.clock)
        return int(np.searchsorted(self.clock, done * self.seconds, "right"))


@cache
def demo_gcode() -> bytes:
    """A twisted vase, to try the camera without slicing anything."""
    lines = ["; printable_area = 0x0,220x0,220x220,0x220", "G90", "M83"]
    for layer in range(220):
        z = 0.2 + layer * 0.3
        for wall in (0.0, 0.45):
            for step in range(97):
                turn = step / 96 * math.tau
                radius = 26 + 9 * math.sin(layer / 34) - wall
                radius += 3.2 * math.sin(6 * turn + layer / 22)
                x = 110 + radius * math.cos(turn)
                y = 110 + radius * math.sin(turn)
                move, extruded = (
                    ("G0 F9000", "") if step == 0 else ("G1 F3000", " E0.05")
                )
                lines.append(f"{move} X{x:.3f} Y{y:.3f} Z{z:.3f}{extruded}")
    return "\n".join(lines).encode()


def _bed(comment: bytes) -> tuple[float, float] | None:
    if b"bed_shape" not in comment and b"printable_area" not in comment:
        return None
    try:
        corners = [
            tuple(map(float, corner.split("x")))
            for corner in comment.split(b"=", 1)[1].decode().strip().split(",")
        ]
        return max(x for x, _ in corners), max(y for _, y in corners)
    except ValueError, IndexError:
        return None


class _Reader:
    def __init__(self) -> None:
        self.at = (0.0, 0.0, 0.0)
        self.extruded = 0.0
        self.feed = 3000.0
        self.absolute = True
        self.absolute_extruder = True
        self.seconds = 0.0
        self.bed: tuple[float, float] | None = None
        self.start: list[tuple[float, float, float]] = []
        self.end: list[tuple[float, float, float]] = []
        self.clock: list[float] = []

    def line(self, raw: bytes) -> None:
        if raw.startswith(b";"):
            self.bed = self.bed or _bed(raw)
            return
        words = raw.split(b";", 1)[0].split()
        if not words:
            return
        match words[0].upper():
            case b"M82":
                self.absolute_extruder = True
            case b"M83":
                self.absolute_extruder = False
            case b"G90":
                self.absolute = self.absolute_extruder = True
            case b"G91":
                self.absolute = self.absolute_extruder = False
            case b"G92":
                self.extruded = _values(words).get("E", self.extruded)
            case b"G0" | b"G1" | b"G00" | b"G01" | b"G2" | b"G3" as code:
                self.move(code, _values(words))

    def move(self, code: bytes, value: dict[str, float]) -> None:
        base = (0.0, 0.0, 0.0) if self.absolute else self.at
        x, y, z = (
            base[i] + value[axis] if axis in value else self.at[i]
            for i, axis in enumerate("XYZ")
        )
        pushed = 0.0
        if "E" in value:
            pushed = value["E"] - (self.extruded if self.absolute_extruder else 0.0)
            self.extruded += pushed
        self.feed = max(value.get("F", self.feed), 60.0)
        path = [self.at, (x, y, z)]
        if code in (b"G2", b"G3") and ("I" in value or "J" in value):
            path = self.arc(value, (x, y, z), clockwise=code == b"G2")
        for before, after in zip(path, path[1:], strict=False):
            self.seconds += math.dist(before, after) / self.feed * 60
            if pushed > 0 and math.dist(before[:2], after[:2]) > 0.01:
                self.start.append(before)
                self.end.append(after)
                self.clock.append(self.seconds)
        self.at = (x, y, z)

    def arc(
        self,
        value: dict[str, float],
        end: tuple[float, float, float],
        *,
        clockwise: bool,
    ) -> list[tuple[float, float, float]]:
        x, y, z = self.at
        cx, cy = x + value.get("I", 0.0), y + value.get("J", 0.0)
        radius, first = math.hypot(x - cx, y - cy), math.atan2(y - cy, x - cx)
        sweep = (math.atan2(end[1] - cy, end[0] - cx) - first) % math.tau or math.tau
        if clockwise:
            sweep = sweep - math.tau or -math.tau
        steps = max(2, int(abs(sweep) * radius / ARC_STEP_MM))
        return [
            (
                cx + radius * math.cos(first + sweep * i / steps),
                cy + radius * math.sin(first + sweep * i / steps),
                z + (end[2] - z) * i / steps,
            )
            for i in range(steps + 1)
        ]


def _values(words: list[bytes]) -> dict[str, float]:
    values = {}
    for word in words[1:]:
        try:
            values[chr(word[0]).upper()] = float(word[1:])
        except ValueError:
            continue
    return values


def read_toolpath(data: bytes) -> Toolpath:
    """Read a text G-code. A file that extrudes nothing gives an empty path."""
    reader = _Reader()
    for raw in data.splitlines():
        reader.line(raw)
    if not reader.start:
        return Toolpath(bed=reader.bed or DEFAULT_BED)
    end = np.array(reader.end)
    if reader.bed is None:
        x, y = (
            max(180.0, math.ceil((edge + 15) / 10) * 10.0)
            for edge in end[:, :2].max(axis=0)
        )
        reader.bed = (x, y)
    return Toolpath(
        np.array(reader.start), end, np.array(reader.clock), reader.seconds, reader.bed
    )
