"""3MF packages written by ``printstash_native`` in a supervised worker.

The image's native module carries several versioned entry points built on the
``printstash-3mf`` crate (``backend/packages/printstash-3mf``). Each adapter
names its entry point as a :class:`NativeEntry`; an entry is unavailable when
the module is missing or speaks another contract, and that output then has no
Python fallback.

:func:`prepare_output` runs one conversion in a disposable worker under the
same admission, memory and deadline as viewer STL conversion, and holds the
verified output open for publication.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any

from app.core.logging import get_logger
from app.modules.media import mesh_isolation
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError
from app.modules.media.native_budget import GeometryWork, MeshSource
from app.modules.media.stl_isolation import (
    FileIdentity,
    PreparedSTL,
    STLManifest,
    decode_manifest,
    manifest_for,
    open_worker_output,
)

logger = get_logger(__name__)

_ZIP_MAGIC = b"PK\x03\x04"
# The success frame: magic, size and SHA-256 (``stl_isolation``).
_REPLY_LIMIT = 44
_UNLOADED = object()


class NativeEntry:
    """One versioned entry point of ``printstash_native``.

    ``abi_attribute`` names the module constant that states the contract this
    adapter speaks (``*_ABI`` in ``backend/rust/src/python.rs``).
    """

    def __init__(self, name: str, abi_attribute: str, abi: int) -> None:
        self.name = name
        self.abi_attribute = abi_attribute
        self.abi = abi
        self._module: ModuleType | None | object = _UNLOADED

    def module(self) -> ModuleType | None:
        """The native module when it speaks this entry's contract, else ``None``."""
        if self._module is _UNLOADED:
            self._module = self._load()
        return self._module  # type: ignore[return-value]

    def available(self) -> bool:
        return self.module() is not None

    def _load(self) -> ModuleType | None:
        try:
            import printstash_native as module
        except ImportError:
            logger.info("%s state=unavailable reason=missing", self.name)
            return None
        abi = getattr(module, self.abi_attribute, None)
        if abi != self.abi:
            logger.warning("%s state=unavailable reason=abi=%r", self.name, abi)
            return None
        return module


@contextmanager
def prepare_output(
    worker: str,
    spec: dict[str, Any],
    *,
    source: Path,
    source_suffix: str,
    output_name: str,
    output_bytes: int,
    workspace: Path,
    decode: Callable[[bytes], STLManifest] = decode_manifest,
) -> Iterator[PreparedSTL]:
    """Run ``worker`` on ``source`` and hold its verified package open.

    ``spec`` is the worker's request; this adds the source path and output
    cap. ``decode`` reads the worker's reply and raises its refusal. The
    yielded stream is the worker's output, opened without following links and
    verified against the reply's size and digest; ``verify()`` rechecks it and
    the source after publication, as viewer STL does.
    """
    source = source.absolute()
    try:
        source_identity = FileIdentity.of(source.stat())
    except OSError as exc:
        raise MeshWorkerError(ThumbnailFailureReason.STORAGE) from exc
    with mesh_isolation.prepared_worker_result(
        worker,
        {**spec, "path": str(source), "max_output_bytes": output_bytes},
        workspace=workspace,
        sources=(MeshSource(source, source_suffix),),
        work=GeometryWork(),
        reply_limit=_REPLY_LIMIT,
    ) as (reply, directory):
        manifest = decode(reply.payload)
        if manifest.size > output_bytes:
            raise MeshWorkerError(ThumbnailFailureReason.RESOURCE_LIMIT)
        with open_worker_output(directory / output_name) as stream:
            identity = FileIdentity.of(os.fstat(stream.fileno()))
            # A digest alone cannot certify an empty or foreign file.
            if stream.read(len(_ZIP_MAGIC)) != _ZIP_MAGIC:
                raise MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED)
            stream.seek(0)
            if identity.size != manifest.size or manifest_for(stream) != manifest:
                raise MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED)
            prepared = PreparedSTL(
                directory / output_name,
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
    """Tracked memory a native entry point may reserve inside its worker.

    The bootstrap caps the address space; half of what the interpreter has
    not already mapped leaves room for buffers the crate does not track (the
    source bytes, the ZIP codec and allocator overhead).
    """
    import resource

    ceiling, _hard = resource.getrlimit(resource.RLIMIT_AS)
    if ceiling == resource.RLIM_INFINITY:
        raise RuntimeError("native package worker runs without an address-space cap")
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
