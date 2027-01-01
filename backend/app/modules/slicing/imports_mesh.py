"""Write deterministic millimetre geometry in the editor's centred STL frame."""

from __future__ import annotations

import hashlib
import re
import struct
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from printstash_core.mesh.similarity.fingerprint import (
    FingerprintBudget,
    validate_mesh_arrays,
)

from app.modules.media import step_geometry
from app.modules.slicing.imports import (
    ImportManifest,
    ImportPart,
    ImportPlate,
    ImportWarning,
    Refusal,
)
from app.schemas.slicing import (
    MAX_OBJECTS,
    MAX_PLATE_BYTES,
    MAX_PLATE_TRIANGLES,
    MAX_SOURCE_BYTES,
    PlateObject,
)

type Vertices = NDArray[np.float64]
type Faces = NDArray[np.int64]
_FACET = np.dtype([("n", "<f4", (3,)), ("points", "<f4", (3, 3)), ("attribute", "<u2")])


@dataclass(frozen=True)
class Bounds:
    low: Vertices
    high: Vertices

    @property
    def center(self) -> Vertices:
        return (self.high + self.low) / 2

    @property
    def size(self) -> Vertices:
        return self.high - self.low


def bounds(vertices: Vertices, faces: Faces) -> Bounds:
    points = vertices[np.unique(faces)]
    extent = Bounds(points.min(axis=0), points.max(axis=0))
    if (
        not np.isfinite(points).all()
        or np.abs(points).max() > 1_000_000
        or extent.size.min() <= 0
        or extent.size.max() > 10_000
    ):
        raise Refusal.INVALID.error()
    return extent


def _encode(vertices: Vertices, faces: Faces, extent: Bounds) -> bytes:
    points = (vertices - extent.center).astype("<f4")
    points[np.abs(points) < 1e-9] = 0
    data = np.zeros(len(faces), dtype=_FACET)
    for offset in range(0, len(faces), 32_768):
        batch = data[offset : offset + 32_768]
        triangles = points[faces[offset : offset + len(batch)]]
        normals = np.cross(
            triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]
        )
        lengths = np.linalg.norm(normals, axis=1)
        if not np.isfinite(lengths).all() or np.any(lengths == 0):
            raise Refusal.INVALID.error()
        batch["n"] = normals / lengths[:, None]
        batch["points"] = triangles
    return struct.pack("<80sI", b"PrintStash mm", len(faces)) + data.tobytes()


class Parts:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.parts: list[ImportPart] = []
        self.remaining = MAX_PLATE_TRIANGLES
        self.remaining_bytes = MAX_PLATE_BYTES

    def write(self, name: str, vertices: Vertices, faces: Faces) -> tuple[int, Bounds]:
        if len(faces) > self.remaining or 84 + 50 * len(faces) > MAX_SOURCE_BYTES:
            raise Refusal.LIMIT.error()
        self.remaining -= len(faces)
        extent = bounds(vertices, faces)
        data = _encode(vertices, faces, extent)
        digest = hashlib.sha256(data).hexdigest()
        for index, part in enumerate(self.parts):
            if part.sha256 == digest:
                return index, extent
        if len(self.parts) >= MAX_OBJECTS or len(data) > self.remaining_bytes:
            raise Refusal.LIMIT.error()
        index = len(self.parts)
        with (self.directory / f"{index}.stl").open("xb") as stream:
            stream.write(data)
        self.remaining_bytes -= len(data)
        width, depth, height = extent.size
        self.parts.append(
            ImportPart(
                name=name,
                width=float(width),
                depth=float(depth),
                height=float(height),
                size_bytes=len(data),
                triangles=len(faces),
                sha256=digest,
            )
        )
        return index, extent


def step_project(source: Path, sha256: str, parts: Parts) -> ImportManifest:
    with source.open("rb") as stream:
        payload = stream.read(MAX_SOURCE_BYTES + 1)
        if len(payload) > MAX_SOURCE_BYTES:
            raise Refusal.LIMIT.error()
        if not payload.lstrip().startswith(b"ISO-10303-21;") or b"\x00" in payload:
            raise Refusal.INVALID.error()
        if re.search(
            rb"\b(?:EXTERNAL_SOURCE|EXTERNALLY_DEFINED_ITEM|REFERENCE|ANCHOR)\s*[(;]",
            payload,
            re.IGNORECASE,
        ):
            raise Refusal.UNSUPPORTED.error()
        del payload
    vertices, faces, evidence = step_geometry.tessellate(
        source, triangle_limit=min(MAX_PLATE_TRIANGLES, (MAX_SOURCE_BYTES - 84) // 50)
    )
    labels = {unit.lower() for unit in evidence["source_units"]}
    if len(labels) != 1 or not labels <= {
        "millimetre",
        "millimeter",
        "metre",
        "meter",
        "inch",
        "foot",
        "centimetre",
        "centimeter",
        "micrometre",
        "micrometer",
    }:
        raise Refusal.UNSUPPORTED.error()
    if not evidence["valid"] or not evidence["volume_mm3"]:
        raise Refusal.INVALID.error()
    validate_mesh_arrays(vertices, faces, FingerprintBudget())
    index, _ = parts.write("STEP", vertices, faces)
    item = PlateObject(source=index, x=0, y=0, rx=0, ry=0, rz=0, scale=100)
    return ImportManifest(
        format="step",
        source_sha256=sha256,
        units=next(iter(labels)),
        printer_model=None,
        nozzle_mm=None,
        process=None,
        filaments=(),
        settings={},
        parts=tuple(parts.parts),
        plates=(ImportPlate(number=1, name=None, objects=(item,), settings={}),),
        warnings=(ImportWarning.STEP,),
        requires_confirmation=True,
    )
