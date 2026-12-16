"""Upper bounds on a 3MF package's geometry, computed without parsing its XML.

Native admission needs a claim before the guarded worker reads the package. A
full parse in the supervisor would cost what the worker is about to spend, so
this module streams each ``.model`` part once and only recognizes structure:
``object``, ``component``, ``item`` and ``build`` start tags, plus every
occurrence of the word ``triangle``. That count can only exceed the triangles
an object declares (comments, metadata and the ``triangles`` container also
match), never fall short of it, so a weighted claim built on it never starves
the worker.

Anything this scanner cannot resolve with certainty returns ``None`` and keeps
the whole-pool claim: an unsafe or ambiguous package is the guarded reader's to
refuse, not this estimate's to guess.

The same pass reads a single-part package as the worker's lib3mf preflight
would. When it proves the preflight's answer for the unchanged file, the answer
goes to the worker with the claim (``ThreeMFBounds.preflight``), which then
need not scan the package again. Any doubt, and every package with more than
one model part, leaves the worker to run the preflight itself.
"""

from __future__ import annotations

import os
import re
import threading
import time
import zipfile
import zlib
from collections import OrderedDict
from dataclasses import dataclass
from io import BufferedReader, FileIO
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from app.modules.media import three_mf_package as package

if TYPE_CHECKING:
    from app.modules.media.three_mf_native import AdmittedPreflight, PreflightPart

MAX_DEPTH = 64
_STRUCTURE = re.compile(
    rb"<(?:([A-Za-z_][\w.-]*):)?(model|object|component|item|build)(?=[\s/>])([^>]*)>"
)
_STRUCTURAL_WORDS = (b"model", b"object", b"component", b"item", b"build")
_CACHE_ENTRIES = 256
# ZipExtFile reads compressed input in chunks up to the requested output size.
# Smaller reads keep zlib from repeatedly copying a large unconsumed tail.
_SCAN_CHUNK_BYTES = 256 * 1024
# ZipFile reads the entire central directory before exposing its entry list.
# Bound that allocation even if the footer lies about the number of entries.
_MAX_ARCHIVE_READ_BYTES = 2 * 1024 * 1024
_ESTIMATED_COMPRESSION = {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}


@dataclass(frozen=True)
class ThreeMFBounds:
    """Bounds the guarded reader cannot exceed for one package.

    ``reached_model_bytes`` is the uncompressed size of the root part and of
    every part a reachable object lives in: the reader parses exactly those.
    ``placed_faces`` counts triangles once per placement reachable from a build
    item, through components, capped at ``face_cap + 1``.
    ``preflight`` is the worker preflight's answer when this scan proved it.
    """

    reached_model_bytes: int
    placed_faces: int
    lib3mf_readable: bool
    preflight: AdmittedPreflight | None


@dataclass(frozen=True)
class _Semantics:
    """What decides whether lib3mf reads a part exactly as the XML reader would."""

    plain: bool
    unit: bytes
    has_build: bool
    # The worker preflight's reading of the part, if certain.
    preflight: PreflightPart | None


@dataclass
class _Object:
    faces: int
    children: list[tuple[str, int]]


@dataclass(frozen=True)
class _Measurement:
    bounds: ThreeMFBounds
    directory: str

    def matches(self, path: Path) -> bool:
        # A rewrite can preserve size and mtime while both writes fall in the
        # same ctime tick. Compare the bounded ZIP directory (including CRCs)
        # outside the cache lock without inflating any model data.
        try:
            with (
                _AdmissionArchiveStream(FileIO(path)) as stream,
                zipfile.ZipFile(stream) as archive,
            ):
                return package.directory_digest(archive) == self.directory
        except (
            _Unresolvable,
            OSError,
            ValueError,
            EOFError,
            RuntimeError,
            NotImplementedError,
            zipfile.BadZipFile,
        ):
            return False


_CACHE: OrderedDict[tuple[object, ...], _Measurement | None] = OrderedDict()
_CACHE_LOCK = threading.Lock()
_Unresolvable = package.Ambiguous


class _AdmissionArchiveStream(BufferedReader):
    """A seekable ZIP input with a cap on the reads ZipFile requests."""

    def read(self, size: int | None = -1, /) -> bytes:
        if size is None or size < 0:
            data = super().read(_MAX_ARCHIVE_READ_BYTES + 1)
            if len(data) > _MAX_ARCHIVE_READ_BYTES:
                raise _Unresolvable("archive read limit")
            return data
        if size > _MAX_ARCHIVE_READ_BYTES:
            raise _Unresolvable("archive read limit")
        return super().read(size)


def _object_id(value: bytes | None) -> int:
    if value is None or not value.isdigit() or not 1 <= int(value) <= 2**31 - 1:
        raise _Unresolvable("object id")
    return int(value)


def _target(part: str, attrs: package.Attributes, production: frozenset[bytes]) -> str:
    # The reader follows only the production namespace's path; any other
    # "path" attribute leaves the reference inside its own part.
    paths = [
        value
        for (prefix, name), value in attrs.items()
        if name == b"path" and prefix in production
    ]
    if not paths:
        return part
    (path,) = paths
    target = path.decode("utf-8", "strict").lstrip("/")
    if "\\" in target or ".." in PurePosixPath(target).parts:
        raise _Unresolvable("unsafe path")
    return target


class _Budget:
    def __init__(self, wall_seconds: float, cpu_seconds: float) -> None:
        self.deadline = time.monotonic() + wall_seconds
        self.cpu_deadline = time.thread_time() + cpu_seconds

    def check(self) -> None:
        if time.monotonic() >= self.deadline or time.thread_time() >= self.cpu_deadline:
            raise _Unresolvable("preflight budget")


def _scan_part(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    budget: _Budget,
    *,
    read_preflight: bool,
) -> tuple[dict[int, _Object], list[tuple[str, int]], _Semantics]:
    """Objects and build items of one part, read in bounded windows."""
    from app.modules.media import three_mf_native

    name = info.filename
    objects: dict[int, _Object] = {}
    items: list[tuple[str, int]] = []
    model: package.ModelElement | None = None
    dtd = has_build = False
    current: _Object | None = None
    reading = three_mf_native.PartReading() if read_preflight else None

    def read(window: bytes) -> None:
        # The preflight's reading is extra evidence; its doubts never
        # change the bounds this scan computes.
        nonlocal reading
        if reading is None:
            return
        try:
            reading.closed_markup(window)
        except three_mf_native.NativeUnavailable, _Unresolvable:
            reading = None

    def add_faces(stray: int) -> None:
        if stray:
            if current is None:
                raise _Unresolvable("triangles outside an object")
            current.faces += stray

    def scan(window: bytes | int) -> None:
        nonlocal current, model, dtd, has_build
        if isinstance(window, int):
            add_faces(window)
            return
        dtd = dtd or package.declares_dtd(window)
        # Mesh windows hold only vertex and triangle tags. A window without any
        # structural word has no structural match, so counting is all it needs.
        # Without "model" or "item" it holds nothing the preflight reads either.
        if model is not None and not any(word in window for word in _STRUCTURAL_WORDS):
            add_faces(window.count(b"triangle"))
            return
        read(window)
        position = 0
        for match in _STRUCTURE.finditer(window):
            add_faces(window.count(b"triangle", position, match.start()))
            position = match.end()
            prefix, tag, raw = match.group(1), match.group(2), match.group(3)
            attrs = package.attributes(raw)
            if tag == b"model":
                if model is not None:
                    raise _Unresolvable("second model element")
                model = package.model_element(prefix, attrs)
                continue
            if model is None or any(
                attr_prefix == b"xmlns"
                or (attr_prefix is None and attr_name == b"xmlns")
                for attr_prefix, attr_name in attrs
            ):
                raise _Unresolvable("namespace outside the model element")
            if tag == b"build":
                has_build = True
            elif tag == b"object":
                object_id = _object_id(attrs.get((None, b"id")))
                if object_id in objects:
                    raise _Unresolvable("duplicate object")
                current = objects[object_id] = _Object(0, [])
            else:
                reference = (
                    _target(name, attrs, model.production_prefixes),
                    _object_id(attrs.get((None, b"objectid"))),
                )
                if tag == b"item":
                    items.append(reference)
                elif current is None:
                    raise _Unresolvable("component outside an object")
                else:
                    current.children.append(reference)
        add_faces(window.count(b"triangle", position))

    for window in package.windows(
        archive, info, checkpoint=budget.check, chunk_bytes=_SCAN_CHUNK_BYTES
    ):
        scan(window)
    if model is None:
        raise _Unresolvable("part without a model element")
    try:
        preflight = None if reading is None else reading.part()
    except three_mf_native.NativeUnavailable:
        preflight = None
    return (
        objects,
        items,
        _Semantics(
            plain=model.plain and not dtd,
            unit=model.unit,
            has_build=has_build,
            preflight=preflight,
        ),
    )


def bounds(
    path: Path,
    *,
    face_cap: int,
    max_model_bytes: int,
    wall_seconds: float,
    cpu_seconds: float,
) -> ThreeMFBounds | None:
    """Upper bounds for *path*, or ``None`` when they cannot be certain in budget.

    A package's metadata and thumbnail derivatives each ask for a claim; the
    answer for an unchanged file is remembered so its parts are inflated once.
    """
    try:
        stat = path.stat()
    except OSError:
        return None
    key = _key(path, stat, face_cap, max_model_bytes)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if key in _CACHE:
            _CACHE.move_to_end(key)
            if cached is None:
                # An inconclusive scan still makes the conservative claim.
                return None
    if cached is not None and cached.matches(path):
        return cached.bounds
    measured = _bounds(
        path,
        stat,
        face_cap=face_cap,
        max_model_bytes=max_model_bytes,
        wall_seconds=wall_seconds,
        cpu_seconds=cpu_seconds,
    )
    with _CACHE_LOCK:
        _CACHE[key] = measured
        while len(_CACHE) > _CACHE_ENTRIES:
            _CACHE.popitem(last=False)
    return None if measured is None else measured.bounds


def remembered(
    path: Path, *, face_cap: int, max_model_bytes: int
) -> ThreeMFBounds | None:
    """What :func:`bounds` answered for *path* without scanning model parts.

    ``None`` when no answer is remembered for the file in its current state.
    """
    try:
        stat = path.stat()
    except OSError:
        return None
    with _CACHE_LOCK:
        cached = _CACHE.get(_key(path, stat, face_cap, max_model_bytes))
    return cached.bounds if cached is not None and cached.matches(path) else None


def _key(
    path: Path, stat: os.stat_result, face_cap: int, max_model_bytes: int
) -> tuple[object, ...]:
    return (
        str(path),
        stat.st_dev,
        stat.st_ino,
        stat.st_size,
        stat.st_mtime_ns,
        stat.st_ctime_ns,
        face_cap,
        max_model_bytes,
    )


def forget_bounds() -> None:
    """Drop every remembered answer."""
    with _CACHE_LOCK:
        _CACHE.clear()


def _bounds(
    path: Path,
    stat: os.stat_result,
    *,
    face_cap: int,
    max_model_bytes: int,
    wall_seconds: float,
    cpu_seconds: float,
) -> _Measurement | None:
    budget = _Budget(wall_seconds, cpu_seconds)
    try:
        with (
            _AdmissionArchiveStream(FileIO(path)) as stream,
            zipfile.ZipFile(stream) as archive,
        ):
            names, models = package.model_parts(
                archive, max_model_bytes=max_model_bytes
            )
            if any(
                info.compress_type not in _ESTIMATED_COMPRESSION
                for name, info in names.items()
                if name.lower().endswith((".model", ".rels"))
            ):
                # Uncommon codecs can allocate decoder memory from the
                # untrusted stream header. Only the guarded worker opens them.
                return None
            opc = package.is_opc(names)
            root = package.root_part(archive, names, models)
            linked = package.linked_parts(archive, names, root)
            # The worker probes other parts through their first window only.
            # A whole-part scan cannot vouch for that window, so don't collect
            # any additional build-item data for a multi-part package.
            read_preflight = opc and models == [root]
            parts = {
                name: _scan_part(
                    archive, names[name], budget, read_preflight=read_preflight
                )
                for name in models
            }
            directory = package.directory_digest(archive)
    except (
        _Unresolvable,
        OSError,
        ValueError,
        EOFError,
        RuntimeError,
        NotImplementedError,
        zipfile.BadZipFile,
        zlib.error,
    ):
        # Encrypted, truncated or unsupported entries are the reader's to refuse.
        return None

    cap = face_cap + 1
    placed: dict[tuple[str, int], int] = {}

    def faces(key: tuple[str, int], ancestors: tuple[tuple[str, int], ...]) -> int:
        budget.check()
        if key in ancestors or len(ancestors) >= MAX_DEPTH:
            raise _Unresolvable("cyclic or deep component graph")
        if key in placed:
            return placed[key]
        part, object_id = key
        if part not in parts or object_id not in parts[part][0]:
            raise _Unresolvable("missing object")
        obj = parts[part][0][object_id]
        total = obj.faces
        for child in obj.children:
            total = min(cap, total + faces(child, (*ancestors, key)))
        placed[key] = total
        return total

    try:
        total = 0
        for item in parts[root][1]:
            total = min(cap, total + faces(item, ()))
    except _Unresolvable:
        return None
    reached = {root} | {part for part, _ in placed}
    semantics = [parts[name][2] for name in models]
    native = lib3mf_available()
    measured = ThreeMFBounds(
        sum(names[part].file_size for part in reached),
        total,
        # The worker reads through lib3mf only what lib3mf reads with the XML
        # reader's meaning: an OPC package whose reached parts the root links,
        # each with its own build, plain core semantics and one unit. Anything
        # else falls back to the XML reader, which this claim must then cover.
        lib3mf_readable=native
        and opc
        and reached - {root} <= linked
        and all(part.plain and part.has_build for part in semantics)
        and len({part.unit for part in semantics}) == 1,
        preflight=_admitted_preflight(
            path,
            stat,
            parts[root][2],
            directory,
            max_model_bytes=max_model_bytes,
        )
        if native and read_preflight
        else None,
    )
    return _Measurement(measured, directory)


def _admitted_preflight(
    path: Path,
    stat: os.stat_result,
    root: _Semantics,
    directory: str,
    *,
    max_model_bytes: int,
) -> AdmittedPreflight | None:
    """The worker preflight's answer for a single-part package, if certain.

    The preflight reads the root part whole, under the envelope and choice of
    root this scan used. The part must have read as plain core 3MF without a
    document type, from a file that did not change while it was read.
    """
    from app.modules.media import three_mf_native

    answer = root.preflight
    if answer is None or not root.plain:
        return None
    try:
        current = path.stat()
    except OSError:
        return None
    source = three_mf_native.source_identity(stat)
    # The worker protocol accepts nonnegative stat fields. Files with a
    # pre-epoch timestamp can still be bounded and read in the usual way.
    if min(source) < 0 or three_mf_native.source_identity(current) != source:
        return None
    return three_mf_native.AdmittedPreflight(answer, source, directory, max_model_bytes)


def lib3mf_available() -> bool:
    """Whether the worker's lib3mf reader loads on this platform."""
    from app.modules.media import three_mf_native

    return three_mf_native.lib3mf_loaded()
