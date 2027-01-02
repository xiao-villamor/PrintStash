"""Bounded STL blocks with a single binary/ASCII interpretation policy.

Binary sources must contain exactly their declared records, including headers
beginning with ``solid``. ASCII accepts complete facets without ``endsolid``,
ignores blank/comment lines, and rejects content after ``endsolid``. A complete
scan certifies source facets/coordinates through EOF, never closed topology or
enclosed volume. Binary stored normals are ignored because geometric normals
are derived from vertices; ASCII normal tokens retain the finite syntax rule.
"""

from __future__ import annotations

import hashlib
import math
import os
import struct
import time
from dataclasses import dataclass, field
from enum import Enum
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO, Callable, Iterator

from printstash_core.mesh.bounds import coordinate_bounds

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

    from app.modules.media.native_stl import BinaryScan

_BINARY_HEADER_BYTES = 84
_BINARY_RECORD_BYTES = 50
_FLOAT32_MAX = 3.4028234663852886e38


class STLReadFailure(str, Enum):
    INVALID_SOURCE = "invalid_source"
    RESOURCE_LIMIT = "resource_limit"
    SOURCE_CHANGED = "source_changed"


class InvalidSTL(Exception):
    reason = STLReadFailure.INVALID_SOURCE


class STLAttributes(InvalidSTL):
    pass


class STLBudgetExceeded(InvalidSTL):
    reason = STLReadFailure.RESOURCE_LIMIT


class STLSourceChanged(InvalidSTL):
    reason = STLReadFailure.SOURCE_CHANGED


class _FacetState(str, Enum):
    OUTSIDE = "outside"
    FACET = "facet"
    LOOP = "loop"
    END_LOOP = "endloop"
    END_FACET = "endfacet"


class STLFormat(str, Enum):
    BINARY = "binary"
    ASCII = "ascii"


@dataclass(frozen=True)
class STLReadLimits:
    max_triangles: int = 20_000_000
    max_source_bytes: int = 1 << 30
    chunk_triangles: int = 8192
    max_lines: int = 10_000_000
    max_line_bytes: int = 64 * 1024
    deadline: float = field(default_factory=lambda: time.monotonic() + 45)

    def __post_init__(self) -> None:
        for name in (
            "max_triangles",
            "max_source_bytes",
            "chunk_triangles",
            "max_lines",
            "max_line_bytes",
        ):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if self.chunk_triangles > 8192:
            raise ValueError("chunk_triangles exceeds hard cap")
        if not math.isfinite(self.deadline):
            raise ValueError("deadline must be finite")


@dataclass(frozen=True)
class STLSourceSnapshot:
    device: int
    inode: int
    size: int
    mtime_ns: int
    ctime_ns: int

    @classmethod
    def from_stat(cls, stat: os.stat_result) -> STLSourceSnapshot:
        return cls(
            stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
        )


def snapshot_stl(path: Path) -> STLSourceSnapshot:
    return STLSourceSnapshot.from_stat(path.stat())


@dataclass(frozen=True)
class STLMeasurements:
    snapshot: STLSourceSnapshot
    # Size, timestamps and extrema can survive a same-tick rewrite. Compare
    # the ordered float64 coordinates across passes, regardless of chunk size.
    coordinates_sha256: bytes
    triangle_count: int
    scanned_bytes: int
    bounds_min: tuple[float, float, float]
    bounds_max: tuple[float, float, float]


def check_deadline(limits: STLReadLimits) -> None:
    if time.monotonic() >= limits.deadline:
        raise STLBudgetExceeded("deadline")


def _identity(stat: os.stat_result) -> STLSourceSnapshot:
    return STLSourceSnapshot.from_stat(stat)


def binary_stl_info(path: Path) -> tuple[int, int] | None:
    try:
        with path.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            header = stream.read(_BINARY_HEADER_BYTES)
        if len(header) != _BINARY_HEADER_BYTES:
            return None
        count = struct.unpack_from("<I", header, 80)[0]
        if (
            not 0 < count <= 20_000_000
            or size != _BINARY_HEADER_BYTES + count * _BINARY_RECORD_BYTES
        ):
            return None
        return count, size
    except OSError, struct.error:
        return None


def valid_stl_value(value: float) -> bool:
    return math.isfinite(value) and abs(value) <= _FLOAT32_MAX


def parse_stl_float(token: str) -> float:
    try:
        value = float(token)
    except ValueError as exc:
        raise InvalidSTL("invalid number") from exc
    if not valid_stl_value(value):
        raise InvalidSTL("non-finite coordinate")
    return value


def _iter_ascii_facets(
    stream: BinaryIO, limits: STLReadLimits
) -> Iterator[tuple[tuple[float, float, float], ...]]:
    state = _FacetState.OUTSIDE
    vertices: list[tuple[float, float, float]] = []
    lines = 0
    scanned = 0
    saw_facet = False
    ended = False
    while True:
        check_deadline(limits)
        raw = stream.readline(limits.max_line_bytes + 1)
        if not raw:
            break
        scanned += len(raw)
        lines += 1
        if lines > limits.max_lines:
            raise STLBudgetExceeded("line budget")
        if scanned > limits.max_source_bytes:
            raise STLBudgetExceeded("source budget")
        if len(raw) > limits.max_line_bytes:
            raise STLBudgetExceeded("line too long")
        try:
            text = raw.decode("ascii").strip()
        except UnicodeDecodeError as exc:
            raise InvalidSTL("non-ascii input") from exc
        if not text or text.startswith("#") or text.startswith("//"):
            continue
        parts = text.split()
        keyword = parts[0].lower()
        if state is _FacetState.OUTSIDE:
            if ended:
                raise InvalidSTL("content after endsolid")
            if keyword == "solid":
                continue
            if keyword == "facet":
                if len(parts) != 5 or parts[1].lower() != "normal":
                    raise InvalidSTL("invalid facet normal")
                for token in parts[2:]:
                    parse_stl_float(token)
                state = _FacetState.FACET
                saw_facet = True
                continue
            if keyword == "endsolid":
                ended = True
                continue
            raise InvalidSTL("unexpected ASCII STL token")
        if state is _FacetState.FACET:
            if keyword != "outer" or len(parts) != 2 or parts[1].lower() != "loop":
                raise InvalidSTL("missing outer loop")
            vertices = []
            state = _FacetState.LOOP
            continue
        if state is _FacetState.LOOP:
            if keyword != "vertex" or len(parts) != 4:
                raise InvalidSTL("invalid vertex")
            vertices.append(
                (
                    parse_stl_float(parts[1]),
                    parse_stl_float(parts[2]),
                    parse_stl_float(parts[3]),
                )
            )
            if len(vertices) > 3:
                raise InvalidSTL("too many vertices")
            if len(vertices) == 3:
                state = _FacetState.END_LOOP
            continue
        if state is _FacetState.END_LOOP:
            if keyword != "endloop" or len(parts) != 1:
                raise InvalidSTL("missing endloop")
            state = _FacetState.END_FACET
            continue
        if state is _FacetState.END_FACET:
            if keyword != "endfacet" or len(parts) != 1:
                raise InvalidSTL("missing endfacet")
            yield (vertices[0], vertices[1], vertices[2])
            vertices = []
            state = _FacetState.OUTSIDE
            continue
    # ``endsolid`` is required by the formal grammar but a number of slicers
    # omit it while still emitting complete facets. EOF at a facet boundary is
    # unambiguous and safe to accept; an unfinished loop/facet remains invalid.
    if state is not _FacetState.OUTSIDE or not saw_facet:
        raise InvalidSTL("truncated ASCII STL")


def count_ascii_triangles(path: Path, *, limits: STLReadLimits) -> int:
    """Validate and count a stable ASCII source without importing native arrays."""
    with path.open("rb") as stream:
        source = _identity(os.fstat(stream.fileno()))
        if source != snapshot_stl(path):
            raise STLSourceChanged("source changed while opening")
        if source.size > limits.max_source_bytes:
            raise STLBudgetExceeded("source budget")
        count = 0
        for _facet in _iter_ascii_facets(stream, limits):
            count += 1
            if count > limits.max_triangles:
                raise STLBudgetExceeded("triangle budget")
        check_deadline(limits)
        if source != _identity(os.fstat(stream.fileno())) or source != snapshot_stl(
            path
        ):
            raise STLSourceChanged("source changed while counting")
        return count


def iter_stl_blocks(
    path: Path,
    limits: STLReadLimits,
    *,
    source_format: STLFormat | None = None,
    snapshot: STLSourceSnapshot | None = None,
    require_plain: bool = False,
) -> Iterator[NDArray[np.float64]]:
    """Yield bounded float64 source facets; certify the snapshot only at EOF."""
    for block in _source_chunks(
        path,
        limits,
        source_format=source_format,
        snapshot=snapshot,
        require_plain=require_plain,
    ):
        yield binary_vertices(block) if isinstance(block, bytes) else block


def binary_vertices(block: bytes) -> NDArray[np.float64]:
    """Decode complete little-endian records for consumers of array blocks."""
    import numpy as np

    vertices = np.empty((len(block) // _BINARY_RECORD_BYTES, 3, 3), dtype=np.float64)
    _portable_binary_into(block, vertices)
    return vertices


def _portable_binary_into(block: bytes, out: NDArray[np.float64]) -> None:
    import numpy as np

    # Skip a 12-byte normal and two attribute bytes. Cast the unaligned
    # little-endian view directly into the destination, without a temporary.
    if not len(out) or len(block) != len(out) * _BINARY_RECORD_BYTES:
        raise InvalidSTL("truncated record")
    vertices = np.ndarray(
        out.shape,
        dtype="<f4",
        buffer=block,
        offset=12,
        strides=(_BINARY_RECORD_BYTES, 12, 4),
    )
    np.copyto(out, vertices)
    if not np.isfinite(out).all():
        raise InvalidSTL("non-finite coordinate")


def _source_chunks(
    path: Path,
    limits: STLReadLimits,
    *,
    source_format: STLFormat | None,
    snapshot: STLSourceSnapshot | None,
    require_plain: bool = False,
) -> Iterator[bytes | NDArray[np.float64]]:
    """One owner for grammar selection, budgets and source identity at EOF."""

    with path.open("rb") as stream:
        before = _identity(os.fstat(stream.fileno()))
        if (snapshot is not None and before != snapshot) or before != _identity(
            path.stat()
        ):
            raise STLSourceChanged("source changed while opening")
        size = before.size
        if size > limits.max_source_bytes:
            raise STLBudgetExceeded("source budget")
        header = stream.read(_BINARY_HEADER_BYTES)
        count = (
            struct.unpack_from("<I", header, 80)[0]
            if len(header) == _BINARY_HEADER_BYTES
            else 0
        )
        binary = (
            count > 0 and size == _BINARY_HEADER_BYTES + count * _BINARY_RECORD_BYTES
        )
        if source_format is STLFormat.BINARY and not binary:
            raise InvalidSTL("not an exact binary STL")
        if source_format is STLFormat.ASCII:
            binary = False
        if binary:
            metadata = header[:80].upper()
            if require_plain and (b"COLOR=" in metadata or b"MATERIAL=" in metadata):
                raise STLAttributes("STL material metadata")
            if count > limits.max_triangles:
                raise STLBudgetExceeded("triangle budget")

            parsed = 0
            while parsed < count:
                check_deadline(limits)
                chunk_count = min(limits.chunk_triangles, count - parsed)
                raw = stream.read(chunk_count * _BINARY_RECORD_BYTES)
                if len(raw) != chunk_count * _BINARY_RECORD_BYTES:
                    raise InvalidSTL("truncated record")
                if require_plain and (
                    any(raw[48::_BINARY_RECORD_BYTES])
                    or any(raw[49::_BINARY_RECORD_BYTES])
                ):
                    raise STLAttributes("STL facet attributes")
                parsed += chunk_count
                yield raw

            if stream.read(1):
                raise InvalidSTL("content after binary records")
        else:
            from app.modules.media.native_stl import ascii_blocks

            native = ascii_blocks(stream, limits, _native_failure)
            if native is not None:
                yield from native
            else:
                yield from _python_ascii_blocks(stream, limits)
        check_deadline(limits)
        # An in-place overwrite can share both timestamps with the open.
        # Recheck the bytes that selected the grammar and record count
        # directly on the descriptor, bypassing the reader's buffered data.
        if (
            os.pread(stream.fileno(), len(header), 0) != header
            or before != _identity(os.fstat(stream.fileno()))
            or before != _identity(path.stat())
        ):
            raise STLSourceChanged("source changed while reading")


_NATIVE_FAILURES: dict[int, Callable[[], Exception]] = {
    -1: lambda: OSError("native STL read failed"),
    -2: lambda: STLBudgetExceeded("deadline"),
    -3: lambda: STLBudgetExceeded("line budget"),
    -4: lambda: STLBudgetExceeded("source budget"),
    -5: lambda: STLBudgetExceeded("line too long"),
    -6: lambda: InvalidSTL("non-ascii input"),
    -7: lambda: InvalidSTL("content after endsolid"),
    -8: lambda: InvalidSTL("invalid facet normal"),
    -9: lambda: InvalidSTL("unexpected ASCII STL token"),
    -10: lambda: InvalidSTL("missing outer loop"),
    -11: lambda: InvalidSTL("invalid vertex"),
    -12: lambda: InvalidSTL("missing endloop"),
    -13: lambda: InvalidSTL("missing endfacet"),
    -14: lambda: InvalidSTL("truncated ASCII STL"),
    -15: lambda: InvalidSTL("invalid number"),
    -16: lambda: InvalidSTL("non-finite coordinate"),
    -17: lambda: STLBudgetExceeded("triangle budget"),
}


def _native_failure(code: int) -> Exception:
    """The Python reader's exception for a native ASCII failure code."""
    return _NATIVE_FAILURES[code]()


def _python_ascii_blocks(
    stream: BinaryIO, limits: STLReadLimits
) -> Iterator[NDArray[np.float64]]:
    """The reference ASCII reader: bounded float64 facet blocks of ``stream``."""
    import numpy as np

    stream.seek(0)
    batch: list[tuple[tuple[float, float, float], ...]] = []
    parsed = 0
    for facet in _iter_ascii_facets(stream, limits):
        parsed += 1
        if parsed > limits.max_triangles:
            raise STLBudgetExceeded("triangle budget")
        batch.append(facet)
        if len(batch) == limits.chunk_triangles:
            yield np.asarray(batch, dtype=np.float64)
            batch.clear()
    if batch:
        yield np.asarray(batch, dtype=np.float64)


def scan_stl(
    path: Path,
    *,
    limits: STLReadLimits | None = None,
    source_format: STLFormat | None = None,
    snapshot: STLSourceSnapshot | None = None,
    on_block: Callable[[NDArray[np.float64]], None] | None = None,
    on_binary: Callable[[BinaryScan, bytes], None] | None = None,
) -> STLMeasurements:
    """Choose one scan for the complete, stable source.

    An array callback always receives decoded float64 blocks unless it also
    supplies a raw binary consumer. The latter must advance the scan exactly
    once per block before it returns.
    """
    source = snapshot if snapshot is not None else snapshot_stl(path)
    chunks = _source_chunks(
        path,
        limits if limits is not None else STLReadLimits(),
        source_format=source_format,
        snapshot=source,
    )
    first = next(chunks, None)
    if first is None:
        raise InvalidSTL("empty source")
    scan = None
    if isinstance(first, bytes) and (on_block is None or on_binary is not None):
        from app.modules.media.native_stl import binary_scan

        scan = binary_scan()
    blocks = chain((first,), chunks)
    del first
    if scan is not None:
        measured = _scan_binary(source, blocks, scan, on_binary)
    else:
        measured = _scan_arrays(source, blocks, on_block)
    if source != _identity(path.stat()):
        raise STLSourceChanged("source changed before completing scan")
    return measured


def _scan_binary(
    source: STLSourceSnapshot,
    blocks: Iterator[bytes | NDArray[np.float64]],
    scan: BinaryScan,
    on_binary: Callable[[BinaryScan, bytes], None] | None,
) -> STLMeasurements:
    records = 0
    for block in blocks:
        if not isinstance(block, bytes):
            raise InvalidSTL("binary scan changed format")
        try:
            if on_binary is None:
                scan.update(block)
            else:
                on_binary(scan, block)
        except ValueError as exc:
            if exc.args == ("non-finite coordinate",):
                raise InvalidSTL("non-finite coordinate") from exc
            raise
        records += len(block) // _BINARY_RECORD_BYTES
    count, digest, low, high = scan.evidence()
    if count != records:
        raise InvalidSTL("incomplete binary scan")
    return STLMeasurements(
        snapshot=source,
        coordinates_sha256=digest,
        triangle_count=count,
        scanned_bytes=source.size,
        bounds_min=(low[0], low[1], low[2]),
        bounds_max=(high[0], high[1], high[2]),
    )


def _scan_arrays(
    source: STLSourceSnapshot,
    blocks: Iterator[bytes | NDArray[np.float64]],
    on_block: Callable[[NDArray[np.float64]], None] | None,
) -> STLMeasurements:
    import numpy as np

    lower = np.full(3, np.inf, dtype=np.float64)
    upper = np.full(3, -np.inf, dtype=np.float64)
    coordinates = hashlib.sha256()
    parsed = 0
    for block in blocks:
        vertices = binary_vertices(block) if isinstance(block, bytes) else block
        coordinates.update(memoryview(vertices))
        if on_block is not None:
            on_block(vertices)
        block_lower, block_upper = coordinate_bounds(vertices)
        lower = np.minimum(lower, block_lower)
        upper = np.maximum(upper, block_upper)
        parsed += len(vertices)
    return STLMeasurements(
        snapshot=source,
        coordinates_sha256=coordinates.digest(),
        triangle_count=parsed,
        scanned_bytes=source.size,
        bounds_min=(float(lower[0]), float(lower[1]), float(lower[2])),
        bounds_max=(float(upper[0]), float(upper[1]), float(upper[2])),
    )


@dataclass(frozen=True)
class STLMaterialized:
    triangles: NDArray[np.float64]
    measurements: STLMeasurements


def _materialized_facets(
    path: Path, limits: STLReadLimits, source: STLSourceSnapshot
) -> NDArray[np.float64]:
    import numpy as np

    from app.modules.media.native_stl import binary_decoder

    chunks = _source_chunks(path, limits, source_format=None, snapshot=source)
    first = next(chunks, None)
    if first is None:
        raise InvalidSTL("empty source")
    if not isinstance(first, bytes):
        # ASCII has no count header. Retain the blocks of this one complete
        # validated pass. Concatenation briefly owns 144 bytes/facet, within
        # the guarded worker's whole-pipeline face budget.
        arrays = [first]
        for block in chunks:
            if isinstance(block, bytes):
                raise InvalidSTL("ASCII read changed format")
            arrays.append(block)
        return first if len(arrays) == 1 else np.concatenate(arrays, axis=0)

    # The first binary block proves the descriptor has an exact, admitted
    # count. Derive it from that same snapshot without reopening the file.
    count = (source.size - _BINARY_HEADER_BYTES) // _BINARY_RECORD_BYTES
    check_deadline(limits)
    facets = np.empty((count, 3, 3), dtype=np.float64)
    decode = binary_decoder() or _portable_binary_into
    parsed = 0
    blocks = chain((first,), chunks)
    del first
    for block in blocks:
        if not isinstance(block, bytes):
            raise InvalidSTL("binary read changed format")
        stop = parsed + len(block) // _BINARY_RECORD_BYTES
        if stop > count:
            raise STLSourceChanged("source facet count changed")
        try:
            decode(block, facets[parsed:stop])
        except ValueError as exc:
            if exc.args == ("non-finite coordinate",):
                raise InvalidSTL("non-finite coordinate") from exc
            raise
        parsed = stop
    if parsed != count:
        raise STLSourceChanged("source facet count changed")
    return facets


def _check_materialization(
    path: Path, limits: STLReadLimits, source: STLSourceSnapshot
) -> None:
    check_deadline(limits)
    if snapshot_stl(path) != source:
        raise STLSourceChanged("source changed before completing materialization")


def read_stl_triangles(path: Path, *, limits: STLReadLimits) -> NDArray[np.float64]:
    """One validated read for the visual worker.

    Its render and measurements consume the same array. There is no second
    pass to authenticate and no need to measure unreferenced geometry here.
    """
    source = snapshot_stl(path)
    facets = _materialized_facets(path, limits, source)
    _check_materialization(path, limits, source)
    return facets


def materialize_stl(path: Path, *, limits: STLReadLimits) -> STLMaterialized:
    """Materialize admitted source facets with the complete scan evidence."""
    source = snapshot_stl(path)
    facets = _materialized_facets(path, limits, source)
    lower, upper = coordinate_bounds(facets)
    coordinates = hashlib.sha256(memoryview(facets)).digest()
    _check_materialization(path, limits, source)

    return STLMaterialized(
        triangles=facets,
        measurements=STLMeasurements(
            snapshot=source,
            coordinates_sha256=coordinates,
            triangle_count=len(facets),
            scanned_bytes=source.size,
            bounds_min=(float(lower[0]), float(lower[1]), float(lower[2])),
            bounds_max=(float(upper[0]), float(upper[1]), float(upper[2])),
        ),
    )
