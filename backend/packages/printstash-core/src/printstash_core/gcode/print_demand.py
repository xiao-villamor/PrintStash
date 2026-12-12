"""Conservative single-roll demand from a complete plain G-code source.

A slicer's per-filament declaration supplies the estimate. The command scan
can disqualify that evidence, but cannot obtain grams or interpret a printer's
custom macros. In particular START_PRINT and PRINT_END have installation-
specific bodies, even when a slicer emits them by default.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import BinaryIO

MAX_SOURCE_BYTES = 512 * 1024 * 1024
_MAX_LINE_BYTES = 64 * 1024
_CHECKPOINT_BYTES = 1024 * 1024

_GRAMS = re.compile(rb"[0-9]{1,12}(?:\.[0-9]{1,12})?")
_WEIGHT = re.compile(
    rb"(?:(total)[ \t]+)?filament[ \t]+(used|weight)[ \t]*\[[ \t]*g[ \t]*\]"
    rb"[ \t]*[:=][ \t]*(.*)"
)
_USED_SLOTS = re.compile(rb"filament[ \t]*:[ \t]*(.*)")
_MATERIAL = re.compile(rb"filament(?:_|[ \t]+)type[ \t]*[:=][ \t]*(.*)")
_COMMAND = re.compile(rb"([GM][0-9]{1,4}(?:\.[0-9]{1,2})?|T[0-9]{1,3})(.*)")
_NUMBER = rb"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
# Exclude G, M and T from ordinary parameters. A second command of those
# families must not slip through as an argument to a movement or other command.
_PARAMETERS = re.compile(rb"(?:[ \t]*[A-FH-LN-SU-Z](?:" + _NUMBER + rb")?)*[ \t]*")
_HEATER_PARAMETERS = re.compile(rb"(?:[ \t]*[BRST](?:" + _NUMBER + rb")?)*[ \t]*")
_SHAPING_PARAMETERS = re.compile(rb"(?:[ \t]*[DFPSTXYZ](?:" + _NUMBER + rb")?)*[ \t]*")
_FIRMWARE_VERSION = rb"[0-9]+(?:\.[0-9]+){1,2}(?:[-+][A-Z0-9._-]+)?"
_FIRMWARE_CHECK = re.compile(rb"[ \t]+U" + _FIRMWARE_VERSION)
_PRUSA_CHECK_PARAMETERS = re.compile(
    rb"(?:[ \t]*[AFPQ][ \t]*(?:"
    + _FIRMWARE_VERSION
    + rb"|"
    + _NUMBER
    + rb'|"[A-Z0-9 ._-]+")?)*[ \t]*'
)
_VELOCITY_LIMIT = re.compile(
    rb"SET_VELOCITY_LIMIT(?:[ \t]+(?:VELOCITY|ACCEL|ACCEL_TO_DECEL|"
    rb"MINIMUM_CRUISE_RATIO|SQUARE_CORNER_VELOCITY)=" + _NUMBER + rb")+"
)

_MOVEMENT = frozenset({b"G0", b"G1", b"G2", b"G3", b"G5"})
_RETRACTION = frozenset({b"G10", b"G11"})
_HEATERS = frozenset({b"M104", b"M109", b"M140", b"M190"})
_STANDARD = _MOVEMENT | frozenset(
    b"""
    G4 G17 G18 G19 G20 G21 G28 G29 G80 G90 G91 G92
    M17 M18 M73 M82 M83 M84 M105 M106 M107 M114 M300 M400 M420
    M201 M203 M204 M205 M207 M208 M220 M221 M486 M555 M566 M572 M900
    """.split()
)
_PRUSA_CHECKS = frozenset(
    {b"M862.1", b"M862.2", b"M862.3", b"M862.4", b"M862.5", b"M862.6"}
)


@dataclass(frozen=True)
class PrintDemand:
    grams: Decimal
    tool_index: int | None


def positive_grams(text: str) -> Decimal | None:
    """Parse the bounded exact scalar stored in a source publication."""
    if len(text) > 25 or not text.isascii():
        return None
    return _parse_grams(text.encode("ascii"))


def _parse_grams(value: bytes) -> Decimal | None:
    if _GRAMS.fullmatch(value) is None:
        return None
    grams = Decimal(value.decode("ascii"))
    return grams if grams > 0 else None


def _standard_command(command: bytes, arguments: bytes) -> bool:
    if command in _STANDARD:
        return _PARAMETERS.fullmatch(arguments) is not None
    if command in _RETRACTION:
        return not arguments
    if command in _HEATERS:
        return _HEATER_PARAMETERS.fullmatch(arguments) is not None
    if command == b"M593":
        # Prusa uses T for the shaper type in this command.
        return _SHAPING_PARAMETERS.fullmatch(arguments) is not None
    if command == b"M115":
        return not arguments or _FIRMWARE_CHECK.fullmatch(arguments) is not None
    if command in _PRUSA_CHECKS:
        return _PRUSA_CHECK_PARAMETERS.fullmatch(arguments) is not None
    if command in {b"M117", b"M118"}:
        # These firmware commands consume a message through end-of-line.
        return not arguments or arguments.startswith((b" ", b"\t"))
    return False


def read_print_demand(
    path: Path,
    *,
    source_sha256: str,
    max_bytes: int = MAX_SOURCE_BYTES,
    checkpoint: Callable[[], None] | None = None,
) -> PrintDemand | None:
    """Return one exact estimate only after inspecting and hashing all bytes."""
    try:
        if path.stat().st_size > max_bytes:
            return None
        with path.open("rb") as stream:
            return _scan(stream, source_sha256, max_bytes, checkpoint)
    except OSError:
        return None


def _scan(
    stream: BinaryIO,
    source_sha256: str,
    max_bytes: int,
    checkpoint: Callable[[], None] | None,
) -> PrintDemand | None:
    digest = sha256()
    remaining = max_bytes
    since_checkpoint = 0
    weight = None
    has_per_filament_weight = False
    tool = None
    used_slot = None
    implicit_extrusion = False
    has_command = False
    while raw := stream.readline(min(remaining, _MAX_LINE_BYTES) + 1):
        if len(raw) > min(remaining, _MAX_LINE_BYTES) or b"\x00" in raw:
            return None
        remaining -= len(raw)
        digest.update(raw)
        if checkpoint is not None:
            since_checkpoint += len(raw)
            if since_checkpoint >= _CHECKPOINT_BYTES:
                checkpoint()
                since_checkpoint = 0

        raw = raw.removesuffix(b"\n").removesuffix(b"\r")
        if b"\r" in raw:
            # A controller may interpret a bare carriage return as a new line.
            return None
        command_text, separator, comment = raw.partition(b";")
        line = command_text.strip(b" \t").upper()
        if line:
            has_command = True
            if match := _COMMAND.fullmatch(line):
                command, arguments = match.groups()
                if command.startswith(b"T"):
                    selected = int(command[1:])
                    if arguments or (tool is not None and tool != selected):
                        return None
                    if implicit_extrusion and selected != 0:
                        return None
                    tool = selected
                    continue
                if _standard_command(command, arguments):
                    if tool is None and (
                        command in _RETRACTION
                        or (command in _MOVEMENT and b"E" in arguments)
                    ):
                        implicit_extrusion = True
                    continue
            elif _VELOCITY_LIMIT.fullmatch(line) is not None:
                continue
            return None

        if not separator:
            continue
        comment = comment.strip(b" \t").lower()
        if match := _WEIGHT.fullmatch(comment):
            total, kind, value = match.groups()
            grams = _parse_grams(value)
            if grams is None or (weight is not None and weight != grams):
                return None
            weight = grams
            has_per_filament_weight |= total is None and kind == b"used"
        elif (match := _USED_SLOTS.fullmatch(comment)) and match[1][:1].isdigit():
            value = match[1]
            if not value.isdigit() or len(value) > 3 or int(value) == 0:
                return None
            slot = int(value) - 1
            if used_slot is not None and used_slot != slot:
                return None
            used_slot = slot
        elif (match := _MATERIAL.fullmatch(comment)) and any(
            delimiter in match[1] for delimiter in (b",", b";")
        ):
            return None

    if (
        not has_command
        or not has_per_filament_weight
        or weight is None
        or digest.hexdigest() != source_sha256
    ):
        return None
    if used_slot is not None and tool is not None and used_slot != tool:
        return None
    return PrintDemand(weight, tool if tool is not None else used_slot)
