"""Resolve project slots and whole-face annotations in original triangle order."""

from __future__ import annotations

from collections.abc import Mapping

from app.modules.media import three_mf_scene
from app.modules.media.three_mf_scene import MATERIAL_NS, BuildGraph
from app.modules.slicing import imports_settings
from app.modules.slicing.imports import ImportFilament, ImportWarning, Refusal
from app.modules.slicing.imports_package import CORE, number
from app.schemas.slicing import MAX_FILAMENTS

_MATERIAL = "{" + MATERIAL_NS + "}"
_COLOR_CODES = {"4": 1, "8": 2, "0C": 3, "1C": 4}
_SUPPORT_CODES = {"4": "enforce", "8": "block"}
_AT_FACE = {"v1", "v2", "v3", "pid", "p1", "p2", "p3", "paint_color", "paint_supports"}


class Palette:
    def __init__(
        self,
        graph: BuildGraph,
        settings: Mapping[str, object],
        warnings: set[ImportWarning],
    ):
        self.warnings = warnings
        self.filaments = imports_settings.filaments(settings, warnings)
        self.groups: dict[tuple[str, int], list[int]] = {}
        for document, part in graph.parts.items():
            resources = part.root.find(f"{CORE}resources")
            if resources is None:
                continue
            for group in resources:
                if group.tag in (f"{CORE}basematerials", f"{_MATERIAL}basematerials"):
                    self._group(document, group, "displaycolor")
                elif group.tag == f"{_MATERIAL}colorgroup":
                    self._group(document, group, "color")
                elif group.tag != f"{CORE}object":
                    warnings.add(ImportWarning.MATERIALS)

    def _group(
        self, document: str, element: three_mf_scene.Element, attribute: str
    ) -> None:
        key = document, number(element.get("id"))
        if key in self.groups:
            raise Refusal.INVALID.error()
        slots = self.groups[key] = []
        for item in element:
            if not isinstance(item.tag, str):
                continue
            if len(self.filaments) == MAX_FILAMENTS:
                raise Refusal.UNSUPPORTED.error()
            slot = len(self.filaments) + 1
            self.filaments.append(
                ImportFilament(
                    slot=slot,
                    material=None,
                    color=imports_settings.color(item.get(attribute), self.warnings),
                    name=imports_settings.label(item.get("name"), self.warnings),
                )
            )
            slots.append(slot)

    def slot(self, value: int) -> int:
        if not 1 <= value <= MAX_FILAMENTS:
            raise Refusal.UNSUPPORTED.error()
        if value > 1:
            while len(self.filaments) < value:
                self.warnings.add(ImportWarning.MATERIALS)
                self.filaments.append(
                    ImportFilament(
                        slot=len(self.filaments) + 1,
                        material=None,
                        color=None,
                        name=None,
                    )
                )
        return value

    def property(
        self, document: str, pid: str | None, index: str | None, fallback: int
    ) -> int:
        if pid is None and index is None:
            return fallback
        if pid is None or index is None:
            raise Refusal.INVALID.error()
        group = self.groups.get((document, number(pid)))
        if group is None:
            self.warnings.add(ImportWarning.MATERIALS)
            return fallback
        position = number(index, zero=True)
        if position >= len(group):
            raise Refusal.INVALID.error()
        return group[position]

    def extruder(
        self,
        document: str,
        obj: three_mf_scene.Element,
        fields: dict[str, str],
        base: int,
    ) -> int:
        index = fields.get("extruder")
        if index is not None and index != "0":
            return self.slot(number(index))
        return self.property(document, obj.get("pid"), obj.get("pindex"), base)


type Ranges = list[dict[str, str | int]]


def _record(ranges: Ranges, face: int, key: str, value: int | str) -> None:
    if ranges and ranges[-1]["last"] == face - 1 and ranges[-1][key] == value:
        ranges[-1]["last"] = face
    elif len(ranges) < 4096:
        ranges.append({"first": face, "last": face, key: value})
    else:
        raise Refusal.LIMIT.error()


class Paint:
    def __init__(self, palette: Palette, base: int):
        self.palette = palette
        self.base = base
        self.colors: Ranges = []
        self.supports: Ranges = []
        self.count = 0

    def add(self, document: str, obj: three_mf_scene.Element, extruder: int) -> None:
        warnings = self.palette.warnings
        for triangle in obj.iterfind(f"{CORE}mesh/{CORE}triangles/{CORE}triangle"):
            index = self.count
            self.count += 1
            if len(triangle.attrib) == 3 and extruder == self.base:
                continue
            if any(name not in _AT_FACE for name in triangle.attrib):
                warnings.add(ImportWarning.METADATA)
            support = triangle.get("paint_supports")
            if support in _SUPPORT_CODES:
                _record(self.supports, index, "mode", _SUPPORT_CODES[support])
            elif support is not None:
                warnings.add(ImportWarning.MODIFIERS)
            material = extruder
            if "pid" in triangle.attrib or "p1" in triangle.attrib:
                pid = triangle.get("pid", obj.get("pid"))
                first = triangle.get("p1", obj.get("pindex"))
                if (
                    triangle.get("p2", first) != first
                    or triangle.get("p3", first) != first
                ):
                    warnings.add(ImportWarning.MATERIALS)
                else:
                    material = self.palette.property(document, pid, first, extruder)
            code = triangle.get("paint_color")
            if code in _COLOR_CODES:
                material = self.palette.slot(_COLOR_CODES[code])
            elif code is not None:
                warnings.add(ImportWarning.MATERIALS)
            if material != self.base or code in _COLOR_CODES:
                _record(self.colors, index, "filament", material)
