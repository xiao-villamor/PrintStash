"""One bounded secondary batch in a supervised native worker."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

from printstash_core.mesh.similarity.budgets import MAX_ANALYSIS_FACES

from app.core.config import settings
from app.modules.media import mesh_policy, preview_views
from app.modules.media.geometry_analysis import _load
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import (
    MeshWorkerError,
    read_spec,
    worker_appearance,
)
from app.modules.media.mesh_resources import load_3mf_within_ram
from app.modules.media.preview_contracts import Matrix
from app.modules.media.preview_views import render_views
from app.modules.media.stl_isolation import FileIdentity, manifest_for


def face_limit() -> int:
    """Generated views follow the shared triangle ceiling, never a stricter one."""
    return min(int(settings.mesh_max_render_triangles), MAX_ANALYSIS_FACES)


def produce(
    path: Path,
    file_type: str,
    source_sha256: str,
    directory: Path,
    progress: Callable[[int, int], None] | None = None,
    *,
    width: int,
    recipe: int = 1,
    include_poles: bool = False,
    planar_cover: Matrix | None = None,
) -> bytes:
    identity = FileIdentity.of(path.stat())
    # The same size and triangle ceilings as every other mesh path.
    if mesh_policy.exceeds_cap(path, file_type=file_type):
        raise MeshWorkerError(ThumbnailFailureReason.RESOURCE_LIMIT)
    with path.open("rb") as source:
        if manifest_for(source).sha256 != source_sha256:
            raise MeshWorkerError(ThumbnailFailureReason.SOURCE_CHANGED)
    limit = face_limit()
    with mesh_policy.render_admission():
        prepared = (
            # The admitted claim is weighted by the 3MF reader that can read the
            # package; only the reader-aware loader derives the same face budget.
            load_3mf_within_ram(path)
            if file_type == "3mf"
            else _load(path, file_type, triangle_cap=limit, include_brep=False)
        )
        # The loader may offer a sampled oversized STL for AI; galleries never do.
        from app.modules.media.mesh_facts import CompleteGeometry

        if not isinstance(prepared.geometry, CompleteGeometry):
            raise MeshWorkerError(ThumbnailFailureReason.RESOURCE_LIMIT)
        manifest, images = render_views(
            prepared.whole_mesh,
            source_sha256=source_sha256,
            max_faces=limit,
            width=width,
            progress=progress,
            planar_cover=planar_cover,
            recipe=recipe,
            include_poles=include_poles,
        )
    if FileIdentity.of(path.stat()) != identity:
        raise MeshWorkerError(ThumbnailFailureReason.SOURCE_CHANGED)
    with (directory / "views.bin").open("xb") as destination:
        for image in images:
            destination.write(image)
        destination.flush()
        os.fsync(destination.fileno())
    return manifest.model_dump_json().encode()


EXPECTED_FAILURES = (MeshWorkerError, *preview_views.RENDER_FAILURES)


def failure_reason(exc: Exception) -> ThumbnailFailureReason:
    """The closed reason reported for one of ``EXPECTED_FAILURES``."""
    if isinstance(exc, MeshWorkerError):
        return exc.reason
    return preview_views.failure_reason(exc)


def main(argv: list[str]) -> int:
    output = os.fdopen(os.dup(sys.stdout.fileno()), "wb", buffering=0)
    with open(os.devnull, "wb") as sink:
        os.dup2(sink.fileno(), sys.stdout.fileno())
    spec = read_spec(argv)

    def report_progress(done: int, total: int) -> None:
        output.write(f"P:{done}:{total}\n".encode())

    try:
        with worker_appearance(spec):
            payload = produce(
                Path(spec["path"]),
                spec["file_type"],
                spec["expected_sha256"],
                Path(spec["output_directory"]),
                progress=report_progress,
                width=spec["width"],
                recipe=spec["recipe"],
                include_poles=spec["include_poles"],
                planar_cover=spec.get("planar_cover"),
            )
    except EXPECTED_FAILURES as exc:
        payload = b"FAIL" + failure_reason(exc).value.encode()
    output.write(payload)
    output.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
