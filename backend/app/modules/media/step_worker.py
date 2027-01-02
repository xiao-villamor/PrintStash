"""Disposable STEP tessellation worker used by mesh_loading.

This module has no application state. The parent monitors its RSS and timeout,
and only accepts an exported mesh below the configured triangle ceiling.
"""

from __future__ import annotations

import errno
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray


@dataclass(frozen=True)
class StepSolid:
    vertices: NDArray[np.float64]
    faces: NDArray[np.int64]
    source_units: tuple[str, ...]


def read_solid(source: Path, *, triangle_limit: int) -> StepSolid:
    """Read a solid in millimetres inside an already supervised mesh worker."""
    from app.modules.media.worker_bootstrap import WORKER_MARKER

    if os.environ.get(WORKER_MARKER) != str(os.getpid()):
        raise RuntimeError("STEP solids require an isolated mesh worker")

    from app.modules.media.mesh_policy import load_face_budget
    from app.modules.media.step_geometry import StepGeometryError, tessellate

    vertices, faces, evidence = tessellate(
        source, triangle_limit=min(triangle_limit, load_face_budget(".step"))
    )
    if not evidence["valid"] or not evidence["volume_mm3"]:
        raise StepGeometryError("invalid_step")
    return StepSolid(vertices, faces, tuple(evidence["source_units"]))


def main() -> int:
    if len(sys.argv) != 3:
        return 2
    source = Path(sys.argv[1])
    destination = Path(sys.argv[2])
    triangle_limit = int(os.environ["PRINTSTASH_STEP_TRIANGLE_LIMIT"])

    return convert(
        source,
        destination,
        triangle_limit,
        include_brep=os.environ.get("PRINTSTASH_STEP_BREP") == "1",
    )


def convert(
    source: Path, destination: Path, triangle_limit: int, *, include_brep: bool
) -> int:
    if include_brep:
        return _write_brep(source, destination, triangle_limit)

    import cascadio
    import trimesh

    from app.modules.media.step_geometry import LINEAR_DEFLECTION_MM

    # Trimesh's STEP adapter enables OpenCASCADE's parallel pool, ignoring
    # OMP_NUM_THREADS. Thread stacks can exhaust the admitted address space and
    # hang native conversion. Use the same GLB intermediate with serial meshing.
    with tempfile.TemporaryDirectory(prefix="printstash-step-") as temporary:
        converted = Path(temporary) / "converted.glb"
        status = cascadio.step_to_glb(
            str(source),
            str(converted),
            tol_linear=LINEAR_DEFLECTION_MM,
            tol_relative=False,
            use_parallel=False,
        )
        if status != 0:
            return 4
        loaded = trimesh.load_mesh(str(converted), process=False)
    if isinstance(loaded, trimesh.Scene):
        meshes = [
            geometry
            for geometry in loaded.dump()
            if isinstance(geometry, trimesh.Trimesh)
        ]
        if not meshes:
            return 4
        loaded = trimesh.util.concatenate(meshes)
    if not isinstance(loaded, trimesh.Trimesh):
        return 4
    if len(loaded.faces) > triangle_limit:
        return 3
    loaded.export(destination, file_type="glb")
    return 0


def _write_brep(source: Path, destination: Path, triangle_limit: int) -> int:
    import json

    import numpy as np

    from app.modules.media.step_geometry import StepGeometryError, tessellate

    try:
        vertices, faces, evidence = tessellate(source, triangle_limit=triangle_limit)
        np.savez(destination, vertices=vertices, faces=faces)
        destination.with_suffix(".json").write_text(
            json.dumps(evidence, allow_nan=False)
        )
        return 0
    except ImportError:
        return 7
    except StepGeometryError as exc:
        return 3 if str(exc) == "geometry_work_limit" else 4
    except MemoryError:
        raise
    except OSError as exc:
        if exc.errno == errno.ENOMEM:
            raise
        return 4
    except Exception:
        return 4


if __name__ == "__main__":
    raise SystemExit(main())
