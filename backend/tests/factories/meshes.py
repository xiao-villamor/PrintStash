"""Closed boxes as STL and a strict reading of an exported 3MF."""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass

from tests.factories.content import binary_stl_facets
from tests.factories.geometry import CORE_NS

_NS = {"m": CORE_NS}
_BOX_FACES = (
    (0, 2, 1),
    (0, 3, 2),
    (4, 5, 6),
    (4, 6, 7),
    (0, 1, 5),
    (0, 5, 4),
    (1, 2, 6),
    (1, 6, 5),
    (2, 3, 7),
    (2, 7, 6),
    (3, 0, 4),
    (3, 4, 7),
)


def box_stl(
    width: float,
    depth: float,
    height: float,
    *,
    origin: tuple[float, float, float] = (0, 0, 0),
) -> bytes:
    """A closed box whose lowest corner is ``origin``."""
    x, y, z = origin
    corners = [
        (x + across, y + along, z + up)
        for up in (0, height)
        for across, along in ((0, 0), (width, 0), (width, depth), (0, depth))
    ]
    return binary_stl_facets(
        [tuple(corners[index] for index in face) for face in _BOX_FACES]
    )


@dataclass(frozen=True)
class ExportedItem:
    """One build item: the object it places and its box on the bed."""

    name: str
    minimum: tuple[float, float, float]
    maximum: tuple[float, float, float]

    @property
    def size(self) -> tuple[float, ...]:
        return tuple(
            round(high - low, 3)
            for low, high in zip(self.minimum, self.maximum, strict=True)
        )


def exported_items(package: bytes) -> list[ExportedItem]:
    """The build of an export whose parts are single meshes, placed on the bed."""
    root = ET.fromstring(zipfile.ZipFile(io.BytesIO(package)).read("3D/3dmodel.model"))
    assert root.get("unit") == "millimeter"
    objects = {}
    for node in root.iterfind("m:resources/m:object", _NS):
        vertices = [
            tuple(float(vertex.attrib[axis]) for axis in "xyz")
            for vertex in node.iterfind("m:mesh/m:vertices/m:vertex", _NS)
        ]
        objects[node.attrib["id"]] = (node.attrib["name"], vertices)
    items = []
    for item in root.iterfind("m:build/m:item", _NS):
        name, vertices = objects[item.attrib["objectid"]]
        cells = [
            float(cell)
            for cell in item.get("transform", "1 0 0 0 1 0 0 0 1 0 0 0").split()
        ]
        placed = [
            tuple(
                sum(vertex[row] * cells[row * 3 + axis] for row in range(3))
                + cells[9 + axis]
                for axis in range(3)
            )
            for vertex in vertices
        ]
        xs, ys, zs = zip(*placed, strict=True)
        items.append(
            ExportedItem(name, (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs)))
        )
    return items
