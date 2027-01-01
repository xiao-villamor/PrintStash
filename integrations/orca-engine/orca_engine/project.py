"""Write a new single-plate 3MF from oriented triangles and typed part settings."""

import io
import json
import struct
from array import array
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TextIO
from xml.etree import ElementTree as XML
from zipfile import ZIP_DEFLATED, ZipFile

from . import VERSION
from .options import Kind, Modifier, Options, Paint
from .palette import Palette, flush_settings
from .profiles import Profile, Rectangle

_TYPES = (
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    "</Types>"
)
_RELS = (
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel" Target="/3D/3dmodel.model"/>'
    "</Relationships>"
)
_HEADER = (
    '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
    'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021">'
    '<metadata name="Application">PrintStash</metadata>'
    f'<metadata name="OrcaSlicer">{VERSION}</metadata>'
    '<metadata name="BambuStudio:3mfVersion">1</metadata><resources>'
)
_SUBTYPES = {
    Kind.MODIFIER: "modifier_part",
    Kind.NEGATIVE: "negative_part",
    Kind.ENFORCER: "support_enforcer",
    Kind.BLOCKER: "support_blocker",
}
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


def _project_settings(profile: Profile, palette: Palette) -> dict:
    machine = profile.machine
    result = {
        "printer_settings_id": machine["name"],
        "print_settings_id": profile.process["name"],
        "filament_settings_id": [slot.profile.filament["name"] for slot in palette]
        or [profile.filament["name"]],
        "curr_bed_type": profile.process.get("curr_bed_type", "Cool Plate"),
        **{
            k: machine[k]
            for k in (
                "printer_model",
                "nozzle_diameter",
                "printable_area",
                "printable_height",
                "bed_exclude_area",
                "extruder_offset",
                "printer_variant",
                "single_extruder_multi_material",
            )
            if k in machine
        },
    }
    if palette:
        result["filament_colour"] = [slot.color for slot in palette]
    if len(palette) > 1:
        result.update(flush_settings(len(palette)))
    return result


def _metadata(node: XML.Element, **values: str | int) -> None:
    for key, value in values.items():
        XML.SubElement(node, "metadata", key=key, value=str(value))


def _box_mesh(box: Modifier) -> array:
    left, right = box.x - box.width / 2, box.x + box.width / 2
    front, back = box.y - box.depth / 2, box.y + box.depth / 2
    vertices = [
        (x, y, z)
        for z in (box.z - box.height / 2, box.z + box.height / 2)
        for x, y in ((left, front), (right, front), (right, back), (left, back))
    ]
    return array("f", (n for face in _BOX_FACES for i in face for n in vertices[i]))


def _paint(ranges: tuple[Paint, ...], attribute: str) -> Iterator[str]:
    cursor = 0
    for region in ranges:
        while cursor < region.first:
            yield ""
            cursor += 1
        value = f' {attribute}="{region.code}"'
        while cursor <= region.last:
            yield value
            cursor += 1
    while True:
        yield ""


def _mesh(
    writer: TextIO,
    positions: array,
    dx: float,
    dy: float,
    dz: float,
    options: Options | None,
) -> None:
    indices = array("I")
    vertices: dict[tuple[float, float, float], int] = {}
    writer.write("<mesh><vertices>")
    for point in struct.iter_unpack("=fff", positions):
        index = vertices.setdefault(point, len(vertices))
        indices.append(index)
    writer.writelines(
        f'<vertex x="{x + dx:.10g}" y="{y + dy:.10g}" z="{z + dz:.10g}"/>'
        for x, y, z in vertices
    )
    writer.write("</vertices><triangles>")
    supports = _paint(options.supports if options else (), "paint_supports")
    colors = _paint(options.colors if options else (), "paint_color")
    writer.writelines(
        f'<triangle v1="{a}" v2="{b}" v3="{c}"{next(supports)}{next(colors)}/>'
        for a, b, c in struct.iter_unpack("=III", indices)
    )
    writer.write("</triangles></mesh>")


class Project:
    def __init__(self, writer: TextIO):
        self.writer = writer
        self.build = XML.Element("build")
        self.config = XML.Element("config")
        self.plate = XML.Element("plate")
        _metadata(self.plate, plater_id=1, plater_name="PrintStash", locked="false")
        self.next_id = 1

    def add(
        self,
        index: int,
        options: Options,
        positions: array,
        low: list[float],
        bounds: Rectangle,
    ) -> None:
        label = f"object-{index}.stl"
        parent = self.next_id + 1 + len(options.modifiers)
        components = XML.Element("components")
        record = XML.SubElement(self.config, "object", id=str(parent), auto_drop="1")
        _metadata(record, name=label, extruder=options.filament, **options.overrides)
        for part in (None, *options.modifiers):
            key = str(self.next_id)
            self.next_id += 1
            self.writer.write(f'<object id="{key}" type="model">')
            if part is None:
                _mesh(
                    self.writer,
                    positions,
                    -low[0] - bounds.width / 2,
                    -low[1] - bounds.depth / 2,
                    -low[2],
                    options,
                )
                subtype = "normal_part"
            else:
                _mesh(self.writer, _box_mesh(part), 0, 0, 0, None)
                subtype = _SUBTYPES[part.kind]
            self.writer.write("</object>")
            XML.SubElement(components, "component", objectid=key)
            config = XML.SubElement(record, "part", id=key, subtype=subtype)
            _metadata(config, name=label, **(part.overrides if part else {}))
        self.writer.write(
            f'<object id="{parent}" type="model">{XML.tostring(components, encoding="unicode")}</object>'
        )
        self.next_id += 1
        x, y = bounds.left + bounds.width / 2, bounds.front + bounds.depth / 2
        XML.SubElement(
            self.build,
            "item",
            objectid=str(parent),
            transform=f"1 0 0 0 1 0 0 0 1 {x} {y} 0",
            printable="1",
        )
        _metadata(
            XML.SubElement(self.plate, "model_instance"),
            object_id=parent,
            instance_id=0,
            identify_id=parent + 10,
        )


@contextmanager
def project_writer(
    path: Path, profile: Profile, palette: Palette
) -> Generator[Project, None, None]:
    with ZipFile(
        path, "x", compression=ZIP_DEFLATED, compresslevel=2, allowZip64=False
    ) as archive:
        archive.writestr("[Content_Types].xml", _TYPES)
        archive.writestr("_rels/.rels", _RELS)
        with (
            archive.open("3D/3dmodel.model", "w") as stream,
            io.TextIOWrapper(stream, encoding="utf-8") as writer,
        ):
            project = Project(writer)
            writer.write(_HEADER)
            yield project
            writer.write("</resources>")
            writer.write(XML.tostring(project.build, encoding="unicode"))
            writer.write("</model>")
        project.config.append(project.plate)
        archive.writestr(
            "Metadata/model_settings.config",
            XML.tostring(project.config, encoding="utf-8"),
        )
        archive.writestr(
            "Metadata/project_settings.config",
            json.dumps(_project_settings(profile, palette), allow_nan=False),
        )
