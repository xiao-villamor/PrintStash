"""Recognize complete, approved X1C swaps without accepting arbitrary purge motions."""

import hashlib
import math
import re
from enum import Enum, auto

from .palette import PURGE_MM3, Palette
from .profiles import NOZZLE_MM3, supports_multicolor

# The hashes cover every park, pulse, temperature and return movement of the two
# reviewed 2.5.3 outputs. Slot numbers, Z, acceleration and waypoints are checked
# separately. A comment or a partial match never authorizes an off-bed move.
_SEQUENCES = {
    "PLA": "4f8d983a67f9adb308bf4d49855c7337a9216c324d42ad7c76259979965ab7f1",
    "PETG": "1e6aef2f79417f6335d311a0e1c61bf281404aa07c31f8e9f254c5a30d249fe9",
}
_START = re.compile(rb"M620 S([0-3])A")
_TOOL = re.compile(rb"T([0-3])")
_LIFT = re.compile(rb"G1 Z(\d{1,3}(?:\.\d{1,5})?) F(1200|3000)")
_WAYPOINT = re.compile(rb"M620\.1 X([.0-9]{1,10}) Y([.0-9]{1,10}) F21000 P([012])")
_STATUS = re.compile(rb"M73 P(?:100|\d{1,2}) R\d{1,7}")
_FAN = re.compile(rb"M106 S(\d{1,3})")
AREA_MM2 = math.pi * (1.75 / 2) ** 2


class Action(Enum):
    ORDINARY = auto()
    SELECT = auto()
    PARK = auto()
    RESUME = auto()
    CONSUMED = auto()


class _Change:
    def __init__(
        self,
        source: int,
        target: int,
        z: float,
        second: bool,
        material: str,
        acceleration: bytes,
    ):
        self.source = source
        self.target = target
        self.z = z
        self.expected = _SEQUENCES[material]
        self.acceleration = acceleration
        self.lines = 0
        self.second = second
        self.waypoints = 0
        self.commands = [b"M620"]

    def consume(self, command: bytes) -> bool:
        self.lines += 1
        if len(command) > 128 or self.lines > 160 or b"*" in command or command == b"T":
            raise ValueError("Malformed filament change")
        if _STATUS.fullmatch(command) or (
            (fan := _FAN.fullmatch(command)) and int(fan[1]) <= 255
        ):
            return False
        if point := _WAYPOINT.fullmatch(command):
            if (
                not self.second
                or int(point[3]) != self.waypoints
                or len(self.commands) != 18
                or not 0 <= float(point[1]) <= 256
                or not 0 <= float(point[2]) <= 256
            ):
                raise ValueError("Unexpected filament change waypoint")
            self.waypoints += 1
            return False
        if command == f"M621 S{self.target}A".encode():
            self.commands.append(b"M621")
            if (
                self.waypoints != (3 if self.second else 0)
                or hashlib.sha256(b"\n".join(self.commands)).hexdigest()
                != self.expected
            ):
                raise ValueError(
                    "Filament change differs from the verified machine sequence"
                )
            return True
        if command == f"T{self.target}".encode():
            command = b"T"
        elif command.startswith(b"M620.11 "):
            command = command.replace(f" I{self.source} ".encode(), b" I* ")
        elif lift := _LIFT.fullmatch(command):
            if not math.isclose(float(lift[1]), self.z, abs_tol=1e-5):
                raise ValueError("Unexpected filament change height")
            command = b"G1 Z* F" + lift[2]
        elif command == (
            b"M204 S9000" if len(self.commands) == 1 else b"M204 S" + self.acceleration
        ):
            command = b"M204 S*"
        self.commands.append(command)
        return False


class ToolChanges:
    def __init__(self, palette: Palette, summary: dict):
        if not all(supports_multicolor(slot.profile) for slot in palette):
            raise ValueError("No approved filament change sequence")
        self.material = palette[0].profile.filament["filament_type"][0]
        self.height = palette[0].profile.bed.height
        self.layers = summary["layer_z"]
        self.process = palette[0].profile.process
        self.park_z: float | None = None
        self.expected = summary["filament_changes"]
        self.support_tools = {
            b"Support": int(self.process.get("support_filament", "0")),
            b"Support interface": int(
                self.process.get("support_interface_filament", "0")
            ),
        }
        self.reported_support: set[int] = set()
        self.printed_support: set[int] = set()
        if any(self.support_tools.values()):
            for index, record in enumerate(summary["filaments"]):
                if not record["weight"]:
                    continue
                support = record.get("support")
                volume = support.get("volume") if isinstance(support, dict) else None
                if (
                    not isinstance(volume, (int, float))
                    or isinstance(volume, bool)
                    or not 0 <= volume <= record["volume"]
                ):
                    raise ValueError("Invalid support material statistics")
                if volume:
                    self.reported_support.add(index)
        self.changed = 0
        self.reported = [f["flush"]["volume"] for f in summary["filaments"]]
        self.flushed = [0.0] * len(palette)
        self.initial: int | None = None
        self.active: int | None = None
        self.change: _Change | None = None
        self.unloading = False
        self.unloaded = False
        self.ended = False

    def _begin(self, target: int, layer: int) -> Action:
        if target >= len(self.flushed) or self.unloading:
            raise ValueError("Unavailable filament slot")
        if layer == 0 and self.initial is None and self.active is None:
            self.initial = target
            return Action.CONSUMED
        if (
            self.active is None
            or self.initial is not None
            or target == self.active
            or not 1 <= layer <= len(self.layers)
            or self.changed >= self.expected
        ):
            raise ValueError("Unexpected filament change")
        z = self.park_z
        if z is None or z > self.height:
            raise ValueError("Missing or out-of-range filament change height")
        key = "initial_layer_acceleration" if layer == 1 else "default_acceleration"
        acceleration = self.process.get(key)
        if (
            not isinstance(acceleration, list)
            or not acceleration
            or not re.fullmatch(r"[0-9]{1,5}", acceleration[0])
            or not 1 <= int(acceleration[0]) <= 20000
        ):
            raise ValueError("Invalid change acceleration")
        self.change = _Change(
            self.active,
            target,
            z,
            self.changed == 1,
            self.material,
            acceleration[0].encode(),
        )
        return Action.PARK

    def accept(self, command: bytes, layer: int) -> Action:
        if self.change is not None:
            current = self.change
            if not current.consume(command):
                return Action.CONSUMED
            self.flushed[current.source] += NOZZLE_MM3
            self.flushed[current.target] += PURGE_MM3 - NOZZLE_MM3 + 2 * AREA_MM2
            self.changed += 1
            self.active = current.target
            self.change = None
            return Action.RESUME
        if match := _START.fullmatch(command):
            return self._begin(int(match[1]), layer)
        if self.initial is not None:
            if command == f"T{self.initial}".encode() and self.active is None:
                self.active = self.initial
                return Action.SELECT
            if (
                command == f"M621 S{self.initial}A".encode()
                and self.active == self.initial
            ):
                self.initial = None
                return Action.CONSUMED
        if command == b"M620 S255" and layer == len(self.layers) and not self.unloading:
            self.unloading = True
            return Action.CONSUMED
        if command == b"T255" and self.unloading and not self.unloaded:
            self.unloaded = True
            return Action.CONSUMED
        if command == b"M621 S255" and self.unloaded and not self.ended:
            self.ended = True
            return Action.CONSUMED
        if (
            (layer and command.startswith((b"M620", b"M621")))
            or command.startswith((b"M620 S", b"M621 S", b"T255"))
            or _TOOL.fullmatch(command.split(maxsplit=1)[0])
        ):
            raise ValueError("Unverified tool selection")
        return Action.ORDINARY

    def record_height(self, layer: int, raw: bytes) -> None:
        if (
            not 1 <= layer <= len(self.layers)
            or self.park_z is not None
            or not re.fullmatch(rb"[0-9]{1,3}(?:\.[0-9]{1,7})?", raw)
        ):
            raise ValueError("Unexpected layer height")
        z = float(raw)
        # Statistics round to micrometres. Independent support heights and the
        # corresponding lift are each written with six significant figures.
        if not 0 < z <= self.height or abs(z - self.layers[layer - 1]) > 0.000501:
            raise ValueError("Layer height differs from statistics")
        self.park_z = float(f"{z + 3:.6g}")

    def check_role(self, role: bytes) -> None:
        if role not in self.support_tools or not any(self.support_tools.values()):
            return
        selected = self.support_tools[role]
        if self.active is None or (selected and selected != self.active + 1):
            raise ValueError("Support used an unexpected filament")
        self.printed_support.add(self.active)

    def check_layer(self) -> None:
        self.park_z = None
        if (
            self.change is not None
            or self.initial is not None
            or self.active is None
            or self.unloading
        ):
            raise ValueError("Incomplete filament change at a layer boundary")

    def finish(self) -> None:
        if (
            not self.ended
            or self.change is not None
            or self.changed != self.expected
            or self.reported_support != self.printed_support
            or any(
                not math.isclose(observed, reported, abs_tol=0.001, rel_tol=1e-6)
                for observed, reported in zip(self.flushed, self.reported, strict=True)
            )
        ):
            raise ValueError(
                "G-code filament changes disagree with material statistics"
            )
