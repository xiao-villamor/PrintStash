"""Admission and plate membership for a 3MF source. Never extract archive paths."""

from __future__ import annotations

import stat
import zipfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from printstash_core.mesh.similarity.components import Instance

from app.modules.media import three_mf_package as package
from app.modules.media import three_mf_plates as layout
from app.modules.media import three_mf_profile, three_mf_scene
from app.modules.media.three_mf_scene import CORE_NS, BuildGraph
from app.modules.slicing import imports_settings
from app.modules.slicing.imports import ImportWarning, Refusal, Settings
from app.schemas.slicing import MAX_OBJECTS, MAX_PLATES

CORE = "{" + CORE_NS + "}"


@dataclass(frozen=True)
class Metadata:
    project: dict[str, object]
    objects: dict[str, three_mf_scene.Element]
    plates: dict[int, three_mf_scene.Element]
    documents: frozenset[str]


@dataclass(frozen=True)
class BuildPlate:
    number: int
    name: str | None
    center: tuple[float, float] | None
    settings: Settings
    items: tuple[Instance, ...]


def _safe_key(value: str) -> bool:
    name = unquote(value)
    return (
        len(name) <= 4096
        and not any(char in name for char in ("\\", ":", "\x00"))
        and all(part not in ("", ".", "..") for part in name.split("/"))
    )


def _xml(
    archive: zipfile.ZipFile, entry: zipfile.ZipInfo, limit: int
) -> three_mf_scene.Element:
    if entry.file_size > limit:
        raise Refusal.LIMIT.error()
    return three_mf_scene.read_document(archive.read(entry))


def _admit(archive: zipfile.ZipFile, warnings: set[ImportWarning]) -> None:
    entries = archive.infolist()
    if (
        len(entries) > package.MAX_ENTRIES
        or sum(entry.file_size for entry in entries) > package.MAX_ARCHIVE_BYTES
        or any(
            entry.file_size
            > max(1, entry.compress_size) * package.MAX_COMPRESSION_RATIO
            for entry in entries
        )
    ):
        raise Refusal.LIMIT.error()
    names: set[str] = set()
    for entry in entries:
        key = entry.filename.removesuffix("/")
        name = unquote(key).casefold()
        kind = stat.S_IFMT(entry.external_attr >> 16)
        if (
            entry.orig_filename != entry.filename
            or not _safe_key(key)
            or name in names
            or entry.flag_bits & 1
            or entry.compress_type not in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED)
            or kind not in (0, stat.S_IFDIR if entry.is_dir() else stat.S_IFREG)
        ):
            raise Refusal.INVALID.error()
        names.add(name)
        if entry.is_dir() or name.endswith(".model"):
            continue
        if name.endswith(".rels"):
            relationships = _xml(archive, entry, package.MAX_RELATIONSHIP_BYTES)
            for link in relationships:
                if not isinstance(link.tag, str):
                    continue
                target = link.get("Target", "").removeprefix("/")
                if link.get("TargetMode", "Internal") != "Internal" or not _safe_key(
                    target
                ):
                    raise Refusal.INVALID.error()
            continue
        if key == package.CONTENT_TYPES:
            _xml(archive, entry, package.MAX_RELATIONSHIP_BYTES)
        elif key not in (package.MODEL_SETTINGS, package.PROJECT_SETTINGS):
            warnings.add(ImportWarning.METADATA)


def number(raw: str | None, *, zero: bool = False) -> int:
    if not raw or not raw.isascii() or not raw.isdigit() or len(raw) > 10:
        raise Refusal.INVALID.error()
    value = int(raw)
    if value == 0 and not zero:
        raise Refusal.INVALID.error()
    return value


def metadata(path: Path, warnings: set[ImportWarning]) -> Metadata:
    with zipfile.ZipFile(path) as archive:
        _admit(archive, warnings)
        names = {entry.filename: entry for entry in archive.infolist()}
        documents = frozenset(name for name in names if name.lower().endswith(".model"))
        settings = names.get(package.PROJECT_SETTINGS)
        raw = three_mf_profile.project_settings(archive, settings) if settings else {}
        entry = names.get(package.MODEL_SETTINGS)
        if not entry:
            return Metadata(raw, {}, {}, documents)
        root = _xml(archive, entry, layout.MAX_SETTINGS_BYTES)
        if root.tag != "config":
            raise Refusal.UNSUPPORTED.error()
        warnings.add(ImportWarning.METADATA)
        objects = {}
        for item in root.findall("object"):
            key = str(number(item.get("id")))
            if key in objects:
                raise Refusal.INVALID.error()
            objects[key] = item
        plates = {}
        for plate in root.findall("plate"):
            index = number(layout.metadata(plate).get("plater_id"))
            if index in plates:
                raise Refusal.INVALID.error()
            plates[index] = plate
        if len(plates) > MAX_PLATES:
            raise Refusal.LIMIT.error()
        return Metadata(raw, objects, plates, documents)


_INTERPRETED = {
    f"{CORE}model": {"unit", "requiredextensions"},
    f"{CORE}resources": set(),
    f"{CORE}object": {"id", "type", "name", "pid", "pindex"},
    f"{CORE}mesh": set(),
    f"{CORE}vertices": set(),
    f"{CORE}triangles": set(),
    f"{CORE}components": set(),
    f"{CORE}component": {
        "objectid",
        "transform",
        f"{{{three_mf_scene.PRODUCTION_NS}}}path",
    },
    f"{CORE}build": set(),
    f"{CORE}item": {
        "objectid",
        "transform",
        "printable",
        f"{{{three_mf_scene.PRODUCTION_NS}}}path",
    },
}


def _annotations(node: three_mf_scene.Element) -> bool:
    allowed = _INTERPRETED.get(node.tag)
    if allowed is None or any(key not in allowed for key in node.attrib):
        return True
    if node.tag in (f"{CORE}vertices", f"{CORE}triangles"):
        return False
    return any(_annotations(child) for child in node)


def check_graph(
    graph: BuildGraph, config: Metadata, warnings: set[ImportWarning]
) -> None:
    if config.documents != graph.parts.keys():
        warnings.add(ImportWarning.METADATA)
    if "printable_area" in config.project and not config.plates:
        warnings.add(ImportWarning.SETTINGS)
    reached = {resource.resource_id for resource in graph.resources}
    for document, part in graph.parts.items():
        if _annotations(part.root):
            warnings.add(ImportWarning.METADATA)
        if (
            len(part.root.findall(f"{CORE}resources")) != 1
            or len(part.root.findall(f"{CORE}build")) > 1
        ):
            raise Refusal.INVALID.error()
        for key, obj in part.objects.items():
            if f"{document}#{key}" not in reached:
                warnings.add(ImportWarning.METADATA)
                continue
            meshes = obj.findall(f"{CORE}mesh")
            if len(meshes) + len(obj.findall(f"{CORE}components")) != 1:
                raise Refusal.INVALID.error()
            if meshes and any(
                len(meshes[0].findall(f"{CORE}{tag}")) != 1
                for tag in ("vertices", "triangles")
            ):
                raise Refusal.INVALID.error()


def _instances(
    graph: BuildGraph, warnings: set[ImportWarning]
) -> dict[tuple[int, int], Instance | None]:
    model = graph.parts[graph.main].root
    seen: Counter[int] = Counter()
    keyed: dict[tuple[int, int], Instance | None] = {}
    items = iter(graph.build)
    for entry in model.iterfind(f"{CORE}build/{CORE}item"):
        identifier = number(entry.get("objectid"))
        key = identifier, seen[identifier]
        seen[identifier] += 1
        printable = entry.get("printable", "1")
        if printable in ("1", "true"):
            keyed[key] = next(items)
        elif printable in ("0", "false"):
            warnings.add(ImportWarning.METADATA)
            keyed[key] = None
        else:
            raise Refusal.INVALID.error()
    return keyed


def plates(
    source: Path, graph: BuildGraph, config: Metadata, warnings: set[ImportWarning]
) -> list[BuildPlate]:
    if not graph.build or len(graph.build) > MAX_PLATES * MAX_OBJECTS:
        raise Refusal.LIMIT.error()
    indexed = _instances(graph, warnings)
    if not config.plates:
        if len(graph.build) > MAX_OBJECTS:
            raise Refusal.LIMIT.error()
        return [BuildPlate(1, None, None, {}, graph.build)]
    saved = layout.read_layout(source)
    if saved is None:
        raise Refusal.INVALID.error()
    if isinstance(saved, layout.UnplacedPlates):
        if saved.issue == layout.PlatePlacementIssue.MISMATCH:
            raise Refusal.INVALID.error()
        warnings.add(ImportWarning.PLACEMENT)
    result: list[BuildPlate] = []
    for declared in saved.plates:
        element = config.plates[declared.number]
        items = []
        for node in element.findall("model_instance"):
            fields = layout.metadata(node)
            key = (
                number(fields.get("object_id")),
                number(fields.get("instance_id"), zero=True),
            )
            if key not in indexed:
                raise Refusal.INVALID.error()
            instance = indexed.pop(key)
            if instance is not None:
                items.append(instance)
        if not items:
            warnings.add(ImportWarning.METADATA)
            continue
        if len(items) > MAX_OBJECTS:
            raise Refusal.LIMIT.error()
        center = None
        if isinstance(declared, layout.Plate):
            region = declared.region
            center = (
                (region.min_x + region.max_x) / 2,
                (region.min_y + region.max_y) / 2,
            )
        fields = layout.metadata(element)
        result.append(
            BuildPlate(
                declared.number,
                imports_settings.label(declared.name, warnings),
                center,
                imports_settings.settings(fields, warnings),
                tuple(items),
            )
        )
    if not result or any(instance is not None for instance in indexed.values()):
        raise Refusal.INVALID.error()
    return result
