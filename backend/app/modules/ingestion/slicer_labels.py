"""Read which source file a sliced file says it came from.

OrcaSlicer, PrusaSlicer and SuperSlicer label objects in comments, PrusaSlicer
also in one JSON line, Cura in ``;MESH:`` comments, and firmware labels use
``M486``. ``docs/slicers.md`` names the slicer setting behind each of them.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from printstash_core.gcode.bgcode import read_metadata_text
from pydantic import ValidationError

from app.modules.ingestion import orca
from app.modules.media.sliced_gcode import is_sliced_filename
from app.modules.media.sliced_plate_identity import read_sliced_object_names
from app.modules.media.three_mf_preview import (
    EmbeddedGcodeError,
    iter_plate_gcode,
    list_embedded_gcode_plates,
)
from app.schemas.orca import (
    OrcaNativeContext,
    OrcaObjectLabel,
    OrcaPrinterContext,
    OrcaPrintStatsContext,
    OrcaProcessContext,
    OrcaSlicerContext,
    OrcaSourceContext,
)

_SOURCE_SUFFIXES = (".stl", ".3mf", ".obj", ".step", ".stp", ".dxf")
_MAX_LABEL_BYTES = 4 * 1024 * 1024
_MAX_LABELS = 512

_LABEL_LINE = re.compile(
    rb"\n("
    rb";[ \t]*printing object [^\r\n]+"
    rb"|;[ \t]*objects_info[ \t]*=[^\r\n]+"
    rb"|;[ \t]*printstash:[^\r\n]+"
    rb"|;MESH:[^\r\n]+"
    rb"|M486 (?:S\d+ )?A[^\r\n]+"
    rb")"
)
_COMMENT_LABEL = re.compile(r"^;\s*printing object\s+(.+)$")
_OBJECTS_INFO = re.compile(r"^;\s*objects_info\s*=\s*(\{.*\})\s*$")
_MARKER = re.compile(r"^;\s*printstash:([a-z_]+)\s*=\s*(.*?)\s*$")
_MESH = re.compile(r"^;MESH:(.+)$")
_FIRMWARE_LABEL = re.compile(r'^M486 (?:S\d+ )?A"?(.+?)"?\s*$')

_NUMBERED = re.compile(r"^(.+?)\s+id:(\S+)\s+copy\s+(\d+)\s*$")
_SANITIZED = re.compile(r"^(.+)_id_(\d+)_copy_(\d+)$")
_INSTANCE = re.compile(r"^(.+) \(Instance (\d+)\)$")
_CURA_COPY = re.compile(r"^(.+)\((\d+)\)$")

_SOURCE_MARKERS = ("source_filename", "input_filename")
_COUNT_MARKERS = ("object_count", "num_objects")


class SourceLabelScanner:
    """Keep the distinct label lines of G-code text as its bytes stream past."""

    def __init__(self) -> None:
        self._partial = b""
        self._inside_long_line = False
        self._lines: dict[bytes, None] = {}
        self._kept_bytes = 0
        self._overflowed = False

    def update(self, data: bytes, /) -> None:
        if self._overflowed:
            return
        if self._inside_long_line:
            line_end = data.find(b"\n")
            if line_end < 0:
                return
            data = data[line_end + 1 :]
            self._inside_long_line = False
        text = self._partial + data
        complete = text.rfind(b"\n") + 1
        self._keep_labels(text[:complete])
        self._partial = text[complete:]
        if len(self._partial) > _MAX_LABEL_BYTES:
            self._partial = b""
            self._inside_long_line = True

    def _keep_labels(self, text: bytes) -> None:
        for match in _LABEL_LINE.finditer(b"\n" + text):
            line = match.group(1)
            if line in self._lines:
                continue
            self._kept_bytes += len(line)
            if self._kept_bytes > _MAX_LABEL_BYTES:
                self._overflowed = True
                self._lines.clear()
                return
            self._lines[line] = None

    def lines(self) -> list[str]:
        """The labels in file order; none when there were too many to trust."""
        self._keep_labels(self._partial)
        self._partial = b""
        return [line.decode("utf-8", errors="replace") for line in self._lines]


@dataclass(frozen=True)
class _Label:
    name: str
    object_id: str
    copy: int


def _label(raw: str) -> _Label:
    text = raw.strip()
    if match := _NUMBERED.match(text) or _SANITIZED.match(text):
        name, object_id, copy = match.groups()
        return _Label(name, object_id, int(copy))
    if match := _INSTANCE.match(text):
        return _Label(match.group(1), match.group(1), int(match.group(2)))
    copied = _CURA_COPY.match(text)
    if copied and copied.group(1).lower().endswith(_SOURCE_SUFFIXES):
        return _Label(copied.group(1), copied.group(1), int(copied.group(2)))
    return _Label(text, text, 0)


def _objects_info(line: str) -> list[_Label]:
    match = _OBJECTS_INFO.match(line)
    if match is None:
        return []
    try:
        objects = json.loads(match.group(1)).get("objects")
    except json.JSONDecodeError, RecursionError, AttributeError:
        return []
    if not isinstance(objects, list):
        return []
    return [
        _label(item["name"])
        for item in objects
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    ]


def _matching(pattern: re.Pattern[str], lines: Sequence[str]) -> list[_Label]:
    return [_label(match.group(1)) for line in lines if (match := pattern.match(line))]


def _labels(lines: Sequence[str]) -> list[_Label]:
    return (
        _matching(_COMMENT_LABEL, lines)
        or [label for line in lines for label in _objects_info(line)]
        or [
            label
            for label in _matching(_MESH, lines)
            if label.name.upper() != "NONMESH"
        ]
        or _matching(_FIRMWARE_LABEL, lines)
    )


def _source_filename(name: str) -> str | None:
    try:
        filename = orca.normalized_source_filename(name)
    except orca.OrcaContextError:
        return None
    return filename if filename.lower().endswith(_SOURCE_SUFFIXES) else None


def _markers(lines: Sequence[str]) -> dict[str, str]:
    return {
        match.group(1): match.group(2)
        for line in lines
        if (match := _MARKER.match(line)) and not match.group(2).startswith("{")
    }


def _marked(markers: dict[str, str], names: tuple[str, ...]) -> str | None:
    return next((markers[name] for name in names if markers.get(name)), None)


def _context(
    source: OrcaSourceContext,
    classification: Literal["single_object", "multi_object", "unknown"],
    origin: str | None,
) -> OrcaNativeContext:
    return OrcaNativeContext(
        version=1,
        classification=classification,
        source=source,
        slicer=OrcaSlicerContext(),
        printer=OrcaPrinterContext(),
        process=OrcaProcessContext(),
        print_stats=OrcaPrintStatsContext(),
        field_sources={"source.filename": origin} if origin else {},
    )


def native_context(lines: Sequence[str]) -> OrcaNativeContext:
    """Say what the labels prove; labels nobody can read prove nothing."""
    return _described(_labels(lines), _markers(lines))


def _described(found: list[_Label], markers: dict[str, str]) -> OrcaNativeContext:
    labels = list(dict.fromkeys(found))
    marker = _marked(markers, _SOURCE_MARKERS)
    marked_count = _marked(markers, _COUNT_MARKERS)
    counts = [len({label.object_id for label in labels})] if labels else []
    if marked_count is not None and marked_count.isdecimal():
        counts.append(int(marked_count))
    object_count = max(counts, default=None)
    filename = (
        _source_filename(marker)
        if marker
        else _source_filename(labels[0].name)
        if object_count == 1 and labels
        else None
    )
    if object_count == 1 and filename:
        classification = "single_object"
    elif object_count is not None and object_count > 1:
        classification = "multi_object"
    else:
        classification = "unknown"
    try:
        return _context(
            OrcaSourceContext(
                filename=filename,
                basename=Path(filename).stem if filename else None,
                object_count=object_count,
                instance_count=len(labels) or None,
                object_labels=[
                    OrcaObjectLabel(
                        name=label.name,
                        object_id=label.object_id[:64],
                        copy_index=label.copy,
                    )
                    for label in labels
                ]
                if len(labels) <= _MAX_LABELS
                else [],
            ),
            classification,
            None
            if filename is None
            else "gcode_marker"
            if marker
            else "gcode_object_label",
        )
    except ValidationError:
        return _context(OrcaSourceContext(), "unknown", None)


def _plate_lines(path: Path, plate_index: int | None) -> list[str]:
    plates = list_embedded_gcode_plates(path)
    if plate_index is None and len(plates) != 1:
        return []
    scanner = SourceLabelScanner()
    for chunk in iter_plate_gcode(path, plate_index or plates[0]):
        scanner.update(chunk)
    return scanner.lines()


def _container_context(path: Path, plate_index: int | None) -> OrcaNativeContext:
    """Prefer the archive's own object list; its toolpath can be very large.

    A list written for non-Bambu printers replaces spaces and symbols, so only
    the toolpath still holds those names as the source file spells them.
    """
    try:
        names = read_sliced_object_names(path, plate_index)
        if not names or any(_SANITIZED.match(name) for name in names):
            if lines := _plate_lines(path, plate_index):
                return native_context(lines)
    except EmbeddedGcodeError, FileNotFoundError:
        return native_context([])
    return _described([_label(name) for name in names], {})


def staged_context(
    staged: Path,
    original_filename: str,
    scanner: SourceLabelScanner,
    plate_index: int | None,
) -> OrcaNativeContext:
    lowered = original_filename.lower()
    if is_sliced_filename(lowered):
        return _container_context(staged, plate_index)
    if lowered.endswith(".bgcode"):
        return native_context((read_metadata_text(staged) or "").splitlines())
    return native_context(scanner.lines())
