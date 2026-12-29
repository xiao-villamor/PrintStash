"""How much of each filament a toolpath has fed by the end of a layer.

A stopped print used only part of what its slicer planned. The planned grams
include purges and supports, so they are scaled by the filament the toolpath
feeds, instead of being computed again from its length.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator

_MAX_LINE_BYTES = 64 * 1024
_MAX_TOOL = 63
_EXTRUSION = re.compile(rb"^G([0-3])\s[^;]*?E([-+]?(?:\d+\.?\d*|\.\d+))")
_RESET = re.compile(rb"^G92\s[^;]*?E([-+]?(?:\d+\.?\d*|\.\d+))")
_TOOL = re.compile(rb"^T(\d{1,5})(?:\s|;|$)")
_LAYER_NUMBER = re.compile(rb"^; layer num/total_layer_count: (\d+)/")
_LAYER_CHANGE = re.compile(rb"^; ?(?:LAYER_CHANGE|CHANGE_LAYER)\s*$")


def _lines(chunks: Iterable[bytes]) -> Iterator[bytes]:
    held = b""
    for chunk in chunks:
        *whole, held = (held + chunk).split(b"\n")
        if len(held) > _MAX_LINE_BYTES:
            raise ValueError("gcode_line_too_long")
        yield from whole
    if held:
        yield held


def shares_fed_by_layer(
    chunks: Iterable[bytes], stopped_layer: int
) -> dict[int, float]:
    """The part of each tool's filament fed once ``stopped_layer`` is complete.

    Layers count from one, as the printer reports them. The result has only the
    tools that feed filament. It is empty when the toolpath has no layer marks
    or never reaches that layer, because then the layer says nothing.
    """
    fed: defaultdict[int, float] = defaultdict(float)
    at_stop: dict[int, float] | None = None
    layer = tool = 0
    position = 0.0
    absolute = True
    for line in _lines(chunks):
        if move := _EXTRUSION.match(line):
            target = float(move[2])
            fed[tool] += target - position if absolute else target
            if absolute:
                position = target
            continue
        if line.startswith(b"M82"):
            absolute = True
        elif line.startswith(b"M83"):
            absolute = False
        elif reset := _RESET.match(line):
            position = float(reset[1])
        elif change := _TOOL.match(line):
            chosen = int(change[1])
            tool = chosen if chosen <= _MAX_TOOL else tool
        elif numbered := _LAYER_NUMBER.match(line):
            layer = int(numbered[1])
        elif _LAYER_CHANGE.match(line):
            layer += 1
        else:
            continue
        if layer > stopped_layer and at_stop is None:
            at_stop = dict(fed)
    if layer < stopped_layer or layer == 0:
        return {}
    stop = fed if at_stop is None else at_stop
    return {
        index: min(max(stop.get(index, 0.0) / total, 0.0), 1.0)
        for index, total in fed.items()
        if total > 0
    }
