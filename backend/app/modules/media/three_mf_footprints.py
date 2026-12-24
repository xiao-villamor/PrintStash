"""How much of the XY plane an object of a 3MF build covers.

An object's origin need not lie on the object: a slicer keeps the origin where
it was when parts are moved, cut or added. Only the vertices, taken through
every component and item transform, say where the object stands.

Parts are streamed in windows and reduced to minima and maxima, so memory does
not grow with the mesh. Anything these rules cannot read with certainty raises
:class:`UnmeasurableFootprint`; a caller must not read that as "elsewhere".
"""

from __future__ import annotations

import re
import zipfile
import zlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from app.core.native_settings import settings
from app.modules.media import three_mf_package as package

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

MAX_COMPONENT_DEPTH = 64
MAX_PLACED_MESHES = 4096
MAX_PLACED_VERTICES = 64_000_000
_TAG = re.compile(
    rb"<(?:([A-Za-z_][\w.-]*):)?(model|object|component|item)(?=[\s/>])([^>]*)>"
)
_OBJECT = re.compile(rb"<(?:[A-Za-z_][\w.-]*:)?object(?=[\s/>])([^>]*)>")
_VERTEX = re.compile(
    rb'<(?:[A-Za-z_][\w.-]*:)?vertex\s+x="([^"]{1,64})"\s+y="([^"]{1,64})"'
    rb'\s+z="([^"]{1,64})"'
)


class UnmeasurableFootprint(Exception):
    """An object's extent cannot be established within the reader's bounds."""


@dataclass(frozen=True)
class BuildInstance:
    """The ``index``-th item of the build that places one root object."""

    object_id: int
    index: int


@dataclass(frozen=True)
class Footprint:
    """The bounding rectangle of an object in the build, in millimetres."""

    min_x: float
    min_y: float
    max_x: float
    max_y: float


@dataclass(frozen=True)
class _Reference:
    part: str
    object_id: int
    transform: NDArray[np.float64]


@dataclass
class _Structure:
    unit: float
    components: dict[int, list[_Reference]] = field(default_factory=dict)
    items: dict[int, list[_Reference]] = field(default_factory=dict)


@dataclass(frozen=True)
class _PlacedMesh:
    instance: BuildInstance
    transform: NDArray[np.float64]


def measure(
    archive: zipfile.ZipFile, instances: frozenset[BuildInstance]
) -> dict[BuildInstance, Footprint]:
    """The footprint of every one of *instances*."""
    try:
        return _Reader(archive).measure(instances)
    except (
        package.Ambiguous,
        zipfile.BadZipFile,
        zlib.error,
        EOFError,
        ValueError,
        OverflowError,
    ) as exc:
        raise UnmeasurableFootprint(str(exc)) from exc


class _Reader:
    def __init__(self, archive: zipfile.ZipFile) -> None:
        self._archive = archive
        self._entries, models = package.model_parts(
            archive, max_model_bytes=package.MAX_ARCHIVE_BYTES
        )
        self._models = frozenset(models)
        self._root = package.root_part(archive, self._entries, models)
        self._structures: dict[str, _Structure] = {}
        self._bytes_left = settings.mesh_3mf_max_xml_mb * 1024 * 1024

    def measure(
        self, instances: frozenset[BuildInstance]
    ) -> dict[BuildInstance, Footprint]:
        import numpy as np

        meshes: dict[str, dict[int, list[_PlacedMesh]]] = {}
        placed = 0
        items = self._structure(self._root).items
        for instance in instances:
            references = items.get(instance.object_id, [])
            if instance.index >= len(references):
                raise UnmeasurableFootprint("instance outside the build")
            pending = [(references[instance.index], 1)]
            while pending:
                reference, depth = pending.pop()
                structure = self._structure(reference.part)
                if reference.object_id not in structure.components:
                    raise UnmeasurableFootprint("missing object")
                children = structure.components[reference.object_id]
                placed += max(len(children), 1)
                if depth > MAX_COMPONENT_DEPTH or placed > MAX_PLACED_MESHES:
                    raise UnmeasurableFootprint("component limits")
                pending.extend(
                    (
                        _Reference(
                            child.part,
                            child.object_id,
                            reference.transform @ child.transform,
                        ),
                        depth + 1,
                    )
                    for child in children
                )
                if not children:
                    meshes.setdefault(reference.part, {}).setdefault(
                        reference.object_id, []
                    ).append(_PlacedMesh(instance, reference.transform))
        corners = {
            instance: (np.full(2, np.inf), np.full(2, -np.inf))
            for instance in instances
        }
        self._reduce(meshes, corners)
        footprints = {}
        for instance, (low, high) in corners.items():
            if not (np.isfinite(low).all() and np.isfinite(high).all()):
                raise UnmeasurableFootprint("object without finite geometry")
            footprints[instance] = Footprint(
                float(low[0]), float(low[1]), float(high[0]), float(high[1])
            )
        return footprints

    def _reduce(
        self,
        meshes: dict[str, dict[int, list[_PlacedMesh]]],
        corners: dict[BuildInstance, tuple[NDArray[np.float64], NDArray[np.float64]]],
    ) -> None:
        import numpy as np

        vertices_left = MAX_PLACED_VERTICES
        for part, objects in meshes.items():
            unit = self._structure(part).unit
            current: int | None = None
            for window in package.text_windows(self._archive, self._entries[part]):
                starts = list(_OBJECT.finditer(window))
                ends = [match.start() for match in starts] + [len(window)]
                segments = [(current, 0, ends[0])]
                for match, end in zip(starts, ends[1:], strict=True):
                    current = package.object_id(
                        package.attributes(match.group(1)).get((None, b"id"))
                    )
                    segments.append((current, match.end(), end))
                for object_id, start, end in segments:
                    placed = objects.get(object_id) if object_id is not None else None
                    if placed is None:
                        continue
                    rows = _VERTEX.findall(window, start, end)
                    if len(rows) != window.count(b"vertex", start, end):
                        raise UnmeasurableFootprint("unreadable vertices")
                    if not rows:
                        continue
                    vertices_left -= len(rows) * len(placed)
                    if vertices_left < 0:
                        raise UnmeasurableFootprint("vertex limit")
                    points = np.array(rows).astype(np.float64) * unit
                    for mesh in placed:
                        low, high = corners[mesh.instance]
                        at = points @ mesh.transform[:2, :3].T + mesh.transform[:2, 3]
                        np.minimum(low, at.min(axis=0), out=low)
                        np.maximum(high, at.max(axis=0), out=high)

    def _structure(self, part: str) -> _Structure:
        if part not in self._structures:
            if part not in self._models:
                raise UnmeasurableFootprint("missing part")
            self._bytes_left -= self._entries[part].file_size
            if self._bytes_left < 0:
                raise UnmeasurableFootprint("part limits")
            self._structures[part] = self._read_structure(part)
        return self._structures[part]

    def _read_structure(self, part: str) -> _Structure:
        structure: _Structure | None = None
        prefixes: frozenset[bytes] = frozenset()
        children: list[_Reference] | None = None
        for window in package.markup_windows(self._archive, self._entries[part]):
            if package.declares_dtd(window):
                raise UnmeasurableFootprint("document type")
            for match in _TAG.finditer(window):
                prefix, tag, raw = match.groups()
                attrs = package.attributes(raw)
                if tag == b"model":
                    model = package.model_element(prefix, attrs)
                    if structure is not None or model.unit not in package.UNITS:
                        raise UnmeasurableFootprint("model element")
                    structure = _Structure(package.UNITS[model.unit])
                    prefixes = model.production_prefixes
                    continue
                if structure is None:
                    raise UnmeasurableFootprint("content before the model")
                if tag == b"object":
                    object_id = package.object_id(attrs.get((None, b"id")))
                    if object_id in structure.components:
                        raise UnmeasurableFootprint("duplicate object")
                    children = structure.components[object_id] = []
                    continue
                reference = _Reference(
                    package.referenced_part(part, attrs, prefixes),
                    package.object_id(attrs.get((None, b"objectid"))),
                    _transform(attrs.get((None, b"transform")), structure.unit),
                )
                if tag == b"item":
                    structure.items.setdefault(reference.object_id, []).append(
                        reference
                    )
                elif children is None:
                    raise UnmeasurableFootprint("component outside an object")
                else:
                    children.append(reference)
        if structure is None:
            raise UnmeasurableFootprint("part without a model")
        return structure


def _transform(raw: bytes | None, unit: float) -> NDArray[np.float64]:
    """A 3MF affine transform as a column-vector matrix, in millimetres."""
    import numpy as np

    matrix = np.eye(4)
    if raw is not None:
        values = [float(value) for value in raw.split()]
        if len(values) != 12:
            raise UnmeasurableFootprint("transform")
        matrix[:3, :] = np.array(values).reshape((4, 3)).T
        matrix[:3, 3] *= unit
    return matrix
