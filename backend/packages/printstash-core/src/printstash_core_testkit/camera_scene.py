# pyright: basic
"""Draws a print in 3D as a fixed camera next to the machine would see it."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from enum import StrEnum

import numpy as np
from PIL import Image, ImageDraw

from .gcode_path import Toolpath
from .toolhead import Color, Toolhead

SUPERSAMPLING = 2
KEYFRAME = 6000
STRAND_MM = 0.48
NEAR_MM = 8.0


class Failure(StrEnum):
    """What goes wrong on the bed while the printer keeps going."""

    SPAGHETTI = "spaghetti"
    DETACHED = "detached"


@dataclass(frozen=True)
class Pose:
    azimuth: float = -58.0
    elevation: float = 24.0
    zoom: float = 1.0


@dataclass(frozen=True)
class Shot:
    """Everything one picture depends on."""

    tool: Toolpath
    laid: int = 0
    printing: bool = False
    pose: Pose = Pose()
    color: Color = (232, 121, 43)
    failure: Failure | None = None
    failed_after: int = 0

    @property
    def sound(self) -> int:
        """How many segments were laid before the failure."""
        return min(self.laid, self.failed_after) if self.failure else self.laid


class Lens:
    """Projects millimetres to pixels and paints on one image."""

    def __init__(self, width: int, height: int, tool: Toolpath, pose: Pose) -> None:
        self.width, self.height = width, height
        if len(tool.end):
            low, high = tool.end.min(axis=0), tool.end.max(axis=0)
        else:
            low = np.array([tool.bed[0] / 2 - 45, tool.bed[1] / 2 - 45, 0.0])
            high = low + [90, 90, 40]
        middle = (low + high) / 2
        target = np.array([middle[0], middle[1], high[2] * 0.5 + 18])
        size = max(95.0, float(np.linalg.norm(high - low)))
        azimuth, elevation = math.radians(pose.azimuth), math.radians(pose.elevation)
        away = np.array(
            [
                math.cos(azimuth) * math.cos(elevation),
                math.sin(azimuth) * math.cos(elevation),
                math.sin(elevation),
            ]
        )
        self.eye = target + away * size * 1.75 / pose.zoom
        right = np.cross(-away, [0, 0, 1.0])
        right /= np.linalg.norm(right)
        self.axes = np.stack([right, np.cross(right, -away), -away])
        self.focal = height * 1.15
        self.draw: ImageDraw.ImageDraw

    def onto(self, image: Image.Image) -> Lens:
        self.draw = ImageDraw.Draw(image)
        return self

    def seen(self, points: np.ndarray) -> np.ndarray:
        return (np.asarray(points, float) - self.eye) @ self.axes.T

    def flat(self, seen: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        depth = np.maximum(seen[:, 2], NEAR_MM)
        x = self.width / 2 + seen[:, 0] / depth * self.focal
        y = self.height / 2 - seen[:, 1] / depth * self.focal
        return np.stack([x, y], axis=1), depth

    def polygon(
        self, points: np.ndarray, fill: Color, outline: Color | None = None
    ) -> None:
        seen, kept = self.seen(points), []
        for a, b in zip(seen, np.roll(seen, -1, axis=0), strict=True):
            if a[2] >= NEAR_MM:
                kept.append(a)
            if (a[2] >= NEAR_MM) != (b[2] >= NEAR_MM):
                kept.append(a + (b - a) * (NEAR_MM - a[2]) / (b[2] - a[2]))
        if len(kept) > 2:
            corners, _ = self.flat(np.array(kept))
            self.draw.polygon(
                [(x, y) for x, y in corners], fill=fill, outline=outline or fill
            )

    def stroke(self, points: np.ndarray, width_mm: float, fill: Color) -> None:
        flat, depth = self.flat(self.seen(points))
        width = max(1, round(width_mm * self.focal / float(depth.mean())))
        self.draw.line([(x, y) for x, y in flat], fill=fill, width=width, joint="curve")


class Renderer:
    """Paints shots, keeping finished stretches so a live print adds only its newest."""

    def __init__(self, width: int, height: int) -> None:
        self.width, self.height = width * SUPERSAMPLING, height * SUPERSAMPLING
        self.key: tuple[object, ...] | None = None
        self.kept: list[tuple[int, Image.Image]] = []
        self.lens: Lens

    def frame(self, shot: Shot) -> Image.Image:
        tool, sound = shot.tool, shot.sound
        fallen = shot.failure is Failure.DETACHED and shot.laid > sound
        key = (id(tool), shot.pose, shot.color, fallen and sound)
        if key != self.key:
            self.key = key
            self.lens = Lens(self.width, self.height, tool, shot.pose)
            self.kept = [(0, self.room(tool.bed))]
        while len(self.kept) > 1 and self.kept[-1][0] > sound:
            self.kept.pop()
        start, end = _fall(tool, sound) if fallen else (tool.start, tool.end)
        at, image = self.kept[-1]
        while sound - at >= KEYFRAME:
            image = image.copy()
            self.lens.onto(image)
            self.strands(start[at : at + KEYFRAME], end[at : at + KEYFRAME], shot.color)
            at += KEYFRAME
            self.kept.append((at, image))
        image = image.copy()
        self.lens.onto(image)
        self.strands(start[at:sound], end[at:sound], shot.color)
        if shot.failure and shot.laid > sound:
            self.mess(shot)
        self.machine(shot)
        return image.reduce(SUPERSAMPLING)

    def machine(self, shot: Shot) -> None:
        tool = shot.tool
        if shot.printing:
            nozzle = (
                tool.end[max(0, shot.laid - 1)]
                if len(tool.end)
                else np.array([0, 0, 0.3])
            )
        else:
            top = float(tool.end[:, 2].max()) if len(tool.end) else 0.0
            nozzle = np.array([tool.bed[0] * 0.06, tool.bed[1] * 0.94, top + 12])
        Toolhead(self.lens, nozzle, tool.bed[0]).draw(hot=shot.printing)

    def room(self, bed: tuple[float, float]) -> Image.Image:
        ramp = np.linspace(0, 1, self.height)[:, None, None]
        wall = np.array([58, 62, 68]) * (1 - ramp) + np.array([26, 28, 31]) * ramp
        image = Image.fromarray(
            np.broadcast_to(wall, (self.height, self.width, 3)).astype(np.uint8)
        )
        lens, (x, y) = self.lens.onto(image), bed
        lens.polygon(_sheet(-8, x + 8, y + 8, -7), (14, 15, 17))
        lens.polygon(_sheet(0, x, y, 0), (47, 49, 54), (92, 95, 102))
        for across, along, swap in ((x, y, False), (y, x, True)):
            for step in range(0, int(across) + 1, 10):
                line = np.array([[step, 0, 0], [step, along, 0]], float)
                color = (72, 75, 82) if step % 50 == 0 else (55, 58, 63)
                lens.stroke(line[:, [1, 0, 2]] if swap else line, 0.3, color)
        return image

    def strands(
        self,
        start: np.ndarray,
        end: np.ndarray,
        color: Color,
        width_mm: float = STRAND_MM,
    ) -> None:
        """Draw filament as shaded tubes, in the order it was laid down."""
        if not len(start):
            return
        lens = self.lens
        p, depth = lens.flat(lens.seen(start))
        q, _ = lens.flat(lens.seen(end))
        along = end - start
        length = np.maximum(np.linalg.norm(along[:, :2], axis=1), 1e-6)
        normal = np.stack([-along[:, 1] / length, along[:, 0] / length], axis=1)
        facing = (normal * (lens.eye[:2] - start[:, :2])).sum(axis=1)
        normal *= np.sign(facing)[:, None] + 1e-9
        shade = 0.5 + 0.38 * np.clip(normal @ np.array([0.35, -0.94]), -0.6, 1)
        shade += 0.05 * np.sin(start[:, 2] * 9)
        base = np.array(color, float)
        body = np.clip(base * shade[:, None], 0, 255).astype(int)
        gleam = np.clip(base * (shade[:, None] + 0.2) + 14, 0, 255).astype(int)
        width = np.maximum(width_mm * lens.focal / depth, 1.0)
        for i in range(len(start)):
            (x0, y0), (x1, y1), wide = p[i], q[i], width[i]
            lens.draw.line((x0, y0, x1, y1), fill=tuple(body[i]), width=round(wide) + 1)
            if wide > 2.5:
                up = wide * 0.22
                bright = max(1, round(wide * 0.35))
                lens.draw.line(
                    (x0, y0 - up, x1, y1 - up), fill=tuple(gleam[i]), width=bright
                )

    def mess(self, shot: Shot) -> None:
        """Loose filament: curls that leave the nozzle and fall in a heap."""
        rng = random.Random(7)
        tool, sound = shot.tool, shot.sound
        last = tool.end[max(0, sound - 2500) : max(sound, 1)]
        centre, top = last.mean(axis=0), float(last[:, 2].max())
        spread = max(9.0, float(np.ptp(last[:, 0]) + np.ptp(last[:, 1])) / 4)
        amount = (shot.laid - sound) / max(1, len(tool.end))
        floor = 0.0 if shot.failure is Failure.DETACHED else top
        for _ in range(min(420, 4 + int(amount * 1100))):
            x = centre[0] + rng.gauss(0, spread * 0.6)
            y = centre[1] + rng.gauss(0, spread * 0.6)
            z = floor + rng.random() ** 2 * min(38, 5 + amount * 90)
            angle = rng.random() * math.tau
            bend = rng.choice((-1, 1)) * rng.uniform(0.12, 0.5)
            curl = []
            for _ in range(rng.randint(18, 60)):
                curl.append((x, y, max(0.3, z)))
                angle += bend + rng.gauss(0, 0.12)
                x += math.cos(angle) * 1.7
                y += math.sin(angle) * 1.7
                resting = (
                    z <= floor + 1
                    and max(abs(x - centre[0]), abs(y - centre[1])) < spread
                )
                z += rng.gauss(0, 0.5) - (0 if resting else 0.55)
            line = np.array(curl)
            self.strands(line[:-1], line[1:], shot.color, 0.55)


def _sheet(corner: float, x: float, y: float, z: float) -> np.ndarray:
    return np.array(
        [(corner, corner, z), (x, corner, z), (x, y, z), (corner, y, z)], float
    )


def _fall(tool: Toolpath, sound: int) -> tuple[np.ndarray, np.ndarray]:
    """Turn and move what was printed, as a part that came off the bed."""
    part = tool.end[: max(sound, 1)]
    middle = (part.min(axis=0) + part.max(axis=0)) / 2 * [1, 1, 0]
    c, s = math.cos(0.6), math.sin(0.6)
    turn = np.array([[c, s, 0], [-s, c, 0], [0, 0, 1]])
    start, end = (
        (points - middle) @ turn + middle + [24, -14, 0]
        for points in (tool.start, tool.end)
    )
    return start, end
