"""Match the operator-approved startup motion in order, without running templates."""

import re
from collections.abc import Iterator

from .profiles import Profile, bed_temperature_keys

_MOTION = frozenset(
    b"G0 G1 G2 G3 G28 G29 G29.1 G29.2 G380 G90 G91 G92 M83 M290 PRINT_START".split()
)
_SURFACE = re.compile(rb'\{if curr_bed_type=="([^"]+)"\}')
_OFFSET = re.compile(rb"G29\.1 Z\{([+-]?\d+(?:\.\d+)?)\}")
_RETRACT = re.compile(rb"E\{(-?)retraction_length\[initial_no_support_extruder\]\}")
_REGION = (rb"(-?\d{1,6}(?:\.\d{1,10})?)",) * 4
_PROBE = re.compile(rb"G29 A X%s Y%s I%s J%s" % _REGION)
_START = re.compile(
    rb"PRINT_START EXTRUDER=(\d{1,3}) BED=(\d{1,3}) MATERIAL=(PLA|PETG)"
    rb"(?: MESH_MIN=%s,%s MESH_MAX=%s,%s PROBE_COUNT=[1-9]\d?,[1-9]\d? ALGORITHM=(?:bicubic|lagrange))?"
    % _REGION
)


def _retraction(profile: Profile) -> bytes:
    value = profile.filament.get("filament_retraction_length")
    if not value or value[0] == "nil":
        value = profile.machine.get("retraction_length")
    if not isinstance(value, list) or not value or not 0 <= float(value[0]) <= 20:
        raise ValueError("Unsupported startup retraction length")
    return format(float(value[0]), "g").encode()


def _approved_motion(profile: Profile) -> Iterator[bytes]:
    template = profile.machine.get("machine_start_gcode", "")
    if not isinstance(template, str) or "\0" in template:
        raise ValueError("Invalid machine startup script")
    surface = profile.process.get("curr_bed_type", "Cool Plate")
    skip = False
    for raw in template.encode().splitlines():
        line = raw.partition(b";")[0].strip()
        if match := _SURFACE.fullmatch(line):
            skip = match[1] != surface.encode()
        elif line == b"{endif}":
            skip = False
        if skip or not line or line.split(None, 1)[0] not in _MOTION:
            continue
        if match := _OFFSET.fullmatch(line):
            line = b"G29.1 Z" + format(float(match[1]), "g").encode()
        if _RETRACT.search(line):
            length = _retraction(profile)
            line = _RETRACT.sub(rb"E\g<1>" + length, line)
        line = re.sub(rb"\sF\{[^{}]*\}$", b" F", line)
        yield b" ".join(line.split())


class Startup:
    def __init__(self, profile: Profile):
        self._profile = profile
        self._motions = _approved_motion(profile)
        self._next = next(self._motions, None)

    def _inside(self, left: float, front: float, right: float, back: float) -> bool:
        bed = self._profile.bed.bounds
        return (
            bed.left <= left < right <= bed.right
            and bed.front <= front < back <= bed.back
        )

    def _matches(self, expected: bytes, command: bytes) -> bool:
        if expected.startswith(b"G29 A X{"):
            probe = _PROBE.fullmatch(command)
            if not probe:
                return False
            x, y, width, depth = map(float, probe.groups())
            return self._inside(x, y, x + width, y + depth)
        if expected.startswith(b"PRINT_START "):
            start = _START.fullmatch(command)
            if not start or (b"MESH_MIN=" in expected) != (start[4] is not None):
                return False
            filament = self._profile.filament
            _, bed_key = bed_temperature_keys(self._profile.process)
            if (
                float(start[1])
                != float(filament["nozzle_temperature_initial_layer"][0])
                or float(start[2]) != float(filament[bed_key][0])
                or start[3] != filament["filament_type"][0].encode()
            ):
                return False
            return start[4] is None or self._inside(*map(float, start.groups()[3:]))
        if expected.endswith(b" F"):
            command = re.sub(rb" F[.0-9]+$", b" F", command)
        return command == expected

    def accepts(self, op: bytes, command: bytes) -> bool:
        expected = self._next
        if expected is None or op not in _MOTION:
            return False
        if not self._matches(expected, b" ".join(command.split())):
            raise ValueError("Startup motion differs from the approved machine")
        self._next = next(self._motions, None)
        return True

    def finish(self) -> None:
        if self._next is not None:
            raise ValueError("Incomplete approved startup motion")
