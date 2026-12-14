"""Optional native STL decoding and measurement topology.

The native reader applies the Python reader's grammar and limits (line length,
line count, source bytes, triangles and the deadline) and yields the same
float64 facets; every failure maps to the exception class and message the
Python reader raises. Without a compatible module, callers keep the Python
reader (see ``stl_reader.iter_stl_blocks``).
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, BinaryIO, Protocol

from printstash_core.mesh.measurements import VolumeUnavailable, VolumeUnavailableCause
from printstash_core.mesh.similarity.budgets import MAX_ANALYSIS_FACES

from app.modules.media import native_render

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray


class AsciiLimits(Protocol):
    """The reader limits ``stl_reader.STLReadLimits`` carries."""

    @property
    def max_triangles(self) -> int: ...

    @property
    def max_source_bytes(self) -> int: ...

    @property
    def chunk_triangles(self) -> int: ...

    @property
    def max_lines(self) -> int: ...

    @property
    def max_line_bytes(self) -> int: ...

    @property
    def deadline(self) -> float: ...


# Native failure codes (``backend/rust/src/ascii.rs``); the caller maps them to
# its own exceptions so both readers raise the same class and message.
DEADLINE = -2


def ascii_blocks(
    stream: BinaryIO,
    limits: AsciiLimits,
    failure: Callable[[int], Exception],
) -> Iterator[NDArray[np.float64]] | None:
    """Native facet blocks of the whole ASCII ``stream``, or ``None`` if unavailable."""
    module = native_render.kernels()
    if module is None:
        native_render.record_ascii(native=False)
        return None
    native_render.record_ascii(native=True)
    return _blocks(module, stream, limits, failure)


def _blocks(
    module: object,
    stream: BinaryIO,
    limits: AsciiLimits,
    failure: Callable[[int], Exception],
) -> Iterator[NDArray[np.float64]]:
    import numpy as np

    remaining = limits.deadline - time.monotonic()
    if remaining <= 0:
        raise failure(DEADLINE)
    # The reader owns a duplicate positioned at the start, as the Python reader
    # rewinds its stream; the caller keeps its own descriptor for identity checks.
    descriptor = os.dup(stream.fileno())
    try:
        os.lseek(descriptor, 0, os.SEEK_SET)
        reader = module.AsciiStlReader(  # type: ignore[attr-defined]
            descriptor,
            limits.max_line_bytes,
            limits.max_lines,
            limits.max_source_bytes,
            limits.max_triangles,
            int(remaining * 1e9),
        )
    except BaseException:
        os.close(descriptor)
        raise
    try:
        while True:
            block = np.empty((limits.chunk_triangles, 3, 3), dtype=np.float64)
            count = reader.read_into(block)
            if count < 0:
                raise failure(count)
            if count == 0:
                return
            yield block if count == len(block) else block[:count].copy()
    finally:
        reader.close()


def facet_topology(
    vertices: NDArray[np.float64], faces: NDArray[np.int64]
) -> tuple[NDArray[np.int64], NDArray[np.int64]] | VolumeUnavailable | None:
    """Weld independent facet corners for measurement when supported.

    Return indices into the original float64 positions and the first face of
    each component. An older extension may support only the STL reader.
    """
    import numpy as np

    if (
        len(faces) > MAX_ANALYSIS_FACES
        or vertices.dtype != np.float64
        or faces.dtype != np.int64
        or not vertices.flags.c_contiguous
        or not faces.flags.c_contiguous
    ):
        return None
    kernel = getattr(native_render.kernels(), "facet_topology", None)
    if kernel is None:
        return None
    result = kernel(vertices, faces)
    if isinstance(result, str):
        return VolumeUnavailable(VolumeUnavailableCause(result))
    mapped, roots = result
    return np.frombuffer(mapped, np.int64).reshape(-1, 3), np.frombuffer(
        roots, np.int64
    )
