"""Several meshes in one 3MF, from the native writer (``printstash_native``).

:func:`measure` reads the bounds of each source, so the caller can lay them
out; :func:`prepare` writes the arranged package. Both run in the supervised
worker ``arranged_3mf_worker`` and share the reader, limits and refusals of
the canonical writer, which ``canonical_3mf`` describes. The output has no
Python fallback: without a compatible module it is unavailable.
"""

from __future__ import annotations

import json
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import ModuleType
from typing import BinaryIO, TypedDict

from app.modules.media import mesh_isolation, native_packages
from app.modules.media.canonical_3mf import SourceFormat, failure_reason
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError
from app.modules.media.native_budget import GeometryWork, MeshSource
from app.modules.media.native_entry import NativeEntry
from app.modules.media.stl_isolation import decode_manifest

WRITER = NativeEntry("arranged_3mf", "ARRANGED_3MF_ABI", 1)
WORKER = "app.modules.media.arranged_3mf_worker"
OUTPUT_NAME = "arranged.3mf"
MEASURE = "measure_request"
PACKAGE = "package_request"
MAX_XML_BYTES = 512 * 1024 * 1024

Point = tuple[float, float, float]
Row = tuple[float, float, float, float]
Transform = tuple[Row, Row, Row]


class SourceSpec(TypedDict):
    path: str
    source_format: str
    sha256: str


class MeasureRequest(TypedDict):
    measure: list[SourceSpec]


class PartSpec(TypedDict):
    source: SourceSpec
    name: str
    copies: Sequence[Transform]


class PackageRequest(TypedDict):
    parts: list[PartSpec]
    max_output_bytes: int


class MeasuredSource(TypedDict):
    minimum: Point
    maximum: Point


class RefusedSource(TypedDict):
    reason: str


@dataclass(frozen=True)
class MeshInput:
    path: Path
    source_format: SourceFormat
    sha256: str

    def as_spec(self) -> SourceSpec:
        return {
            "path": str(self.path.absolute()),
            "source_format": self.source_format.value,
            "sha256": self.sha256,
        }

    @classmethod
    def of_spec(cls, spec: SourceSpec) -> MeshInput:
        return cls(
            Path(spec["path"]), SourceFormat(spec["source_format"]), spec["sha256"]
        )


@dataclass(frozen=True)
class MeshBounds:
    minimum: Point
    maximum: Point


@dataclass(frozen=True)
class ArrangedPart:
    """One object of the package: a mesh, its name and a transform per copy."""

    source: MeshInput
    name: str
    copies: tuple[Transform, ...]


def available() -> bool:
    return WRITER.available()


def _refused(module: ModuleType, exc: Exception) -> MeshWorkerError:
    if isinstance(exc, module.Canonical3mfError):
        return MeshWorkerError(failure_reason(*exc.args))
    return MeshWorkerError(ThumbnailFailureReason.STORAGE)


def _module() -> ModuleType:
    module = WRITER.module()
    if module is None:
        raise MeshWorkerError(ThumbnailFailureReason.UNSUPPORTED_FORMAT)
    return module


def bounds(
    source: MeshInput,
    *,
    max_faces: int,
    max_xml_bytes: int,
    max_memory_bytes: int,
    timeout_seconds: float,
) -> MeshBounds:
    """The bounds of what ``source`` places; runs inside the worker."""
    module = _module()
    try:
        minimum, maximum = module.mesh_bounds(
            str(source.path),
            source.source_format.value,
            max_faces=max_faces,
            max_xml_bytes=max_xml_bytes,
            max_memory_bytes=max_memory_bytes,
            timeout_ns=int(timeout_seconds * 1e9),
        )
    except (module.Canonical3mfError, OSError) as exc:
        raise _refused(module, exc) from exc
    return MeshBounds(tuple(minimum), tuple(maximum))


def write(
    destination: Path,
    parts: Sequence[ArrangedPart],
    *,
    max_faces: int,
    max_xml_bytes: int,
    max_memory_bytes: int,
    max_output_bytes: int,
    timeout_seconds: float,
) -> None:
    """Write ``parts`` to the new file ``destination``; runs inside the worker."""
    module = _module()
    try:
        module.arranged_3mf(
            str(destination),
            [
                (
                    str(part.source.path),
                    part.source.source_format.value,
                    part.name,
                    list(part.copies),
                )
                for part in parts
            ],
            max_faces=max_faces,
            max_xml_bytes=max_xml_bytes,
            max_memory_bytes=max_memory_bytes,
            max_output_bytes=max_output_bytes,
            timeout_ns=int(timeout_seconds * 1e9),
        )
    except (module.Canonical3mfError, OSError) as exc:
        raise _refused(module, exc) from exc


def _mesh_sources(sources: Sequence[MeshInput]) -> tuple[MeshSource, ...]:
    return tuple(
        MeshSource(source.path, f".{source.source_format.value}") for source in sources
    )


@contextmanager
def _request(
    workspace: Path, step: str, request: MeasureRequest | PackageRequest
) -> Generator[dict[str, str]]:
    """Pass ``request`` by file: a full bed outgrows one command argument."""
    with NamedTemporaryFile("w", dir=workspace, suffix=".json") as file:
        json.dump(request, file)
        file.flush()
        yield {step: file.name}


def measure(
    sources: Sequence[MeshInput], *, workspace: Path
) -> list[MeshBounds | ThumbnailFailureReason]:
    """The bounds of each source, or why that one source was refused."""
    if not available():
        raise MeshWorkerError(ThumbnailFailureReason.UNSUPPORTED_FORMAT)
    with (
        _request(
            workspace, MEASURE, {"measure": [source.as_spec() for source in sources]}
        ) as spec,
        mesh_isolation.prepared_worker_result(
            WORKER,
            spec,
            workspace=workspace,
            sources=_mesh_sources(sources),
            work=GeometryWork(),
        ) as (reply, _directory),
    ):
        measured: list[MeasuredSource | RefusedSource] = json.loads(reply.payload)
    if len(measured) != len(sources):
        raise MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED)
    return [
        ThumbnailFailureReason(entry["reason"])
        if "reason" in entry
        else MeshBounds(tuple(entry["minimum"]), tuple(entry["maximum"]))
        for entry in measured
    ]


@contextmanager
def prepare(
    parts: Sequence[ArrangedPart], *, workspace: Path, output_bytes: int
) -> Generator[BinaryIO]:
    """Write ``parts`` in a supervised worker and hold the package open.

    The caller reserves ``output_bytes`` of disk; the writer stops there.
    """
    if not available():
        raise MeshWorkerError(ThumbnailFailureReason.UNSUPPORTED_FORMAT)
    request: PackageRequest = {
        "parts": [
            {
                "source": part.source.as_spec(),
                "name": part.name,
                "copies": part.copies,
            }
            for part in parts
        ],
        "max_output_bytes": output_bytes,
    }
    with (
        _request(workspace, PACKAGE, request) as spec,
        mesh_isolation.prepared_worker_result(
            WORKER,
            spec,
            workspace=workspace,
            sources=_mesh_sources([part.source for part in parts]),
            work=GeometryWork(),
            reply_limit=native_packages.MANIFEST_REPLY_BYTES,
        ) as (reply, directory),
        native_packages.verified_package(
            directory / OUTPUT_NAME,
            decode_manifest(reply.payload),
            output_bytes=output_bytes,
        ) as (stream, _identity),
    ):
        yield stream
