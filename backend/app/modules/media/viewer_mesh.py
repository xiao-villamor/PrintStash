"""The compact mesh the browser's 3D viewer downloads.

A prepared STL (see ``stl_isolation``) is read and encoded in a disposable
worker: welded, ordered for the vertex cache, quantized to 16 bits per axis and
compressed with meshoptimizer's codecs (``backend/rust/src/viewer_mesh.rs``
documents the layout). The encoder is part of ``printstash_native``; a server
built without it records the derivative as unsupported and the viewer keeps
reading the STL.
"""

from __future__ import annotations

import os
import struct
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.modules.media import mesh_isolation
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError
from app.modules.media.native_budget import GeometryWork, MeshSource
from app.modules.media.native_entry import NativeEntry
from app.modules.media.stl_isolation import (
    MAX_STL_BYTES,
    FileIdentity,
    PreparedSTL,
    decode_manifest,
    manifest_for,
    open_worker_output,
)
from app.modules.media.three_mf_viewer_color import STL_COLOR_PREFIX

ENCODER = NativeEntry("encode_viewer_mesh", "VIEWER_MESH_ABI", 1)
MEDIA_TYPE = "application/vnd.printstash.viewer-mesh"
OUTPUT_NAME = "mesh.psvm"
# The encoded mesh is never larger than the binary STL it came from: 12 bytes
# of quantized position per vertex at most, and at most three per triangle.
MAX_VIEWER_MESH_BYTES = MAX_STL_BYTES


def available() -> bool:
    return ENCODER.available()


def embedded_color(path: Path) -> tuple[int, int, int] | None:
    """The uniform colour a converted 3MF wrote into its binary STL header."""
    with path.open("rb") as stream:
        header = stream.read(84)
        size = os.fstat(stream.fileno()).st_size
    if len(header) != 84 or not header.startswith(STL_COLOR_PREFIX):
        return None
    if size != 84 + 50 * struct.unpack_from("<I", header, 80)[0]:
        return None
    r, g, b = header[len(STL_COLOR_PREFIX) : len(STL_COLOR_PREFIX) + 3]
    return (r, g, b)


@contextmanager
def prepare_viewer_mesh(stl: PreparedSTL, *, workspace: Path) -> Iterator[PreparedSTL]:
    """Encode a prepared STL in a disposable worker; yield the verified output.

    The worker reads the STL with the same grammar and limits as every other
    reader, so a source the viewer could not read fails here with its reason.
    """
    if not available():
        raise MeshWorkerError(ThumbnailFailureReason.UNSUPPORTED_CAPABILITY)
    source_identity = FileIdentity.of(os.fstat(stl.stream.fileno()))
    with mesh_isolation.prepared_worker_result(
        "app.modules.media.viewer_mesh_worker",
        {"path": str(stl.path), "expected_sha256": stl.sha256},
        workspace=workspace,
        sources=(MeshSource(stl.path, "stl"),),
        work=GeometryWork(),
        reply_limit=44,
    ) as (reply, directory):
        manifest = decode_manifest(reply.payload)
        if manifest.size > MAX_VIEWER_MESH_BYTES:
            raise MeshWorkerError(ThumbnailFailureReason.RESOURCE_LIMIT)
        with open_worker_output(directory / OUTPUT_NAME) as stream:
            identity = FileIdentity.of(os.fstat(stream.fileno()))
            if identity.size != manifest.size or manifest_for(stream) != manifest:
                raise MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED)
            prepared = PreparedSTL(
                directory / OUTPUT_NAME,
                manifest.size,
                manifest.sha256,
                stream,
                identity,
                stl.path,
                source_identity,
            )
            prepared.verify()
            yield prepared
