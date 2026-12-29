"""One step of an arranged 3MF in a disposable process; see ``arranged_3mf``.

A measure request replies with JSON: the bounds of each source, or its
refusal. A package request writes the package and replies with one frame,
as ``canonical_3mf_worker`` does. Every source is checked against its recorded
digest before the native code reads it.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from app.core.config import settings
from app.modules.media import arranged_3mf, mesh_policy, native_packages
from app.modules.media.arranged_3mf import (
    ArrangedPart,
    MeasuredSource,
    MeasureRequest,
    MeshInput,
    PackageRequest,
    RefusedSource,
)
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError, read_spec
from app.modules.media.stl_isolation import (
    FAILURE_MAGIC,
    encode_manifest,
    manifest_for,
)


def _faces(source: MeshInput) -> int:
    return mesh_policy.load_face_budget(f".{source.source_format.value}")


def _require_unchanged(source: MeshInput) -> None:
    try:
        with source.path.open("rb") as stream:
            digest = manifest_for(stream).sha256
    except OSError as exc:
        raise MeshWorkerError(ThumbnailFailureReason.STORAGE) from exc
    if digest != source.sha256:
        raise MeshWorkerError(ThumbnailFailureReason.SOURCE_CHANGED)


def _measured(source: MeshInput) -> MeasuredSource | RefusedSource:
    try:
        _require_unchanged(source)
        bounds = arranged_3mf.bounds(
            source,
            max_faces=_faces(source),
            max_xml_bytes=int(settings.mesh_3mf_max_xml_mb) * 1024 * 1024,
            max_memory_bytes=native_packages.worker_memory_bytes(),
            timeout_seconds=float(settings.mesh_worker_timeout_seconds),
        )
    except MeshWorkerError as exc:
        return {"reason": exc.reason.value}
    return {"minimum": bounds.minimum, "maximum": bounds.maximum}


def _written(request: PackageRequest, destination: Path) -> bytes:
    parts = [
        ArrangedPart(
            MeshInput.of_spec(part["source"]), part["name"], tuple(part["copies"])
        )
        for part in request["parts"]
    ]
    try:
        for source in {part.source for part in parts}:
            _require_unchanged(source)
        arranged_3mf.write(
            destination,
            parts,
            max_faces=max(_faces(part.source) for part in parts),
            max_xml_bytes=arranged_3mf.MAX_XML_BYTES,
            max_memory_bytes=native_packages.worker_memory_bytes(),
            max_output_bytes=request["max_output_bytes"],
            timeout_seconds=float(settings.mesh_worker_timeout_seconds),
        )
        with destination.open("rb") as written:
            return encode_manifest(manifest_for(written))
    except MeshWorkerError as exc:
        return FAILURE_MAGIC + exc.reason.value.encode("ascii")
    except OSError:
        return FAILURE_MAGIC + ThumbnailFailureReason.STORAGE.value.encode("ascii")


def main(argv: list[str]) -> int:
    output = os.fdopen(os.dup(sys.stdout.fileno()), "wb", buffering=0)
    with open(os.devnull, "wb") as sink:
        os.dup2(sink.fileno(), sys.stdout.fileno())
    spec = read_spec(argv)
    if arranged_3mf.MEASURE in spec:
        wanted: MeasureRequest = json.loads(
            Path(spec[arranged_3mf.MEASURE]).read_text()
        )
        sources = [MeshInput.of_spec(source) for source in wanted["measure"]]
        reply = json.dumps([_measured(source) for source in sources]).encode()
    else:
        package: PackageRequest = json.loads(
            Path(spec[arranged_3mf.PACKAGE]).read_text()
        )
        reply = _written(
            package, Path(spec["output_directory"]) / arranged_3mf.OUTPUT_NAME
        )
    output.write(reply)
    output.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
