"""Rebuild printable 3MF items from their actual build graph and saved plates."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from printstash_core.mesh.similarity.components import (
    ExpandedScene,
    Instance,
    compose_scene,
    expand_scene,
)

from app.modules.media import three_mf_plates as layout
from app.modules.media import three_mf_scene
from app.modules.media.array_measurements import geometry_from_arrays
from app.modules.media.visual_loading import VisualMesh
from app.modules.slicing import imports_package, imports_settings
from app.modules.slicing.imports import (
    ImportManifest,
    ImportPlate,
    ImportWarning,
    Refusal,
    Settings,
)
from app.modules.slicing.imports_materials import Paint, Palette
from app.modules.slicing.imports_mesh import Bounds, Parts, bounds
from app.modules.slicing.imports_package import BuildPlate, Metadata, number
from app.schemas.slicing import MAX_PLATE_TRIANGLES, PlateObject

_KINDS = {
    "negative_part": "negative",
    "modifier_part": "modifier",
    "parameter_modifier": "modifier",
    "support_blocker": "support_blocker",
    "support_enforcer": "support_enforcer",
}


@dataclass(frozen=True)
class _Object:
    extent: Bounds
    fields: dict[str, object]


@dataclass(frozen=True)
class _Component:
    instance: Instance
    subtype: str
    metadata: dict[str, str]
    overrides: Settings


def _components(
    scene: ExpandedScene,
    node: three_mf_scene.Element | None,
    warnings: set[ImportWarning],
) -> list[_Component]:
    parts = {}
    if node is not None:
        for part in node.findall("part"):
            key = str(number(part.get("id")))
            if key in parts:
                raise Refusal.INVALID.error()
            parts[key] = part
    components = []
    seen = set()
    for instance in scene.instances:
        key = instance.resource_id.rsplit("#", 1)[-1]
        seen.add(key)
        described = parts.get(key)
        subtype = (
            described.get("subtype", "normal_part")
            if described is not None
            else "normal_part"
        )
        fields = layout.metadata(described) if described is not None else {}
        components.append(
            _Component(
                instance,
                subtype,
                fields,
                imports_settings.settings(fields, warnings, overrides=True),
            )
        )
    if parts.keys() - seen:
        raise Refusal.UNSUPPORTED.error()
    return components


def _box(
    scene: ExpandedScene, component: _Component, extent: Bounds
) -> dict[str, object] | None:
    kind = _KINDS.get(component.subtype)
    if kind is None or (kind == "modifier" and not component.overrides):
        return None
    vertices, faces = compose_scene(
        ExpandedScene(scene.resources, (component.instance,))
    )
    if len(faces) != 12 or len(np.unique(faces)) != 8:
        return None
    envelope = bounds(vertices, faces)
    if not np.all(
        np.isclose(vertices, envelope.low, atol=1e-5, rtol=0)
        | np.isclose(vertices, envelope.high, atol=1e-5, rtol=0)
    ):
        return None
    measured = geometry_from_arrays(VisualMesh(vertices, faces))
    volume = measured.geometry["volume_mm3"]
    if volume is None or not np.isclose(volume, np.prod(envelope.size)):
        return None
    x, y = (envelope.center - extent.center)[:2]
    width, depth, height = envelope.size
    z = envelope.center[2] - extent.low[2]
    if z + 1e-6 < height / 2:
        return None
    return {
        "kind": kind,
        "x": x,
        "y": y,
        "z": max(z, height / 2),
        "width": width,
        "depth": depth,
        "height": height,
        **({"overrides": component.overrides} if kind == "modifier" else {}),
    }


@dataclass(frozen=True)
class _Build:
    graph: three_mf_scene.BuildGraph
    config: Metadata
    palette: Palette
    parts: Parts
    warnings: set[ImportWarning]

    def object(self, item: Instance) -> _Object:
        document, identifier = item.resource_id.rsplit("#", 1)
        obj = self.graph.parts[document].objects[identifier]
        metadata = self.config.objects.get(identifier)
        fields = layout.metadata(metadata) if metadata is not None else {}
        label = imports_settings.label(
            fields.get("name") or obj.get("name"), self.warnings
        )
        overrides = imports_settings.settings(fields, self.warnings, overrides=True)
        base = self.palette.extruder(document, obj, fields, 1)
        if self.parts.remaining <= 0:
            raise Refusal.LIMIT.error()
        scene = expand_scene(
            self.graph.resources, (item,), max_faces=self.parts.remaining
        )
        components = _components(scene, metadata, self.warnings)
        paint = Paint(self.palette, base)
        printable = []
        modifiers = []
        for component in components:
            instance = component.instance
            name, key = instance.resource_id.rsplit("#", 1)
            resource = self.graph.parts[name].objects[key]
            if component.subtype != "normal_part":
                modifiers.append(component)
                continue
            if resource.get("type", "model") != "model":
                raise Refusal.UNSUPPORTED.error()
            material = self.palette.extruder(name, resource, component.metadata, base)
            paint.add(name, resource, material)
            if component.overrides:
                if len(components) == 1:
                    overrides.update(component.overrides)
                else:
                    self.warnings.add(ImportWarning.SETTINGS)
            printable.append(instance)
        if not printable:
            raise Refusal.UNSUPPORTED.error()
        vertices, faces = compose_scene(
            ExpandedScene(scene.resources, tuple(printable))
        )
        if len(faces) != paint.count:
            raise Refusal.INVALID.error()
        index, extent = self.parts.write(
            label or f"Object {identifier}", vertices, faces
        )
        if label and self.parts.parts[index].name != label:
            self.warnings.add(ImportWarning.METADATA)
        if abs(extent.low[2]) > layout.SAVED_COORDINATE_ERROR_MM:
            self.warnings.add(ImportWarning.PLACEMENT)
        boxes = []
        for modifier in modifiers:
            box = _box(scene, modifier, extent)
            if box is None:
                self.warnings.add(ImportWarning.MODIFIERS)
            else:
                boxes.append(box)
        if len(boxes) > 8:
            raise Refusal.LIMIT.error()
        return _Object(
            extent,
            {
                "source": index,
                "rx": 0.0,
                "ry": 0.0,
                "rz": 0.0,
                "scale": 100.0,
                "filament": base,
                "overrides": overrides or None,
                "modifiers": boxes,
                "colors": paint.colors,
                "supports": paint.supports,
            },
        )

    def plate(self, plate: BuildPlate) -> ImportPlate:
        objects = [self.object(item) for item in plate.items]
        if plate.center is None:
            low = np.min([obj.extent.low for obj in objects], axis=0)
            high = np.max([obj.extent.high for obj in objects], axis=0)
            x, y = ((low + high) / 2)[:2]
            if abs(x) > 0.001 or abs(y) > 0.001:
                self.warnings.add(ImportWarning.PLACEMENT)
        else:
            x, y = plate.center
        placed = tuple(
            PlateObject.model_validate(
                {
                    **obj.fields,
                    "x": float(obj.extent.center[0] - x),
                    "y": float(obj.extent.center[1] - y),
                }
            )
            for obj in objects
        )
        return ImportPlate(
            number=plate.number,
            name=plate.name,
            settings=plate.settings,
            objects=placed,
        )


def read_project(source: Path, sha256: str, parts: Parts) -> ImportManifest:
    warnings: set[ImportWarning] = set()
    config = imports_package.metadata(source, warnings)
    graph = three_mf_scene.read_graph(
        source, materials=True, max_faces=MAX_PLATE_TRIANGLES
    )
    imports_package.check_graph(graph, config, warnings)
    expand_scene(graph.resources, graph.build, max_faces=MAX_PLATE_TRIANGLES)
    main = graph.parts[graph.main].root
    raw = config.project
    palette = Palette(graph, raw, warnings)
    build = _Build(graph, config, palette, parts, warnings)
    plates = tuple(
        build.plate(plate)
        for plate in imports_package.plates(source, graph, config, warnings)
    )
    return ImportManifest(
        format="3mf",
        source_sha256=sha256,
        units=main.get("unit", "millimeter"),
        printer_model=imports_settings.label(raw.get("printer_model"), warnings),
        nozzle_mm=imports_settings.nozzle(raw.get("nozzle_diameter"), warnings),
        process=imports_settings.label(raw.get("print_settings_id"), warnings),
        filaments=tuple(palette.filaments),
        settings=imports_settings.settings(raw, warnings),
        parts=tuple(parts.parts),
        plates=plates,
        warnings=tuple(sorted(warnings)),
        requires_confirmation=bool(warnings),
    )
