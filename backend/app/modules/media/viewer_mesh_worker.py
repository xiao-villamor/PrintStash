"""One STL-to-viewer-mesh encoding in a disposable process; see `viewer_mesh`.

The parent supplies the request as one JSON argument and reads one small frame
from stdout, as `stl_worker` does.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError, read_spec
from app.modules.media.stl_isolation import (
    FAILURE_MAGIC,
    FileIdentity,
    STLManifest,
    encode_manifest,
    manifest_for,
)
from app.modules.media.stl_reader import (
    InvalidSTL,
    STLReadFailure,
    STLReadLimits,
    read_stl_triangles,
)
from app.modules.media.viewer_mesh import (
    ENCODER,
    MAX_VIEWER_MESH_BYTES,
    OUTPUT_NAME,
    embedded_color,
)

_READ_FAILURES = {
    STLReadFailure.INVALID_SOURCE: ThumbnailFailureReason.INVALID_SOURCE,
    STLReadFailure.RESOURCE_LIMIT: ThumbnailFailureReason.RESOURCE_LIMIT,
    STLReadFailure.SOURCE_CHANGED: ThumbnailFailureReason.SOURCE_CHANGED,
}
_ENCODE_FAILURES = {
    "no_geometry": ThumbnailFailureReason.NO_GEOMETRY,
    "invalid_shape": ThumbnailFailureReason.RESOURCE_LIMIT,
    "non_finite": ThumbnailFailureReason.INVALID_SOURCE,
}
# 256 MiB of binary STL; an ASCII source of the same size holds fewer.
_MAX_TRIANGLES = 5_368_709


def encode(path: Path, destination: Path) -> STLManifest:
    import numpy as np

    module = ENCODER.module()
    if module is None:
        raise MeshWorkerError(ThumbnailFailureReason.UNSUPPORTED_CAPABILITY)
    try:
        triangles = read_stl_triangles(
            path,
            limits=STLReadLimits(
                max_triangles=_MAX_TRIANGLES,
                max_source_bytes=MAX_VIEWER_MESH_BYTES,
            ),
        )
    except InvalidSTL as exc:
        raise MeshWorkerError(_READ_FAILURES[exc.reason]) from exc
    with np.errstate(over="ignore", invalid="ignore"):
        packed = np.ascontiguousarray(triangles, dtype=np.float32)
    del triangles
    try:
        encoded = module.encode_viewer_mesh(packed, embedded_color(path))
    except ValueError as exc:
        reason = _ENCODE_FAILURES.get(str(exc), ThumbnailFailureReason.WORKER_FAILED)
        raise MeshWorkerError(reason) from exc
    if len(encoded) > MAX_VIEWER_MESH_BYTES:
        raise MeshWorkerError(ThumbnailFailureReason.RESOURCE_LIMIT)
    with destination.open("xb") as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())
    with destination.open("rb") as stream:
        return manifest_for(stream)


def main(argv: list[str]) -> int:
    output = os.fdopen(os.dup(sys.stdout.fileno()), "wb", buffering=0)
    with open(os.devnull, "wb") as sink:
        os.dup2(sink.fileno(), sys.stdout.fileno())
    spec = read_spec(argv)
    try:
        path = Path(spec["path"])
        try:
            identity = FileIdentity.of(path.stat())
            with path.open("rb") as source:
                source_manifest = manifest_for(source)
        except OSError as exc:
            raise MeshWorkerError(ThumbnailFailureReason.STORAGE) from exc
        if source_manifest.sha256 != spec["expected_sha256"]:
            raise MeshWorkerError(ThumbnailFailureReason.SOURCE_CHANGED)
        encoded = encode(path, Path(spec["output_directory"]) / OUTPUT_NAME)
        try:
            unchanged = FileIdentity.of(path.stat()) == identity
        except OSError as exc:
            raise MeshWorkerError(ThumbnailFailureReason.STORAGE) from exc
        if not unchanged:
            raise MeshWorkerError(ThumbnailFailureReason.SOURCE_CHANGED)
        frame = encode_manifest(encoded)
    except MeshWorkerError as exc:
        frame = FAILURE_MAGIC + exc.reason.value.encode("ascii")
    output.write(frame)
    output.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
