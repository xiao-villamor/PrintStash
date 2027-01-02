"""Disposable mesh worker. Only bounded JSON and generated binary parts may leave."""

from __future__ import annotations

import errno
import os
import sys
import zipfile
from pathlib import Path

from printstash_core.mesh.similarity import GeometryError

from app.core.errors import OperationError


def _read(source: Path, kind: str, expected: str, output: Path) -> bytes:
    from app.modules.media.stl_isolation import manifest_for
    from app.modules.slicing import imports_mesh
    from app.modules.slicing.imports import MAX_MANIFEST_BYTES, Refusal
    from app.schemas.slicing import MAX_SOURCE_BYTES

    with source.open("rb") as stream:
        original = manifest_for(stream)
    if original.sha256 != expected:
        raise Refusal.STALE.error()
    if original.size > MAX_SOURCE_BYTES:
        raise Refusal.LIMIT.error()
    parts = imports_mesh.Parts(output)
    if kind == "step":
        project = imports_mesh.step_project(source, expected, parts)
    elif kind == "3mf":
        from app.modules.slicing.imports_project import read_project

        project = read_project(source, expected, parts)
    else:
        raise Refusal.UNSUPPORTED.error()
    payload = project.model_dump_json().encode()
    if len(payload) > MAX_MANIFEST_BYTES:
        raise Refusal.LIMIT.error()
    return payload


def _reply(source: Path, kind: str, expected: str, output: Path) -> bytes:
    from app.modules.media import three_mf_plates, three_mf_profile
    from app.modules.media.step_geometry import StepGeometryError
    from app.modules.media.three_mf_scene import Unsupported3MFCapability
    from app.modules.slicing.imports import Refusal

    try:
        return _read(source, kind, expected, output)
    except OperationError as exc:
        return Refusal(exc.code).value.encode()
    except MemoryError, RecursionError:
        return Refusal.LIMIT.value.encode()
    except ImportError:
        return Refusal.UNAVAILABLE.value.encode()
    except Unsupported3MFCapability:
        return Refusal.UNSUPPORTED.value.encode()
    except (GeometryError, StepGeometryError) as exc:
        if str(exc).endswith("_limit"):
            return Refusal.LIMIT.value.encode()
        return Refusal.INVALID.value.encode()
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            return Refusal.CAPACITY.value.encode()
        return Refusal.INVALID.value.encode()
    except (
        ValueError,
        ArithmeticError,
        RuntimeError,
        zipfile.BadZipFile,
        three_mf_plates.PlateLayoutError,
        three_mf_profile.ProfileError,
    ):
        return Refusal.INVALID.value.encode()


def main(argv: list[str]) -> int:
    import resource

    with os.fdopen(os.dup(sys.stdout.fileno()), "wb") as channel:
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
        from app.modules.media import mesh_isolation
        from app.schemas.slicing import MAX_SOURCE_BYTES

        spec = mesh_isolation.read_spec(argv)
        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        cap = min(
            value
            for value in (soft, hard, MAX_SOURCE_BYTES)
            if value != resource.RLIM_INFINITY
        )
        resource.setrlimit(resource.RLIMIT_FSIZE, (cap, cap))
        payload = _reply(
            Path(spec["path"]),
            spec["format"],
            spec["sha256"],
            Path(spec["output_directory"]),
        )
        channel.write(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
