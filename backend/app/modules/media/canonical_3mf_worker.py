"""One canonical 3MF conversion in a disposable process; see ``canonical_3mf``.

The parent supplies the request as one JSON argument and reads one small frame
from stdout: the output's size and digest, or a failure reason. Stdout is
pointed at the null device once the real pipe has been duplicated, so nothing
the native writer prints can corrupt that frame.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from app.core.config import settings
from app.modules.media import canonical_3mf, mesh_policy
from app.modules.media.canonical_3mf import SourceFormat
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError, read_spec
from app.modules.media.stl_isolation import (
    FAILURE_MAGIC,
    FileIdentity,
    encode_manifest,
    manifest_for,
)


def convert(
    path: Path, source_format: SourceFormat, destination: Path, *, max_output_bytes: int
) -> None:
    canonical_3mf.write(
        path,
        source_format,
        destination,
        max_faces=mesh_policy.load_face_budget(f".{source_format.value}"),
        max_xml_bytes=int(settings.mesh_3mf_max_xml_mb) * 1024 * 1024,
        max_memory_bytes=canonical_3mf.worker_memory_bytes(),
        max_output_bytes=max_output_bytes,
        timeout_seconds=float(settings.mesh_worker_timeout_seconds),
    )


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
        destination = Path(spec["output_directory"]) / canonical_3mf.OUTPUT_NAME
        convert(
            path,
            SourceFormat(spec["source_format"]),
            destination,
            max_output_bytes=spec["max_output_bytes"],
        )
        try:
            unchanged = FileIdentity.of(path.stat()) == identity
            with destination.open("rb") as written:
                frame = encode_manifest(manifest_for(written))
        except OSError as exc:
            raise MeshWorkerError(ThumbnailFailureReason.STORAGE) from exc
        if not unchanged:
            raise MeshWorkerError(ThumbnailFailureReason.SOURCE_CHANGED)
    except MeshWorkerError as exc:
        frame = FAILURE_MAGIC + exc.reason.value.encode("ascii")
    output.write(frame)
    output.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
