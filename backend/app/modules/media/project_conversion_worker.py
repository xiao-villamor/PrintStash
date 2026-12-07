"""One slicer project conversion in a disposable process; see ``project_conversion``.

The parent supplies the request as one JSON argument and reads one small frame
from stdout: the output's size and digest, or a failure reason. Stdout is
pointed at the null device once the real pipe has been duplicated, so nothing
the native converter prints can corrupt that frame.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from app.core.config import settings
from app.modules.media import native_packages, project_conversion
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError, read_spec
from app.modules.media.project_conversion import ProjectConversionError
from app.modules.media.stl_isolation import (
    FileIdentity,
    encode_manifest,
    manifest_for,
)
from app.modules.media.three_mf_profile import ProjectSlicer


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
            raise ProjectConversionError(ThumbnailFailureReason.STORAGE) from exc
        if source_manifest.sha256 != spec["expected_sha256"]:
            raise ProjectConversionError(ThumbnailFailureReason.SOURCE_CHANGED)
        destination = Path(spec["output_directory"]) / project_conversion.OUTPUT_NAME
        project_conversion.write(
            path,
            ProjectSlicer(spec["slicer"]),
            destination,
            max_memory_bytes=native_packages.worker_memory_bytes(),
            max_output_bytes=spec["max_output_bytes"],
            timeout_seconds=float(settings.mesh_worker_timeout_seconds),
        )
        try:
            unchanged = FileIdentity.of(path.stat()) == identity
            with destination.open("rb") as written:
                frame = encode_manifest(manifest_for(written))
        except OSError as exc:
            raise ProjectConversionError(ThumbnailFailureReason.STORAGE) from exc
        if not unchanged:
            raise ProjectConversionError(ThumbnailFailureReason.SOURCE_CHANGED)
    except ProjectConversionError as exc:
        frame = project_conversion.encode_failure(exc.reason)
    except MeshWorkerError as exc:
        frame = project_conversion.encode_failure(exc.reason)
    output.write(frame)
    output.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
