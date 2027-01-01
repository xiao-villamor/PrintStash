"""Validate per-instance edits before building any native project data."""

import struct
from array import array
from dataclasses import dataclass
from enum import StrEnum

from .errors import Code, Refusal
from .profiles import Bed, Profile, Rectangle
from .settings import apply_settings

OPTION_KEYS = frozenset({"filament", "overrides", "supports", "colors", "modifiers"})
_OVERRIDES = frozenset(
    {
        "wall_loops",
        "top_shell_layers",
        "bottom_shell_layers",
        "sparse_infill_density",
        "sparse_infill_pattern",
        "outer_wall_speed",
        "inner_wall_speed",
    }
)
_BOX_AXES = frozenset({"x", "y", "z", "width", "depth", "height"})
_COLORS = ("4", "8", "0C", "1C")
_SUPPORTS = {"enforce": "4", "block": "8"}


class Kind(StrEnum):
    MODIFIER = "modifier"
    NEGATIVE = "negative"
    ENFORCER = "support_enforcer"
    BLOCKER = "support_blocker"


@dataclass(frozen=True)
class Paint:
    first: int
    last: int
    code: str

    def check_faces(self, positions: array) -> None:
        face_data = memoryview(positions)[self.first * 9 : (self.last + 1) * 9]
        for x, y, z, bx, by, bz, cx, cy, cz in struct.iter_unpack("=9f", face_data):
            u, v, w = bx - x, by - y, bz - z
            a, b, c = cx - x, cy - y, cz - z
            if v * c == w * b and w * a == u * c and u * b == v * a:
                raise Refusal(
                    Code.INVALID_PLATE, "A selected triangle has no printable surface"
                )


@dataclass(frozen=True)
class Modifier:
    kind: Kind
    x: float
    y: float
    z: float
    width: float
    depth: float
    height: float
    overrides: dict[str, str]

    def check_position(self, bounds: Rectangle, height: float, bed: Bed) -> None:
        x = bounds.left + bounds.width / 2 + self.x
        y = bounds.front + bounds.depth / 2 + self.y
        box = Rectangle(
            x - self.width / 2,
            y - self.depth / 2,
            x + self.width / 2,
            y + self.depth / 2,
        )
        for axis, size in ((x, self.width), (y, self.depth), (self.z, self.height)):
            low, high = array("f", (axis - size / 2, axis + size / 2))
            if low >= high:
                raise Refusal(
                    Code.INVALID_PLATE, "The modifier collapses at mesh precision"
                )
        limits = bed.bounds
        if (
            self.z < self.height / 2
            or self.z + self.height / 2 > bed.height
            or box.left < limits.left
            or box.front < limits.front
            or box.right > limits.right
            or box.back > limits.back
            or any(box.overlaps(zone) for zone in bed.exclusions)
        ):
            raise Refusal(
                Code.INVALID_PLATE, "Place each modifier inside the usable build volume"
            )
        if not bounds.overlaps(box) or self.z - self.height / 2 >= height:
            raise Refusal(
                Code.INVALID_PLATE,
                "Move the modifier so it intersects the object bounds",
            )


@dataclass(frozen=True)
class Options:
    filament: int
    overrides: dict[str, str]
    supports: tuple[Paint, ...]
    colors: tuple[Paint, ...]
    modifiers: tuple[Modifier, ...]

    @property
    def advanced(self) -> bool:
        return self.filament != 1 or bool(
            self.overrides or self.supports or self.colors or self.modifiers
        )

    def check_mesh(
        self, bounds: Rectangle, height: float, positions: array, bed: Bed
    ) -> None:
        for paint in (self.supports, self.colors):
            if paint and paint[-1].last >= len(positions) // 9:
                raise Refusal(
                    Code.INVALID_PLATE,
                    "A paint range exceeds the source triangle count",
                )
            for region in paint:
                region.check_faces(positions)
        for box in self.modifiers:
            box.check_position(bounds, height, bed)


def _edits(raw: object, profile: Profile) -> dict[str, str]:
    if not isinstance(raw, dict) or not raw or raw.keys() - _OVERRIDES:
        raise Refusal(
            Code.INVALID_PLATE, "Choose supported object-specific print settings"
        )
    try:
        values = apply_settings(profile.process, raw)
    except ValueError as exc:
        raise Refusal(
            Code.INVALID_PLATE, "Check the object-specific print settings"
        ) from exc
    return {k: values[k][0] if isinstance(values[k], list) else values[k] for k in raw}


def _slot(value: object, count: int) -> int:
    if type(value) is not int or not 1 <= value <= count:
        raise Refusal(Code.INVALID_PLATE, "Select a configured filament slot")
    return value


def _ranges(raw: object, field: str, slots: int) -> tuple[Paint, ...]:
    if not isinstance(raw, list) or len(raw) > 4096:
        raise Refusal(
            Code.INVALID_PLATE, "Limit each object to 4,096 ranges per paint tool"
        )
    result: list[Paint] = []
    for row in raw:
        if (
            not isinstance(row, dict)
            or set(row) != {"first", "last", field}
            or type(row["first"]) is not int
            or type(row["last"]) is not int
            or not 0 <= row["first"] <= row["last"]
            or (result and row["first"] <= result[-1].last)
        ):
            raise Refusal(
                Code.INVALID_PLATE, "Use ordered, non-overlapping triangle ranges"
            )
        value = row[field]
        if field == "filament":
            code = _COLORS[_slot(value, slots) - 1]
        elif isinstance(value, str) and value in _SUPPORTS:
            code = _SUPPORTS[value]
        else:
            raise Refusal(
                Code.INVALID_PLATE, "Choose enforce or block for support paint"
            )
        result.append(Paint(row["first"], row["last"], code))
    return tuple(result)


def _box(row: object, profile: Profile) -> Modifier:
    if not isinstance(row, dict) or not isinstance(row.get("kind"), str):
        raise Refusal(Code.INVALID_PLATE, "Expected a modifier box")
    try:
        kind = Kind(row["kind"])
    except ValueError as exc:
        raise Refusal(Code.INVALID_PLATE, "Choose a supported modifier type") from exc
    expected = {"kind", "overrides"} if kind is Kind.MODIFIER else {"kind"}
    if (
        set(row) != _BOX_AXES | expected
        or any(
            type(row[k]) not in (int, float) or not -10000 <= row[k] <= 10000
            for k in _BOX_AXES
        )
        or max(abs(row["x"]), abs(row["y"])) > 1000
        or min(row["z"], row["width"], row["depth"], row["height"]) <= 0
    ):
        raise Refusal(Code.INVALID_PLATE, "Check the modifier dimensions and placement")
    edits = _edits(row["overrides"], profile) if kind is Kind.MODIFIER else {}
    return Modifier(kind=kind, overrides=edits, **{k: row[k] for k in _BOX_AXES})


def parse_options(raw: dict, profile: Profile, slots: int) -> Options:
    boxes = raw.get("modifiers", [])
    if not isinstance(boxes, list) or len(boxes) > 8:
        raise Refusal(Code.INVALID_PLATE, "Use up to eight modifiers per object")
    options = Options(
        filament=_slot(raw.get("filament", 1), slots),
        overrides=_edits(raw["overrides"], profile) if "overrides" in raw else {},
        supports=_ranges(raw.get("supports", []), "mode", slots),
        colors=_ranges(raw.get("colors", []), "filament", slots),
        modifiers=tuple(_box(row, profile) for row in boxes),
    )
    if profile.process["enable_support"] != "1" and (
        options.supports
        or any(box.kind in (Kind.ENFORCER, Kind.BLOCKER) for box in options.modifiers)
    ):
        raise Refusal(
            Code.INVALID_PLATE, "Enable supports before editing their placement"
        )
    return options
