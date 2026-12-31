# pyright: basic
"""The toolhead and gantry that the emulated camera sees, in millimetres.

Positions are relative to the tip of the nozzle, with the front of the machine at -y.
The parts are convex and stacked, so drawing the far side of each gap first is enough.
"""

from __future__ import annotations

import math
from typing import NamedTuple, Protocol

import numpy as np

type Color = tuple[int, int, int]

SHELL: Color = (212, 214, 217)
BEAM: Color = (188, 191, 195)
PANEL: Color = (43, 45, 50)
DARK: Color = (52, 54, 59)
RUBBER: Color = (34, 35, 38)
BRASS: Color = (205, 162, 84)
STEEL: Color = (150, 153, 158)
LIGHT = np.array([-0.42, -0.68, 0.60])
CORNER_STEPS = 10

FRONT = -25.0
BEAM_GAP = 21.0
CROWN = 77.0


class Lens(Protocol):
    eye: np.ndarray

    def polygon(self, points: np.ndarray, fill: Color) -> None: ...

    def stroke(self, points: np.ndarray, width_mm: float, fill: Color) -> None: ...


class Slice(NamedTuple):
    """A rounded rectangle at one height; a radius of half its width is a circle."""

    z: float
    width: float
    depth: float
    radius: float
    y: float = 0.0

    def ring(self) -> np.ndarray:
        turns = np.linspace(0, math.pi / 2, CORNER_STEPS)
        points = []
        for corner, (sx, sy) in enumerate(((1, 1), (-1, 1), (-1, -1), (1, -1))):
            a = turns + corner * math.pi / 2
            x = sx * (self.width / 2 - self.radius) + self.radius * np.cos(a)
            y = sy * (self.depth / 2 - self.radius) + self.radius * np.sin(a)
            points.append(np.stack([x, y + self.y, np.full_like(a, self.z)], axis=1))
        return np.concatenate(points)


def _shade(color: Color, normal: np.ndarray, toward: np.ndarray) -> Color:
    lit = max(0.0, float(normal @ LIGHT))
    halfway = LIGHT + toward
    gloss = max(0.0, float(normal @ halfway) / float(np.linalg.norm(halfway))) ** 24
    level = 0.42 + 0.60 * lit
    r, g, b = (min(255, round(c * level + 34 * gloss)) for c in color)
    return r, g, b


class Toolhead:
    """Draws the machine around one nozzle position."""

    def __init__(self, lens: Lens, nozzle: np.ndarray, bed_width: float) -> None:
        self.lens = lens
        self.nozzle = nozzle
        self.eye = lens.eye - nozzle
        self.bed_left = -nozzle[0]
        self.bed_width = bed_width

    def draw(self, *, hot: bool) -> None:
        above = self.eye[2] > CROWN
        if not above:
            self.hoses()
        if self.eye[1] < BEAM_GAP:
            self.gantry()
            self.column(hot=hot)
        else:
            self.column(hot=hot)
            self.gantry()
        if above:
            self.hoses()

    def face(self, points: np.ndarray, color: Color) -> None:
        normal = np.cross(points, np.roll(points, -1, axis=0)).sum(axis=0)
        size = float(np.linalg.norm(normal))
        toward = self.eye - points.mean(axis=0)
        if size < 1e-9 or normal @ toward <= 0:
            return
        shade = _shade(color, normal / size, toward / np.linalg.norm(toward))
        self.lens.polygon(points + self.nozzle, shade)

    def solid(self, color: Color, *slices: Slice, x: float = 0.0) -> None:
        shift = np.array([x, 0.0, 0.0])
        rings = [part.ring() + shift for part in slices]
        self.face(rings[0][::-1], color)
        for low, high in zip(rings, rings[1:], strict=False):
            for i in range(len(low)):
                j = (i + 1) % len(low)
                if (
                    np.linalg.norm(low[i] - low[j]) + np.linalg.norm(high[i] - high[j])
                    > 1e-6
                ):
                    self.face(np.array([low[i], low[j], high[j], high[i]]), color)
        self.face(rings[-1], color)

    def column(self, *, hot: bool) -> None:
        """The head itself, from the nozzle to the crown."""
        parts = [
            ((0, 5), lambda: self.tip(hot=hot)),
            (
                (5, 13),
                lambda: self.solid(
                    RUBBER,
                    Slice(5, 13, 11, 3),
                    Slice(6, 17, 14, 3.5),
                    Slice(13, 18, 15, 3.5),
                ),
            ),
            (
                (13, 27),
                lambda: self.solid(
                    DARK,
                    Slice(13, 25, 22, 6, -1),
                    Slice(17, 34, 30, 7, -1.5),
                    Slice(23, 45, 39, 9, -3),
                    Slice(27, 48, 42, 9, -4),
                ),
            ),
            ((27, CROWN), self.shell),
        ]
        level = self.eye[2]
        parts.sort(key=lambda p: max(p[0][0] - level, level - p[0][1], 0), reverse=True)
        for _, paint in parts:
            paint()

    def tip(self, *, hot: bool) -> None:
        self.solid(
            BRASS,
            Slice(0.05, 1.2, 1.2, 0.6),
            Slice(2.6, 6.4, 6.4, 3.2),
            Slice(5, 6.6, 6.6, 3.3),
        )
        if hot:
            drop = np.array([[0, 0, -0.1], [0, 0, 0.7]])
            self.lens.stroke(drop + self.nozzle, 1.3, (255, 196, 118))

    def shell(self) -> None:
        side = 1 if self.eye[0] > 0 else -1
        if side < 0:
            self.lever()
        self.solid(
            SHELL,
            Slice(27, 49, 43, 10, -4),
            Slice(28.5, 51.5, 45.5, 10.5, -4),
            Slice(68, 51.5, 45.5, 10.5, -4),
            Slice(72, 49.8, 43.8, 10, -4),
            Slice(75, 46, 40, 9, -4),
            Slice(CROWN, 39, 33, 7, -4),
        )
        if self.eye[1] < FRONT:
            self.front()
        if side > 0:
            self.lever()

    def lever(self) -> None:
        """The filament cutter sticks out of the right side."""
        self.solid(DARK, Slice(44, 4, 12, 1.8, -6), Slice(58, 4, 12, 1.8, -6), x=27.8)

    def front(self) -> None:
        panel = Slice(0, 31, 37, 5).ring()
        self.decal(panel, (0, 48.5), PANEL)
        self.decal(Slice(0, 28.5, 34.5, 4).ring(), (0, 48.5), (54, 57, 63))
        self.decal(Slice(0, 25, 25, 12.5).ring(), (0, 52), (16, 17, 19))
        turns = np.linspace(0, 1, 8)
        for blade in range(9):
            first = blade / 9 * math.tau
            inner, outer = 4.0, 11.6
            radius = inner + (outer - inner) * turns
            lead, trail = first + 0.75 * turns, first + 0.36 + 0.75 * turns
            edge = np.stack([radius * np.cos(lead), radius * np.sin(lead)], axis=1)
            back = np.stack([radius * np.cos(trail), radius * np.sin(trail)], axis=1)
            self.decal(np.concatenate([edge, back[::-1]]), (0, 52), (70, 73, 80))
        self.decal(Slice(0, 9, 9, 4.5).ring(), (0, 52), (84, 88, 95))
        self.decal(Slice(0, 7, 7, 3.5).ring(), (0, 52), (58, 61, 67))
        self.decal(Slice(0, 11, 2.2, 1.1).ring(), (0, 34.6), (232, 240, 246))

    def decal(
        self, flat: np.ndarray, centre: tuple[float, float], color: Color
    ) -> None:
        """Paint a shape on the front, whose own shading would hide its colours."""
        x, z = flat[:, 0] + centre[0], flat[:, 1] + centre[1]
        points = np.stack([x, np.full_like(x, FRONT - 1.8), z], axis=1)
        self.lens.polygon(points + self.nozzle, color)

    def gantry(self) -> None:
        def carriage() -> None:
            self.solid(PANEL, Slice(30, 38, 5, 1.5, 23.8), Slice(68, 38, 5, 1.5, 23.8))

        if self.eye[1] < 26.5:
            self.beam()
            carriage()
        else:
            carriage()
            self.beam()

    def beam(self) -> None:
        middle, length = self.bed_left + self.bed_width / 2, self.bed_width + 44
        ends = [(middle + side * (length / 2 + 5), side) for side in (-1, 1)]
        ends.sort(key=lambda end: -abs(end[0] - self.eye[0]))

        def cap(x: float) -> None:
            self.solid(DARK, Slice(33, 10, 25, 3, 38), Slice(65, 10, 25, 3, 38), x=x)

        cap(ends[0][0])
        self.solid(
            BEAM,
            Slice(35, length, 18, 1.5, 38),
            Slice(37, length, 22, 1.5, 38),
            Slice(61, length, 22, 1.5, 38),
            Slice(63, length, 18, 1.5, 38),
            x=middle,
        )
        if self.eye[1] < 27:
            left, right = middle - length / 2 + 2, middle + length / 2 - 2
            for low, high, color in ((44.0, 54.0, RUBBER), (47.0, 51.0, STEEL)):
                strip = np.array(
                    [
                        (left, 26.9, low),
                        (right, 26.9, low),
                        (right, 26.9, high),
                        (left, 26.9, high),
                    ]
                )
                self.lens.polygon(strip + self.nozzle, color)
        cap(ends[1][0])

    def hoses(self) -> None:
        """The filament tube and the cable leave through the crown."""
        t = np.linspace(0, 1, 18)[:, None]
        routes = (
            (
                7.0,
                RUBBER,
                (-9, 4, CROWN - 1),
                (-12, 6, 120),
                (-34, 34, 150),
                (-60, 60, 175),
            ),
            (
                4.2,
                (226, 229, 231),
                (6, -4, CROWN - 1),
                (6, -6, 135),
                (26, 10, 190),
                (70, 40, 235),
            ),
        )
        for width, color, *knots in sorted(
            routes, key=lambda r: r[2][1], reverse=self.eye[1] < 0
        ):
            a, b, c, d = (np.array(knot, float) for knot in knots)
            line = (
                (1 - t) ** 3 * a
                + 3 * (1 - t) ** 2 * t * b
                + 3 * (1 - t) * t**2 * c
                + t**3 * d
            )
            r, g, b_ = color
            self.lens.stroke(
                line + self.nozzle,
                width,
                (round(r * 0.62), round(g * 0.62), round(b_ * 0.62)),
            )
            self.lens.stroke(
                line + self.nozzle + [-0.12 * width, 0, 0.1 * width],
                width * 0.55,
                color,
            )
