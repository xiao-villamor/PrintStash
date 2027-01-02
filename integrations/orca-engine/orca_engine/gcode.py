"""Bounded streaming checks for OrcaSlicer's Marlin and Klipper plate files."""

import hashlib
import math
import re
from typing import BinaryIO

from . import GENERATOR
from .changes import AREA_MM2, Action, ToolChanges
from .errors import Code, Refusal
from .palette import Palette
from .profiles import Bed
from .startup import Startup
from .toolpath import TravelBounds

_COMMON = frozenset(
    b"G0 G1 G2 G3 G17 G21 G28 G90 G91 G92 M73 M83 M104 M106 M107 M109 M140 M190 M204 M400".split()
)
_COMMANDS = {
    "marlin": _COMMON
    | frozenset(
        b"G29 G29.1 G29.2 G380 M17 M18 M73.2 M142 M201 M201.2 M203 M205 M220 M221 M290 "
        b"M412 M500 M620 M620.1 M621 M622 M622.1 M623 M624 M625 M900 M960 M963 M964 M969 "
        b"M970.3 M971 M972 M973 M974 M975 M976 M977 M980.3 M981 M991 M1002 M1004 M1006 T0 T1000 T1100 T255".split()
    ),
    "klipper": _COMMON
    | frozenset(
        b"EXCLUDE_OBJECT_DEFINE EXCLUDE_OBJECT_END EXCLUDE_OBJECT_START PRINT_END PRINT_START "
        b"SET_PRESSURE_ADVANCE SET_VELOCITY_LIMIT SPEED_NORMAL__POST_PURGE_FOR_TPU SPEED_SLOW_PRE_PURGE_FOR_TPU".split()
    ),
}
_CONTROL = re.compile(rb"[\x00-\x08\x0a-\x1f\x7f]")
_NUMBER = rb"[+-]?(?:\d{1,8}(?:\.\d{0,10})?|\.\d{1,10})"
_MOVE = re.compile(rb"[XYZEFIJRP]" + _NUMBER)
_HEAT = re.compile(rb"[SR](\d{1,3}(?:\.\d{1,4})?)")
_TEMPERATURES = {b"M104": 300, b"M109": 300, b"M140": 120, b"M190": 120}


def _movement(args: list[bytes]) -> dict[bytes, float]:
    move = {}
    for word in args:
        key = word[:1]
        if key in move or not _MOVE.fullmatch(word):
            raise ValueError("Invalid movement parameter")
        move[key] = float(word[1:])
    if not 0 <= move.get(b"F", 0) <= 200000:
        raise ValueError("Unexpected movement speed")
    return move


class _Feed:
    def __init__(self, length: float):
        self.expected = length
        self.tolerance = max(0.01, length * 1e-5)
        self.deposited = 0.0
        self.retracted = 0.0
        self.unmatched = 0.0

    def record(self, delta: float, moving: bool, approved: bool, *, xy: bool) -> None:
        if delta > 0:
            if moving:
                self.deposited += delta
                if self.deposited > self.expected + self.tolerance:
                    raise ValueError("Extrusion exceeds the reported filament length")
            elif not approved:
                self.unmatched += max(0, delta - self.retracted)
                if (
                    (not self.retracted and not xy)
                    or delta > self.retracted + 0.0001
                    or self.unmatched > min(0.25, self.tolerance)
                ):
                    raise ValueError("Unexplained stationary extrusion")
            elif delta > 100:
                raise ValueError("Oversized startup purge")
        self.retracted = max(0, self.retracted - delta)
        if self.retracted > 20:
            raise ValueError("Oversized filament retraction")

    def finish(self) -> None:
        if abs(self.expected - self.deposited) > self.tolerance:
            raise ValueError("G-code deposition disagrees with the reported length")


class _Motion:
    def __init__(self, bed: Bed, flavor: str, summary: dict, palette: Palette):
        self.allowed = _COMMANDS[flavor]
        self.marlin = flavor == "marlin"
        self.bounds = TravelBounds(bed)
        self.calibration = TravelBounds(bed, calibration=True)
        if len(summary["filaments"]) != (len(palette) or 1):
            raise ValueError("Unexpected number of filament statistics")
        self.tools = ToolChanges(palette, summary) if len(palette) > 1 else None
        self.feeds = [
            _Feed(f["length"] - (f["flush"]["volume"] / AREA_MM2 if self.tools else 0))
            for f in summary["filaments"]
        ]
        self.feed = self.feeds[0]
        self.position: dict[bytes, float] = {}
        self.shift: dict[bytes, float] = {}
        self.relative = False
        self.relative_e = False
        self.extruder: float | None = None
        self.parked = False
        self.traveled = False

    def _reset(self, move: dict[bytes, float]) -> None:
        if not move or move.keys() - {b"X", b"Y", b"Z", b"E"}:
            raise ValueError("Invalid coordinate reset")
        for axis, value in move.items():
            if axis == b"E":
                self.extruder = value
            elif axis in self.position:
                self.shift[axis] = self.position[axis] - value
            else:
                raise ValueError("Cannot reset an unknown physical position")

    def _extrusion_delta(self, move: dict[bytes, float]) -> float:
        if b"E" not in move:
            return 0
        value = move[b"E"]
        previous = self.extruder
        if self.relative_e:
            if previous is not None:
                self.extruder = previous + value
            return value
        self.extruder = value
        if previous is None:
            raise ValueError("Unknown absolute extrusion origin")
        return value - previous

    def _travel(self, op: bytes, move: dict[bytes, float], approved: bool) -> bool:
        start = self.position.copy()
        for axis in self.bounds.axes:
            if axis not in move:
                continue
            if self.relative:
                if axis in start:
                    self.position[axis] = start[axis] + move[axis]
            else:
                self.position[axis] = self.shift.get(axis, 0) + move[axis]
        delta = self._extrusion_delta(move)
        extruding = delta > 0
        arc = op in (b"G2", b"G3")
        stationary = not arc and self.bounds.axes.keys().isdisjoint(move)
        if not approved or (extruding and not stationary):
            bounds = self.calibration if approved else self.bounds
            if not bounds.allows(op, move, start, self.position, extruding):
                self.parked = True
            if extruding and (
                self.parked or len(start) != 3 or not bounds.contains(start)
            ):
                raise ValueError(
                    "Extrusion crosses an unknown or out-of-bounds position"
                )
        if not extruding and (arc or start != self.position):
            self.traveled = True
        moving = extruding and (
            arc
            or start.get(b"X") != self.position.get(b"X")
            or start.get(b"Y") != self.position.get(b"Y")
        )
        if delta:
            if self.tools and (self.tools.active is None or self.tools.unloading):
                raise ValueError("Extrusion without an active material slot")
            self.feed.record(delta, moving, approved, xy=b"X" in move or b"Y" in move)
        return moving

    def _tool_command(self, command: bytes, layer: int) -> bool:
        tools = self.tools
        if tools is None:
            return False
        action = tools.accept(command, layer)
        if action is Action.ORDINARY:
            return False
        if action is Action.PARK and (
            self.relative
            or not self.relative_e
            or self.shift
            or self.parked
            or len(self.position) != 3
            or not math.isclose(self.feed.retracted, 2, abs_tol=0.0002)
        ):
            raise ValueError("Unexpected state at a filament change")
        if action in (Action.SELECT, Action.RESUME):
            if tools.active is None or not self.feeds[tools.active].expected > 0:
                raise ValueError("Unreported active filament")
            self.feed = self.feeds[tools.active]
        if action is Action.RESUME:
            if tools.park_z is None:
                raise ValueError("Missing return height")
            self.position = {
                b"X": 165.0,
                b"Y": 256.0,
                b"Z": tools.park_z,
            }
            self.feed.retracted = 2
            self.extruder = -2
        return True

    def finish(self) -> None:
        if self.tools is not None:
            self.tools.finish()
        for feed in self.feeds:
            feed.finish()

    def deposits(self, command: bytes, startup: Startup | None, layer: int) -> bool:
        if self.tools is not None and self._tool_command(command, layer):
            return False
        op, *args = command.split()
        if op not in self.allowed or not command.isascii():
            raise ValueError("Unexpected printer command")
        approved = startup is not None and startup.accepts(op, command)
        if op in _TEMPERATURES:
            heat = _HEAT.fullmatch(args[0]) if len(args) == 1 else None
            if not heat or float(heat[1]) > _TEMPERATURES[op]:
                raise ValueError("Unsupported heater instruction")
        if op in (b"PRINT_START", b"G29") and not approved:
            raise ValueError("Unexpected startup probing command")
        if op in (b"G90", b"G91", b"M83"):
            if args:
                raise ValueError("Unexpected mode parameters")
            if op == b"M83":
                self.relative_e = True
            else:
                self.relative = op == b"G91"
                if self.marlin:
                    self.relative_e = self.relative
        elif op in (
            b"G28",
            b"G29",
            b"G29.1",
            b"G29.2",
            b"G380",
            b"M290",
            b"PRINT_START",
        ):
            if op != b"G29.1" or not approved:
                self.position.clear()
                self.shift.clear()
            self.parked |= not approved
        elif op == b"G92":
            self._reset(_movement(args))
        elif op in (b"G0", b"G1", b"G2", b"G3"):
            return self._travel(op, _movement(args), approved)
        return False


def _require_layer_count(line: bytes, prefix: bytes, layers: int) -> None:
    if line != prefix + str(layers).encode():
        raise Refusal(
            Code.LAYER_MISMATCH,
            "The G-code reports conflicting layer counts. Review fine details or reorient the model.",
        )


def _check_footer(footer: list[bytes], summary: dict) -> None:
    materials = summary["filaments"]
    fields = [
        (b"filament used [mm]", [m["length"] for m in materials]),
        (b"filament used [cm3]", [m["volume"] / 1000 for m in materials]),
        (b"filament used [g]", [m["weight"] for m in materials]),
        (b"filament cost", [m["cost"] for m in materials]),
    ]
    if len(footer) == 9:
        fields.extend(
            [
                (b"total filament used [g]", [summary["weight"]]),
                (b"total filament cost", [summary["filament_cost"]]),
            ]
        )
        _require_layer_count(
            footer[6], b"; total layers count = ", summary["layer_count"]
        )
        for label, line in zip(
            (b"printing", b"first layer printing"), footer[7:], strict=True
        ):
            if not line.startswith(b"; estimated " + label + b" time (normal mode) = "):
                raise ValueError("Invalid estimated time footer")
    elif len(footer) != 4:
        raise ValueError("Missing or unexpected G-code footer")
    for line, (label, expected) in zip(footer[: len(fields)], fields, strict=True):
        key, _, raw = line.partition(b" = ")
        if key != b"; " + label:
            raise ValueError("Malformed G-code footer")
        for field, target in zip(raw.split(b", "), expected, strict=True):
            if not re.fullmatch(rb"[0-9]+(?:\.[0-9]+)?", field):
                raise ValueError("Malformed G-code footer")
            value = float(field)
            if not math.isfinite(value) or abs(value - target) > 0.0051:
                raise ValueError("G-code footer disagrees with statistics")


def _layer_height(raw: bytes, expected: float, limit: float) -> float:
    if not re.fullmatch(rb"[0-9]{1,3}(?:\.[0-9]{1,7})?", raw):
        raise ValueError("Unexpected layer height")
    z = float(raw)
    if not 0 < z <= limit or abs(z - expected) > 0.000501:
        raise ValueError("Layer height differs from statistics")
    return z


def digest(
    stream: BinaryIO,
    summary: dict,
    flavor: str,
    bed: Bed,
    *,
    startup: Startup | None = None,
    palette: Palette = (),
) -> str:
    motion = _Motion(bed, flavor, summary, palette)
    checksum = hashlib.sha256()
    layers = 0
    height_markers = 0
    final_travel = summary["travel_only_last_layer"]
    height_prefix = b";Z:" if flavor == "klipper" else b"; Z_HEIGHT: "
    generated = announced = active = printed = finished = config = False
    footer = []
    role = b""
    while data := stream.readline(65537):
        if (
            len(data) > 65536
            or not data.endswith(b"\n")
            or _CONTROL.search(data, 0, len(data) - 1)
        ):
            raise ValueError("Invalid G-code line")
        checksum.update(data)
        line = data.strip()
        if not line:
            continue
        if not active and not line.startswith(b";"):
            raise ValueError("Unexpected command outside the executable block")
        if finished:
            if line == b"; CONFIG_BLOCK_START" and not footer and not config:
                config = True
            elif config:
                config = line != b"; CONFIG_BLOCK_END"
            elif len(footer) < 9:
                footer.append(line)
            else:
                raise ValueError("Unexpected content after G-code footer")
        elif not active:
            if line == b"; EXECUTABLE_BLOCK_START":
                if not generated or not announced:
                    raise ValueError("Missing OrcaSlicer header")
                active = True
            elif line.startswith(b"; generated by "):
                generated = line.startswith(f"; generated by {GENERATOR} on ".encode())
            elif line.startswith(b"; total layer number:"):
                _require_layer_count(
                    line, b"; total layer number: ", summary["layer_count"]
                )
                announced = True
        elif line in (b"; CHANGE_LAYER", b";LAYER_CHANGE"):
            if startup is not None:
                startup.finish()
                startup = None
            if motion.tools is not None:
                motion.tools.check_layer()
            layers += 1
            motion.traveled = False
        elif (motion.tools is not None or final_travel) and line.startswith(
            height_prefix
        ):
            if layers != height_markers + 1 or layers > summary["layer_count"]:
                raise ValueError("Missing or repeated layer height")
            z = _layer_height(
                line.removeprefix(height_prefix),
                summary["layer_z"][layers - 1],
                bed.height,
            )
            height_markers += 1
            if motion.tools is not None:
                motion.tools.record_height(z)
        elif motion.tools is not None and line.startswith(b"; FEATURE: "):
            role = line.removeprefix(b"; FEATURE: ")
        elif line == b"; EXECUTABLE_BLOCK_END":
            active = False
            finished = True
        elif (
            (command := line.partition(b";")[0].strip())
            and motion.deposits(command, startup, layers)
            and layers > 0
        ):
            if final_travel and layers == summary["layer_count"]:
                raise ValueError("Unexpected deposition on a travel-only layer")
            if motion.tools is not None:
                motion.tools.check_role(role)
            printed = True
    if final_travel and (height_markers != layers or not motion.traveled):
        raise ValueError("Missing height or movement on a travel-only layer")
    if not finished or config or not printed or layers != summary["layer_count"]:
        raise ValueError(
            "Incomplete G-code, missing extrusion or inconsistent layer count"
        )
    motion.finish()
    _check_footer(footer, summary)
    return checksum.hexdigest()
