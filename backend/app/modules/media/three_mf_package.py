"""A 3MF package's structure read without parsing XML: limits, root, tags.

Admission (``three_mf_bounds``) bounds a package before any worker exists, and
the worker (``three_mf_native``) decides whether lib3mf may read it. The claim
is only safe when both reach the same verdict, so both read the package
through these rules: the XML reader's archive envelope, its choice of root
part, and the model element's semantics.

Anything these rules cannot resolve with certainty raises :class:`Ambiguous`;
each caller then takes its conservative path.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import stat
import struct
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from app.modules.media.native_entry import NativeEntry

_MESH_WINDOW = NativeEntry("MeshWindows", "MESH_WINDOW_ABI", 4)

CORE_NS = b"http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
PRODUCTION_NS = b"http://schemas.microsoft.com/3dmanufacturing/production/2015/06"
MODEL_RELATIONSHIP = b"http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"
# Millimetres per model unit, as the XML reader scales them.
UNITS = {
    b"micron": 0.001,
    b"millimeter": 1.0,
    b"centimeter": 10.0,
    b"inch": 25.4,
    b"foot": 304.8,
    b"meter": 1000.0,
}
# The XML reader's own archive envelope; beyond it the reader refuses.
MAX_ENTRIES = 4096
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
MAX_COMPRESSION_RATIO = 200
MAX_RELATIONSHIP_BYTES = 1024 * 1024
MODEL_SETTINGS = "Metadata/model_settings.config"
PROJECT_SETTINGS = "Metadata/project_settings.config"
CONTENT_TYPES = "[Content_Types].xml"
PACKAGE_RELATIONSHIPS = "_rels/.rels"
# Structural start tags never contain "<", so a part is split at its last "<"
# and every complete tag lands in one window. A tag longer than the carry is
# not something a producer writes.
_CHUNK_BYTES = 1024 * 1024
_MAX_CARRY_BYTES = 64 * 1024
_ATTRIBUTE = re.compile(
    rb"""\s(?:([A-Za-z_][\w.-]*):)?([A-Za-z_][\w.-]*)\s*=\s*(?:"([^"]*)"|'([^']*)')"""
)
_RELATIONSHIP = re.compile(rb"<(?:[A-Za-z_][\w.-]*:)?Relationship(?=[\s/>])([^>]*)>")

Attributes = dict[tuple[bytes | None, bytes], bytes]


@dataclass(frozen=True)
class NoProjectMetadata:
    """The directory proves both the layout and profile inputs absent."""


def missing_project_metadata(
    names: dict[str, zipfile.ZipInfo], entries: int
) -> NoProjectMetadata | None:
    # Layout accepts some directories the profile must reject. A shared
    # negative result is valid only inside both readers' envelopes.
    if entries > MAX_ENTRIES or MODEL_SETTINGS in names or PROJECT_SETTINGS in names:
        return None
    folded = {name.casefold() for name in names}
    if len(folded) != entries or not folded.isdisjoint(
        (MODEL_SETTINGS.casefold(), PROJECT_SETTINGS.casefold())
    ):
        return None
    return NoProjectMetadata()


class Ambiguous(Exception):
    """The package's structure cannot be read with certainty."""


@dataclass(frozen=True)
class ModelElement:
    """What one part's ``<model>`` start tag declares.

    ``plain`` holds when the part is core 3MF in a known unit and requires no
    extension beyond production: the semantics lib3mf and the XML reader share.
    """

    production_prefixes: frozenset[bytes]
    unit: bytes
    plain: bool


def attributes(raw: bytes) -> Attributes:
    values: Attributes = {}
    for match in _ATTRIBUTE.finditer(raw):
        key = (match.group(1), match.group(2))
        if key in values:
            raise Ambiguous("duplicate attribute")
        values[key] = match.group(3) if match.group(3) is not None else match.group(4)
    return values


def model_element(prefix: bytes | None, attrs: Attributes) -> ModelElement:
    namespaces = {
        name: value
        for (attr_prefix, name), value in attrs.items()
        if attr_prefix == b"xmlns"
    }
    own = namespaces.get(prefix) if prefix else attrs.get((None, b"xmlns"))
    unit = attrs.get((None, b"unit"), b"millimeter")
    required = attrs.get((None, b"requiredextensions"), b"").split()
    return ModelElement(
        production_prefixes=frozenset(
            name for name, value in namespaces.items() if value == PRODUCTION_NS
        ),
        unit=unit,
        plain=own == CORE_NS
        and unit in UNITS
        and all(namespaces.get(name) in {CORE_NS, PRODUCTION_NS} for name in required),
    )


def declares_dtd(window: bytes) -> bool:
    return b"<!DOCTYPE" in window or b"<!ENTITY" in window


def model_parts(
    archive: zipfile.ZipFile, *, max_model_bytes: int
) -> tuple[dict[str, zipfile.ZipInfo], list[str]]:
    """Entries by name and the sorted ``.model`` parts, inside the envelope."""
    entries = archive.infolist()
    names = {entry.filename: entry for entry in entries}
    if (
        len(entries) > MAX_ENTRIES
        or len(names) != len(entries)
        or sum(entry.file_size for entry in entries) > MAX_ARCHIVE_BYTES
    ):
        raise Ambiguous("archive limits")
    models = sorted(name for name in names if name.lower().endswith(".model"))
    if (
        not models
        or sum(names[name].file_size for name in models) > max_model_bytes
        or any(
            names[name].file_size
            > max(names[name].compress_size, 1) * MAX_COMPRESSION_RATIO
            for name in models
        )
    ):
        raise Ambiguous("model limits")
    return names, models


_DIRECTORY_ENTRY = struct.Struct("<IIQQQHH")


def directory_digest(archive: zipfile.ZipFile) -> str:
    """A SHA-256 over every central directory entry, in directory order.

    Each entry contributes its name, CRC, sizes, codec, flags and offset.
    This checks changes at ZIP checksum precision, not the full part bytes.
    """
    digest = hashlib.sha256()
    for info in archive.infolist():
        name = info.filename.encode("utf-8", "surrogatepass")
        try:
            entry = _DIRECTORY_ENTRY.pack(
                len(name),
                info.CRC,
                info.file_size,
                info.compress_size,
                info.header_offset,
                info.compress_type,
                info.flag_bits,
            )
        except struct.error as exc:
            # ZipFile adjusts offsets for prefixed archives. A malformed
            # directory can leave an entry outside the ZIP64 offset range.
            raise zipfile.BadZipFile("invalid 3MF directory entry") from exc
        digest.update(entry)
        digest.update(name)
    return digest.hexdigest()


def object_id(value: bytes | None) -> int:
    if value is None or not value.isdigit() or not 1 <= int(value) <= 2**31 - 1:
        raise Ambiguous("object id")
    return int(value)


def referenced_part(
    part: str, attrs: Attributes, production_prefixes: frozenset[bytes]
) -> str:
    """The part an item or component of *part* takes its object from.

    The reader follows only the production namespace's path; any other
    ``path`` attribute leaves the reference inside its own part.
    """
    paths = [
        value
        for (prefix, name), value in attrs.items()
        if name == b"path" and prefix in production_prefixes
    ]
    if not paths:
        return part
    (path,) = paths
    target = path.decode("utf-8", "strict").lstrip("/")
    if "\\" in target or ".." in PurePosixPath(target).parts:
        raise Ambiguous("unsafe path")
    return target


def is_opc(names: dict[str, zipfile.ZipInfo]) -> bool:
    """Whether the archive declares content types and package relationships.

    Every producer writes both; lib3mf refuses a package without them, while
    the XML reader falls back to the conventional root part.
    """
    return CONTENT_TYPES in names and PACKAGE_RELATIONSHIPS in names


def root_part(
    archive: zipfile.ZipFile, names: dict[str, zipfile.ZipInfo], models: list[str]
) -> str:
    """The part the XML reader treats as the package root."""
    relationship = names.get(PACKAGE_RELATIONSHIPS)
    if relationship is None:
        return next(
            (name for name in models if name.lower() == "3d/3dmodel.model"), models[0]
        )
    if relationship.file_size > MAX_RELATIONSHIP_BYTES:
        raise Ambiguous("relationship size")
    targets = []
    for match in _RELATIONSHIP.finditer(archive.read(relationship)):
        attrs = attributes(match.group(1))
        if attrs.get((None, b"Type")) == MODEL_RELATIONSHIP:
            if attrs.get((None, b"TargetMode"), b"Internal") != b"Internal":
                raise Ambiguous("external root")
            target = attrs.get((None, b"Target"))
            if target is None:
                raise Ambiguous("relationship without a target")
            targets.append(target.decode("utf-8", "strict"))
    if len(targets) != 1:
        raise Ambiguous("root relationship")
    (target,) = targets
    if "\\" in target or ":" in target or ".." in PurePosixPath(target).parts:
        raise Ambiguous("unsafe root")
    if target.lstrip("/") not in models:
        raise Ambiguous("root relationship")
    return target.lstrip("/")


def linked_parts(
    archive: zipfile.ZipFile, names: dict[str, zipfile.ZipInfo], part: str
) -> frozenset[str]:
    """Model parts *part* declares in its own relationships.

    lib3mf loads only the parts the root part links this way; the XML reader
    follows a production path to any part in the archive.
    """
    directory, _, base = part.rpartition("/")
    relationship = names.get(
        f"{directory}/_rels/{base}.rels" if directory else f"_rels/{base}.rels"
    )
    if relationship is None:
        return frozenset()
    if relationship.file_size > MAX_RELATIONSHIP_BYTES:
        raise Ambiguous("relationship size")
    targets = set()
    for match in _RELATIONSHIP.finditer(archive.read(relationship)):
        attrs = attributes(match.group(1))
        target = attrs.get((None, b"Target"))
        if attrs.get((None, b"Type")) == MODEL_RELATIONSHIP and target is not None:
            targets.add(target.decode("utf-8", "strict").lstrip("/"))
    return frozenset(targets)


# Fixed fields needed to locate the first compressed byte. ZIP64 sizes and
# data descriptors belong to the directory already read by ZipFile.
_LOCAL_HEADER = struct.Struct("<4s2xHH16xHH")
_PACKED_BLOCK = 64 * 1024


def _deflated_span(
    archive: zipfile.ZipFile, info: zipfile.ZipInfo
) -> tuple[int, int] | None:
    """Locate a regular file member only after ZipFile.open has validated it."""
    source = archive.fp
    if (
        info.compress_type != zipfile.ZIP_DEFLATED
        or info.flag_bits & ~0x080E
        or not 0 < info.file_size <= MAX_ARCHIVE_BYTES
        or not 0 < info.compress_size <= MAX_ARCHIVE_BYTES
        or type(archive) is not zipfile.ZipFile
        or archive.mode != "r"
        or not isinstance(source, io.BufferedReader)
        or type(source.raw) is not io.FileIO
        or not hasattr(os, "pread")
    ):
        return None
    # Positional reads pin the same file and leave the ZIP cursor untouched.
    # Require the local header and zipfile's cursor to agree on the start.
    fd = source.raw.fileno()
    file = os.fstat(fd)
    if not stat.S_ISREG(file.st_mode):
        return None
    header = os.pread(fd, _LOCAL_HEADER.size, info.header_offset)
    if len(header) != _LOCAL_HEADER.size:
        raise Ambiguous("incomplete part header")
    magic, flags, method, name, extra = _LOCAL_HEADER.unpack(header)
    start = info.header_offset + _LOCAL_HEADER.size + name + extra
    if (
        magic != b"PK\x03\x04"
        or flags != info.flag_bits
        or method != info.compress_type
        or start != source.tell()
        or start + info.compress_size > file.st_size
    ):
        raise Ambiguous("inconsistent part header")
    return fd, start


def _deflated_windows(
    reader: Any,
    span: tuple[int, int],
    info: zipfile.ZipInfo,
    size: int,
    checkpoint: Callable[[], None] | None,
) -> Iterator[bytes | int]:
    fd, start = span
    remaining = info.compress_size
    block = b""
    offset = 0
    for _ in range(0, info.file_size, size):
        while True:
            if offset == len(block) and remaining:
                block = os.pread(fd, min(_PACKED_BLOCK, remaining), start)
                if not block:
                    raise Ambiguous("incomplete part")
                start += len(block)
                remaining -= len(block)
                offset = 0
            try:
                offset, result = reader.push(block, offset)
            except ValueError as exc:
                raise Ambiguous("invalid deflated part") from exc
            # Bound work between checks on both sides of the decoder, even
            # for a long sequence of compressed blocks with little output.
            if checkpoint is not None:
                checkpoint()
            if result is not None:
                item, pending = result
                yield item
                if pending > _MAX_CARRY_BYTES:
                    raise Ambiguous("unterminated tag")
                break
    if checkpoint is not None:
        checkpoint()
    yield reader.finish()


def markup_windows(
    archive: zipfile.ZipFile, info: zipfile.ZipInfo, *, whole: bool = True
) -> Iterator[bytes]:
    """Windows that might contain structural tags or declarations."""
    for window in windows(archive, info, markup_only=True):
        if isinstance(window, bytes) and window:
            yield window
        # A partial probe stops at the first *physical* window even when
        # it was all mesh. A later model must not become the opening model.
        if not whole:
            break


def text_windows(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> Iterator[bytes]:
    """The whole part as text, vertices included, cut only between tags."""
    for window in windows(archive, info, native=False):
        if isinstance(window, bytes):
            yield window


def windows(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    checkpoint: Callable[[], None] | None = None,
    chunk_bytes: int | None = None,
    markup_only: bool = False,
    native: bool = True,
) -> Iterator[bytes | int]:
    """Yield one result per physical window.

    Admission counts triangle words, including malformed text. Scene and
    plate readers only need markup and can discard mesh runs before copying
    the remaining tags into Python. Either mode may return a full raw window.
    ``native=False`` always does, for a caller that needs the coordinates.

    ``checkpoint`` runs before each window. A caller may stop early; one that
    reads to the end has had the whole part, or :class:`Ambiguous` is raised.
    """
    module = _MESH_WINDOW.module() if native else None
    carry = b""
    total = 0
    size = _CHUNK_BYTES if chunk_bytes is None else chunk_bytes
    with archive.open(info) as stream:
        if module is not None and type(stream) is zipfile.ZipExtFile:
            span = _deflated_span(archive, info)
            if span is not None:
                reader = module.DeflatedMeshWindows(
                    info.compress_size, info.file_size, info.CRC, size, markup_only
                )
                yield from _deflated_windows(reader, span, info, size, checkpoint)
                return

        mesh_reader = (
            module.MeshWindows(markup_only=markup_only) if module is not None else None
        )
        # Admission streams the entire part, so short reads need no buffer to
        # join them. The native reader still probes one full opening window.
        read = (
            stream.read1
            if chunk_bytes is not None
            and info.compress_type == zipfile.ZIP_DEFLATED
            and isinstance(stream, zipfile.ZipExtFile)
            else stream.read
        )
        while chunk := read(size):
            total += len(chunk)
            if checkpoint is not None:
                checkpoint()
            if mesh_reader is not None:
                item, pending = mesh_reader.push(chunk)
                yield item
            else:
                window = carry + chunk
                cut = window.rfind(b"<")
                if cut == -1:
                    cut = len(window)
                yield window[:cut]
                carry = window[cut:]
                pending = len(carry)
            if pending > _MAX_CARRY_BYTES:
                raise Ambiguous("unterminated tag")
    if checkpoint is not None:
        checkpoint()
    yield mesh_reader.finish() if mesh_reader is not None else carry
    if total != info.file_size:
        raise Ambiguous("incomplete part")
