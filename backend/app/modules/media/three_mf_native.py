"""3MF scenes read through lib3mf, the 3MF Consortium's reference implementation.

lib3mf parses a package into compact native buffers instead of an XML tree, so
a scene costs a fraction of the XML reader's memory and time. Its coordinates
are single precision, the format's own interchange precision.

This reader only answers packages it can read with the XML reader's exact
semantics. Anything else raises :class:`NativeUnavailable` and the caller reads
the package with the XML reader, which owns every refusal and its
classification: required extensions, units, archive limits, damaged XML and
the production packages lib3mf rejects (non-root parts without a build).

Before lib3mf reads a package, a preflight establishes its unit and which root
build items print. Admission already streams every model part to bound the
package, so for a single-part package it can carry that answer to the worker
(:class:`AdmittedPreflight`) when its own scan proves the worker would read the
package the same way.
"""

from __future__ import annotations

import ctypes
import os
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from printstash_core.mesh.similarity import GeometryError
from printstash_core.mesh.similarity.budgets import MAX_ANALYSIS_VERTICES
from printstash_core.mesh.similarity.components import (
    Assembly,
    ExpandedScene,
    Instance,
    MeshResource,
    expand_scene,
)

from app.core.native_settings import settings
from app.modules.media import three_mf_package as package
from app.modules.media.mesh_telemetry import NativeFallback, NativePreflight
from app.modules.media.native_entry import NativeEntry

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

# Single precision steps 0.004 mm at 65536 mm. Geometry or placements farther
# from the origin than that lose shape in lib3mf's coordinates; the XML reader
# keeps them in double precision.
SINGLE_PRECISION_REACH_MM = 65536.0
# The XML reader's scene limits; beyond them it refuses the package itself.
MAX_RESOURCES = 4096
MAX_BUILD_ITEMS = 2048
_TAG = re.compile(rb"<(?:([A-Za-z_][\w.-]*):)?(model|item)(?=[\s/>])([^>]*)>")
# Admission reads raw windows cut at other offsets than the worker's markup
# windows. A tag that closes before any other "<" is whole in every windowing
# and survives markup retention unchanged, so both read the same tags.
_CLOSED_TAG = re.compile(
    rb"<(?:([A-Za-z_][\w.-]*):)?(model|item)(?=[\s/>])([^<>]*)(>?)"
)
# Build items an admitted preflight may carry to its worker. The answer
# travels in the worker's argument, so a larger build is scanned again there.
MAX_ADMITTED_ITEMS = MAX_BUILD_ITEMS
_SOURCE_FIELDS = 5
_MESH_BUFFERS = NativeEntry("widen_mesh", "MESH_BUFFER_ABI", 1)
_DIGEST = re.compile(r"[0-9a-f]{64}")


class NativeUnavailable(Exception):
    """The package must be read by the XML reader, for ``reason``."""

    def __init__(self, reason: NativeFallback) -> None:
        if not isinstance(reason, NativeFallback):
            raise TypeError("reason must be a NativeFallback")
        super().__init__(reason.value)
        self.reason = reason


def _load_binding() -> tuple[Any, Any] | None:
    """lib3mf and its loaded library, or ``None`` where this platform lacks it.

    Loaded at import: the worker template preloads this module, so a forked
    worker inherits the mapped library instead of mapping it under its ceiling.
    """
    try:
        import lib3mf
    except ImportError:  # platforms without a lib3mf build
        return None
    try:
        return lib3mf, lib3mf.get_wrapper()
    except OSError, lib3mf.ELib3MFException:
        return None


_BINDING = _load_binding()


def lib3mf_loaded() -> bool:
    return _BINDING is not None


@dataclass(frozen=True)
class PreflightPart:
    """One part's model unit and its build items' printability, in order."""

    unit: bytes
    printable: tuple[bool, ...]


class PartReading:
    """The preflight's reading of one part, one window at a time.

    The part's model element must open it, plain, before any build item; a
    document type declaration or a second model element declines the package.
    """

    def __init__(self) -> None:
        self._model: package.ModelElement | None = None
        self._printable: list[bool] = []

    def markup(self, window: bytes) -> None:
        """Read one of the worker's own markup windows."""
        if package.declares_dtd(window):
            raise NativeUnavailable(NativeFallback.DOCUMENT_TYPE)
        for match in _TAG.finditer(window):
            self._tag(match.group(1), match.group(2), match.group(3))

    def closed_markup(self, window: bytes) -> None:
        """Read an admission window, or raise ``Ambiguous`` where its cut could matter.

        Admission's raw windows end elsewhere than the worker's markup windows.
        Only tags that close before another ``<`` read alike in both, so any
        other model or item tag makes the reading uncertain.
        """
        if package.declares_dtd(window):
            raise NativeUnavailable(NativeFallback.DOCUMENT_TYPE)
        for match in _CLOSED_TAG.finditer(window):
            if not match.group(4):
                raise package.Ambiguous("unclosed model or item tag")
            self._tag(match.group(1), match.group(2), match.group(3))
            if len(self._printable) > MAX_ADMITTED_ITEMS:
                raise package.Ambiguous("build exceeds preflight argument limit")

    def _tag(self, prefix: bytes | None, tag: bytes, raw: bytes) -> None:
        attrs = package.attributes(raw)
        if tag == b"model":
            if self._model is not None:
                raise NativeUnavailable(NativeFallback.SECOND_MODEL)
            self._model = package.model_element(prefix, attrs)
            if not self._model.plain:
                raise NativeUnavailable(NativeFallback.MODEL_SEMANTICS)
        elif self._model is None:
            raise NativeUnavailable(NativeFallback.STRUCTURE_BEFORE_MODEL)
        else:
            self._printable.append(
                attrs.get((None, b"printable"), b"1") in (b"1", b"true")
            )

    def part(self) -> PreflightPart:
        if self._model is None:
            raise NativeUnavailable(NativeFallback.MODEL_BEYOND_WINDOW)
        return PreflightPart(self._model.unit, tuple(self._printable))


def _scan_part(
    archive: zipfile.ZipFile, info: zipfile.ZipInfo, *, whole: bool
) -> PreflightPart:
    """The part's model element and, when *whole*, its build items' printability.

    A part that is not *whole* is read only through its first window: the model
    element opens the part, and a DTD can only precede it.
    """
    reading = PartReading()
    for window in package.markup_windows(archive, info, whole=whole):
        reading.markup(window)
    return reading.part()


def max_model_bytes() -> int:
    """The model-part limit both the preflight and admission read packages under."""
    return settings.mesh_3mf_max_xml_mb * 1024 * 1024


def _preflight(path: Path) -> tuple[float, tuple[bool, ...]]:
    """Unit and root build printability, or ``NativeUnavailable``."""
    try:
        with zipfile.ZipFile(path) as archive:
            names, models = package.model_parts(
                archive, max_model_bytes=max_model_bytes()
            )
            if not package.is_opc(names):
                raise NativeUnavailable(NativeFallback.NOT_OPC)
            root = package.root_part(archive, names, models)
            parts = {
                name: _scan_part(archive, names[name], whole=name == root)
                for name in models
            }
    except (
        package.Ambiguous,
        OSError,
        ValueError,
        EOFError,
        RuntimeError,
        NotImplementedError,
        zipfile.BadZipFile,
    ) as exc:
        raise NativeUnavailable(NativeFallback.UNREADABLE_PACKAGE) from exc
    # The XML reader scales each part by its own unit; lib3mf by the root's.
    if len({part.unit for part in parts.values()}) != 1:
        raise NativeUnavailable(NativeFallback.MIXED_UNITS)
    return package.UNITS[parts[root].unit], parts[root].printable


def source_identity(stat: os.stat_result) -> tuple[int, int, int, int, int]:
    """The file a scan read: device, inode, size and both change times."""
    return (
        stat.st_dev,
        stat.st_ino,
        stat.st_size,
        stat.st_mtime_ns,
        stat.st_ctime_ns,
    )


@dataclass(frozen=True)
class AdmittedPreflight:
    """The preflight's answer, established by admission for one unchanged file.

    ``source`` and ``directory`` name the file and archive admission read;
    ``max_model_bytes`` is the limit it read them under. The worker takes the
    answer only when all three still hold, and otherwise runs the preflight.
    """

    answer: PreflightPart
    source: tuple[int, int, int, int, int]
    directory: str
    max_model_bytes: int

    def __post_init__(self) -> None:
        if (
            type(self.answer.unit) is not bytes
            or self.answer.unit not in package.UNITS
            or len(self.answer.printable) > MAX_ADMITTED_ITEMS
            or any(type(flag) is not bool for flag in self.answer.printable)
        ):
            raise ValueError("invalid admitted preflight answer")
        if (
            type(self.source) is not tuple
            or len(self.source) != _SOURCE_FIELDS
            or any(type(field) is not int or field < 0 for field in self.source)
        ):
            raise ValueError("invalid admitted preflight source")
        if type(self.directory) is not str or not _DIGEST.fullmatch(self.directory):
            raise ValueError("invalid admitted preflight directory")
        if type(self.max_model_bytes) is not int or self.max_model_bytes < 1:
            raise ValueError("invalid admitted preflight limit")

    def encode(self) -> dict[str, object]:
        return {
            "unit": self.answer.unit.decode("ascii"),
            "printable": "".join(
                "1" if flag else "0" for flag in self.answer.printable
            ),
            "source": list(self.source),
            "directory": self.directory,
            "max_model_bytes": self.max_model_bytes,
        }

    @classmethod
    def decode(cls, raw: object) -> AdmittedPreflight:
        """Parse :meth:`encode`'s form, refusing anything else with ``ValueError``."""
        if not isinstance(raw, dict) or set(raw) != {
            "unit",
            "printable",
            "source",
            "directory",
            "max_model_bytes",
        }:
            raise ValueError("invalid admitted preflight fields")
        units = {name.decode("ascii"): name for name in package.UNITS}
        unit, printable, source = raw["unit"], raw["printable"], raw["source"]
        if (
            type(unit) is not str
            or unit not in units
            or type(printable) is not str
            or not set(printable) <= {"0", "1"}
            or type(source) is not list
        ):
            raise ValueError("invalid admitted preflight fields")
        return cls(
            PreflightPart(units[unit], tuple(flag == "1" for flag in printable)),
            # Each field's type and range are checked on construction.
            cast(tuple[int, int, int, int, int], tuple(source)),
            raw["directory"],
            raw["max_model_bytes"],
        )


def _admitted(
    path: Path, admitted: AdmittedPreflight
) -> tuple[float, tuple[bool, ...]] | None:
    """*admitted*'s answer when it is still about the package at *path*.

    The same file, unchanged since admission read it, with the same central
    directory (every entry's name, size, CRC and placement) under the same
    limit gives the preflight the same answer; anything else is scanned again.
    """
    if admitted.max_model_bytes != max_model_bytes():
        return None
    try:
        if source_identity(path.stat()) != admitted.source:
            return None
        with zipfile.ZipFile(path) as archive:
            if package.directory_digest(archive) != admitted.directory:
                return None
    except (
        OSError,
        ValueError,
        EOFError,
        RuntimeError,
        NotImplementedError,
        zipfile.BadZipFile,
    ):
        # The preflight reports an unreadable package with its own reason.
        return None
    return package.UNITS[admitted.answer.unit], admitted.answer.printable


def _widened(
    vertices: NDArray[np.float32], faces: NDArray[np.uint32], unit: float
) -> tuple[NDArray[np.float64], NDArray[np.int64]]:
    """lib3mf's buffers as scene millimetres and indices.

    Raises ``NativeUnavailable`` for geometry beyond single precision's reach.
    The native kernel writes each output in one pass; without it NumPy builds
    the same arrays through temporaries.
    """
    import numpy as np

    module = _MESH_BUFFERS.module()
    if module is None:
        scaled = vertices.astype(np.float64) * unit
        if scaled.size and not (
            np.isfinite(scaled).all()
            and float(np.abs(scaled).max()) <= SINGLE_PRECISION_REACH_MM
        ):
            raise NativeUnavailable(NativeFallback.GEOMETRY_PRECISION)
        return scaled, faces.astype(np.int64)
    scaled = np.empty(vertices.shape, dtype=np.float64)
    indices = np.empty(faces.shape, dtype=np.int64)
    if not module.widen_mesh(
        vertices, faces, unit, SINGLE_PRECISION_REACH_MM, scaled, indices
    ):
        raise NativeUnavailable(NativeFallback.GEOMETRY_PRECISION)
    return scaled, indices


def _transform(fields: Any, unit: float) -> NDArray[np.float64]:
    import numpy as np

    transform = np.eye(4)
    transform[:3, :] = (
        np.array([list(row) for row in fields], dtype=np.float32).astype(np.float64).T
    )
    transform[:3, 3] *= unit
    # A double beyond float32's range reads as infinity; the XML reader keeps it.
    if (
        not np.isfinite(transform).all()
        or float(np.abs(transform[:3, 3]).max()) > SINGLE_PRECISION_REACH_MM
    ):
        raise NativeUnavailable(NativeFallback.PLACEMENT_PRECISION)
    return transform


def read_scene(
    path: Path, *, max_faces: int, admitted: AdmittedPreflight | None = None
) -> ExpandedScene:
    """The package's scene, or ``NativeUnavailable`` for the XML reader."""
    return read_scene_with_preflight(path, max_faces=max_faces, admitted=admitted)[0]


def read_scene_with_preflight(
    path: Path, *, max_faces: int, admitted: AdmittedPreflight | None = None
) -> tuple[ExpandedScene, NativePreflight]:
    """The package's scene and who established its preflight.

    *admitted* answers the preflight only while it still describes the file;
    otherwise the worker scans the package itself.
    """
    if _BINDING is None:
        raise NativeUnavailable(NativeFallback.BINDING_UNAVAILABLE)
    # The generated binding declares every handle optional; a failed call
    # raises instead of returning None, so its objects are used untyped.
    lib3mf, wrapper = _BINDING
    try:
        reused = None if admitted is None else _admitted(path, admitted)
        unit, printable = _preflight(path) if reused is None else reused
        model: Any = wrapper.CreateModel()
        model.QueryReader("3mf").ReadFromFile(str(path))
        scene = _scene(lib3mf, wrapper, model, unit, printable, max_faces=max_faces)
    except MemoryError as exc:
        # Out of memory under the worker's ceiling is a valid package too
        # large to read here; the heavier XML reader would fail the same way.
        raise GeometryError("resource_limit") from exc
    except lib3mf.ELib3MFException as exc:
        if "bad_alloc" in str(exc):
            raise GeometryError("resource_limit") from exc
        raise NativeUnavailable(NativeFallback.LIB3MF_REFUSED) from exc
    return scene, (
        NativePreflight.WORKER if reused is None else NativePreflight.ADMISSION
    )


def _scene(
    lib3mf: Any,
    wrapper: Any,
    model: Any,
    unit: float,
    printable: tuple[bool, ...],
    *,
    max_faces: int,
) -> ExpandedScene:
    import numpy as np

    def key(obj: Any) -> str:
        return f"{obj.PackagePart().GetPath().lstrip('/')}#{obj.GetModelResourceID()}"

    objects: dict[str, Any] = {}
    iterator = model.GetObjects()
    while iterator.MoveNext():
        obj = iterator.GetCurrentObject()
        objects[key(obj)] = obj
    if len(objects) > MAX_RESOURCES:
        raise NativeUnavailable(NativeFallback.SCENE_RESOURCE_LIMIT)

    items = model.GetBuildItems()
    build_items = []
    while items.MoveNext():
        build_items.append(items.GetCurrent())
    # lib3mf keeps the root build in document order; the scan saw the same items.
    if len(build_items) != len(printable):
        raise NativeUnavailable(NativeFallback.BUILD_ITEMS_DIFFER)
    build_items = [
        item for item, keep in zip(build_items, printable, strict=True) if keep
    ]
    if len(build_items) > MAX_BUILD_ITEMS:
        raise NativeUnavailable(NativeFallback.SCENE_RESOURCE_LIMIT)
    build = tuple(
        Instance(
            key(item.GetObjectResource()),
            _transform(item.GetObjectTransform().Fields, unit)
            if item.HasObjectTransform()
            else np.eye(4),
        )
        for item in build_items
    )

    pending = [instance.resource_id for instance in reversed(build)]
    admitted: dict[str, MeshResource | Assembly] = {}
    total_faces = total_vertices = 0
    position = ctypes.POINTER(lib3mf.Position)
    triangle = ctypes.POINTER(lib3mf.Triangle)
    while pending:
        resource_id = pending.pop()
        if resource_id in admitted:
            continue
        obj = objects.get(resource_id)
        if obj is None:
            raise NativeUnavailable(NativeFallback.MISSING_RESOURCE)
        unique = obj.GetUniqueResourceID()
        if obj.IsMeshObject():
            mesh = model.GetMeshObjectByID(unique)
            vertex_count, face_count = mesh.GetVertexCount(), mesh.GetTriangleCount()
            total_vertices += vertex_count
            total_faces += face_count
            if total_faces > max_faces or total_vertices > MAX_ANALYSIS_VERTICES:
                raise GeometryError("resource_limit")
            # The binding's list getters build one Python object per vertex;
            # the C entry points fill NumPy buffers of the same packed layout.
            vertices = np.empty((vertex_count, 3), dtype=np.float32)
            faces = np.empty((face_count, 3), dtype=np.uint32)
            needed = ctypes.c_uint64()
            wrapper.checkError(
                mesh,
                wrapper.lib.lib3mf_meshobject_getvertices(
                    mesh._handle,
                    vertex_count,
                    needed,
                    vertices.ctypes.data_as(position),
                ),
            )
            if needed.value != vertex_count:
                raise NativeUnavailable(NativeFallback.VERTEX_COUNT_CHANGED)
            wrapper.checkError(
                mesh,
                wrapper.lib.lib3mf_meshobject_gettriangleindices(
                    mesh._handle, face_count, needed, faces.ctypes.data_as(triangle)
                ),
            )
            if needed.value != face_count:
                raise NativeUnavailable(NativeFallback.FACE_COUNT_CHANGED)
            scaled, indices = _widened(vertices, faces, unit)
            admitted[resource_id] = MeshResource(resource_id, scaled, indices)
        elif obj.IsComponentsObject():
            components = model.GetComponentsObjectByID(unique)
            count = components.GetComponentCount()
            if count + len(pending) > MAX_RESOURCES:
                raise NativeUnavailable(NativeFallback.SCENE_RESOURCE_LIMIT)
            children = []
            for index in range(count):
                component = components.GetComponent(index)
                children.append(
                    Instance(
                        key(component.GetObjectResource()),
                        _transform(component.GetTransform().Fields, unit)
                        if component.HasTransform()
                        else np.eye(4),
                    )
                )
            assembly = Assembly(resource_id, tuple(children))
            admitted[resource_id] = assembly
            pending.extend(child.resource_id for child in reversed(assembly.children))
        else:
            # Level sets and other non-mesh objects have no XML-reader meaning.
            raise NativeUnavailable(NativeFallback.UNSUPPORTED_OBJECT)
    return expand_scene(tuple(admitted.values()), build, max_faces=max_faces)
