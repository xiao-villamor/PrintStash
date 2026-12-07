"""Canonical 3MF packages from the native writer (``printstash_native``).

A canonical 3MF holds only the placed geometry of an STL or 3MF Artifact: one
Core model part in millimetres, one object per unique mesh and one build item
per placement, Deflate-compressed and byte-for-byte deterministic. The writer
is the ``printstash-3mf`` crate (``backend/packages/printstash-3mf``), exposed
by the image's native module as ``canonical_3mf``.

The module is optional for the rest of the application, but this output has
no Python fallback: without a compatible module the download is unavailable
(:func:`available`), and the API says so instead of queueing work that cannot
run. Conversion runs in a supervised worker (``canonical_3mf_worker``) under
the same admission, memory and deadline as viewer STL conversion.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum
from pathlib import Path
from types import ModuleType

from app.core.logging import get_logger
from app.modules.media import mesh_isolation
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError
from app.modules.media.native_budget import GeometryWork, MeshSource
from app.modules.media.stl_isolation import (
    FileIdentity,
    PreparedSTL,
    decode_manifest,
    manifest_for,
    open_worker_output,
)

logger = get_logger(__name__)

# The contract of ``canonical_3mf`` this adapter speaks (``CANONICAL_3MF_ABI``
# in ``backend/rust/src/python.rs``).
ABI = 1
OUTPUT_NAME = "canonical.3mf"
# The most a canonical package may occupy. A package stores each unique mesh
# once and deflates it, so it is rarely larger than its source; the bound
# leaves room for 3MF units that spell longer in millimetres and for the
# package overhead of a tiny STL, and the writer refuses to pass it.
MAX_OUTPUT_BYTES = 256 * 1024 * 1024
_OUTPUT_PER_SOURCE_BYTE = 8
_OUTPUT_OVERHEAD_BYTES = 1024 * 1024
MEDIA_TYPE = "application/vnd.ms-package.3dmanufacturing-3dmodel+xml"
_ZIP_MAGIC = b"PK\x03\x04"


class SourceFormat(StrEnum):
    """The sources the writer reads, spelled as the native call takes them."""

    STL = "stl"
    THREE_MF = "3mf"


_UNLOADED = object()
_module: ModuleType | None | object = _UNLOADED


def native() -> ModuleType | None:
    """The native module when it speaks this adapter's contract, else ``None``."""
    global _module
    if _module is _UNLOADED:
        _module = _load()
    return _module  # type: ignore[return-value]


def _load() -> ModuleType | None:
    try:
        import printstash_native as module
    except ImportError:
        logger.info("canonical_3mf state=unavailable reason=missing")
        return None
    abi = getattr(module, "CANONICAL_3MF_ABI", None)
    if abi != ABI:
        logger.warning("canonical_3mf state=unavailable reason=abi=%r", abi)
        return None
    return module


def available() -> bool:
    return native() is not None


def output_limit(source_bytes: int) -> int:
    """The bytes a conversion of a ``source_bytes`` Artifact may write.

    The producer reserves exactly this much disk before the worker starts.
    """
    return min(
        MAX_OUTPUT_BYTES,
        source_bytes * _OUTPUT_PER_SOURCE_BYTE + _OUTPUT_OVERHEAD_BYTES,
    )


def failure_reason(error_class: str, code: str) -> ThumbnailFailureReason:
    """The derivative failure for a native refusal ``(class, code)``."""
    if code == "empty_scene":
        return ThumbnailFailureReason.NO_GEOMETRY
    if error_class == "invalid":
        return ThumbnailFailureReason.INVALID_SOURCE
    if error_class == "unsupported_capability":
        return ThumbnailFailureReason.UNSUPPORTED_CAPABILITY
    if error_class == "budget":
        return (
            ThumbnailFailureReason.TIMEOUT
            if code == "deadline_exceeded"
            else ThumbnailFailureReason.RESOURCE_LIMIT
        )
    # The worker passes no cancel token, so "cancelled" cannot be reported.
    raise ValueError(f"unknown canonical 3MF refusal {error_class}/{code}")


def write(
    source: Path,
    source_format: SourceFormat,
    destination: Path,
    *,
    max_faces: int,
    max_xml_bytes: int,
    max_memory_bytes: int,
    max_output_bytes: int,
    timeout_seconds: float,
) -> None:
    """Write the canonical package of ``source`` to the new file ``destination``."""
    module = native()
    if module is None:
        raise MeshWorkerError(ThumbnailFailureReason.UNSUPPORTED_FORMAT)
    try:
        module.canonical_3mf(  # type: ignore[attr-defined]
            str(source),
            str(destination),
            source_format.value,
            max_faces=max_faces,
            max_xml_bytes=max_xml_bytes,
            max_memory_bytes=max_memory_bytes,
            max_output_bytes=max_output_bytes,
            timeout_ns=int(timeout_seconds * 1e9),
        )
    except module.Canonical3mfError as exc:  # type: ignore[attr-defined]
        error_class, code = exc.args
        raise MeshWorkerError(failure_reason(error_class, code)) from exc
    except OSError as exc:
        raise MeshWorkerError(ThumbnailFailureReason.STORAGE) from exc


@contextmanager
def prepare(
    path: Path,
    *,
    source_format: SourceFormat,
    expected_sha256: str,
    workspace: Path,
) -> Iterator[PreparedSTL]:
    """Convert in a supervised worker and hold the verified output open.

    The yielded stream is the worker's output, opened without following links
    and verified against the worker's size and digest; ``verify()`` rechecks
    it and the source after publication, as viewer STL does.
    """
    if not available():
        raise MeshWorkerError(ThumbnailFailureReason.UNSUPPORTED_FORMAT)
    source = path.absolute()
    try:
        source_identity = FileIdentity.of(source.stat())
    except OSError as exc:
        raise MeshWorkerError(ThumbnailFailureReason.STORAGE) from exc
    output_bytes = output_limit(source_identity.size)
    spec = {
        "path": str(source),
        "source_format": source_format.value,
        "expected_sha256": expected_sha256,
        "max_output_bytes": output_bytes,
    }
    with mesh_isolation.prepared_worker_result(
        "app.modules.media.canonical_3mf_worker",
        spec,
        workspace=workspace,
        sources=(MeshSource(source, f".{source_format.value}"),),
        work=GeometryWork(),
        reply_limit=44,
    ) as (reply, directory):
        manifest = decode_manifest(reply.payload)
        if manifest.size > output_bytes:
            raise MeshWorkerError(ThumbnailFailureReason.RESOURCE_LIMIT)
        with open_worker_output(directory / OUTPUT_NAME) as stream:
            identity = FileIdentity.of(os.fstat(stream.fileno()))
            # A digest alone cannot certify an empty or foreign file.
            if stream.read(len(_ZIP_MAGIC)) != _ZIP_MAGIC:
                raise MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED)
            stream.seek(0)
            if identity.size != manifest.size or manifest_for(stream) != manifest:
                raise MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED)
            prepared = PreparedSTL(
                directory / OUTPUT_NAME,
                manifest.size,
                manifest.sha256,
                stream,
                identity,
                source,
                source_identity,
            )
            prepared.verify()
            yield prepared


def worker_memory_bytes() -> int:
    """Tracked memory the native writer may reserve inside this worker.

    The bootstrap caps the address space; half of what the interpreter has
    not already mapped leaves room for the STL input buffer, the ZIP codec and
    allocator overhead, which the writer does not track.
    """
    import resource

    ceiling, _hard = resource.getrlimit(resource.RLIMIT_AS)
    if ceiling == resource.RLIM_INFINITY:
        raise RuntimeError("canonical 3MF worker runs without an address-space cap")
    mapped = _mapped_bytes()
    if mapped >= ceiling:
        raise MeshWorkerError(ThumbnailFailureReason.RESOURCE_LIMIT)
    return (ceiling - mapped) // 2


def _mapped_bytes() -> int:
    # The bootstrap measures the same field, and only on Linux; elsewhere the
    # cap alone bounds the worker.
    if sys.platform != "linux":
        return 0
    with open("/proc/self/status") as status:
        for line in status:
            if line.startswith("VmSize:"):
                return int(line.split()[1]) * 1024
    raise RuntimeError("VmSize missing from /proc/self/status")


def main(argv: list[str]) -> int:
    """``--require``: exit non-zero unless the writer loads here (image build)."""
    if argv != ["--require"]:
        print("usage: python -m app.modules.media.canonical_3mf --require")
        return 2
    loaded = available()
    print(f"canonical_3mf available={'true' if loaded else 'false'}")
    return 0 if loaded else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
