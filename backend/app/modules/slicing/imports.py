"""Verify a disposable worker's project description and binary STL parts."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import struct
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, Self, get_type_hints
from uuid import uuid4

from pydantic import (
    Field,
    StrictBool,
    StrictInt,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from app.core.errors import ErrorKind, OperationError
from app.db.models.types import FileType
from app.modules.media import mesh_isolation
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError
from app.modules.media.native_budget import GeometryWork, MeshSource
from app.modules.media.stl_isolation import (
    FileIdentity,
    manifest_for,
    open_worker_output,
)
from app.schemas.slicing import (
    LAYER_HEIGHTS,
    MAX_FILAMENTS,
    MAX_OBJECTS,
    MAX_PLATE_BYTES,
    MAX_PLATE_TRIANGLES,
    MAX_PLATES,
    MAX_SOURCE_BYTES,
    Digest,
    FilamentIndex,
    Length,
    Name,
    PlateNumber,
    PlateObjects,
    ProjectSource,
    SlicePlan,
    SliceSettings,
    SliceValue,
)
from app.schemas.slicing_expert import ExpertSettings

MAX_MANIFEST_BYTES = 1024 * 1024
type Scalar = int | float | bool | str
type Settings = dict[str, Scalar | ExpertSettings]
SETTING_TYPES = {
    name: TypeAdapter(field.rebuild_annotation())
    for name, field in SliceSettings.model_fields.items()
    if name != "expert"
}
EXPERT_TYPES = {
    name: TypeAdapter(annotation)
    for name, annotation in get_type_hints(ExpertSettings, include_extras=True).items()
    if name
    not in {
        "close_fan_the_first_x_layers",
        "fan_min_speed",
        "fan_max_speed",
        "overhang_fan_speed",
    }
}


class ImportWarning(StrEnum):
    SETTINGS = "import_settings"
    METADATA = "import_metadata"
    MATERIALS = "import_materials"
    MODIFIERS = "import_modifiers"
    PLACEMENT = "import_placement"
    STEP = "import_step"


class ImportFilament(SliceValue):
    slot: FilamentIndex
    material: Name | None
    color: Annotated[str, Field(pattern=r"^#[0-9A-F]{6}$")] | None
    name: Name | None


class ImportPart(SliceValue):
    name: Name
    sha256: Digest
    size_bytes: StrictInt = Field(gt=84, le=MAX_SOURCE_BYTES)
    triangles: StrictInt = Field(gt=0, le=MAX_PLATE_TRIANGLES)
    width: Length
    depth: Length
    height: Length


class ImportPlate(SliceValue):
    number: PlateNumber
    name: Name | None
    objects: PlateObjects
    settings: Settings


class ImportManifest(SliceValue):
    format: Literal["3mf", "step"]
    source_sha256: Digest
    units: Name
    printer_model: Name | None
    nozzle_mm: Length | None
    process: Name | None
    filaments: tuple[ImportFilament, ...] = Field(max_length=MAX_FILAMENTS)
    settings: Settings
    parts: tuple[ImportPart, ...] = Field(min_length=1, max_length=MAX_OBJECTS)
    plates: tuple[ImportPlate, ...] = Field(min_length=1, max_length=MAX_PLATES)
    warnings: tuple[ImportWarning, ...]
    requires_confirmation: StrictBool

    @model_validator(mode="after")
    def checked(self) -> Self:
        if self.requires_confirmation != bool(self.warnings):
            raise ValueError("Confirm project limitations")
        if len({plate.number for plate in self.plates}) != len(self.plates):
            raise ValueError("Duplicate plate")
        if [item.slot for item in self.filaments] != list(
            range(1, len(self.filaments) + 1)
        ):
            raise ValueError("Invalid material slots")
        for owner in (self, *self.plates):
            for name, value in owner.settings.items():
                if name == "expert":
                    if (
                        not isinstance(value, dict)
                        or not value
                        or value.keys() - EXPERT_TYPES.keys()
                    ):
                        raise ValueError("Invalid process settings")
                    continue
                adapter = SETTING_TYPES.get(name)
                if adapter is None or (
                    name == "layer_height" and value not in LAYER_HEIGHTS
                ):
                    raise ValueError("Invalid project setting")
                adapter.validate_python(value)
        objects = [item for plate in self.plates for item in plate.objects]
        if {item.source for item in objects} != set(range(len(self.parts))):
            raise ValueError("Invalid part reference")
        if (
            sum(part.size_bytes for part in self.parts) > MAX_PLATE_BYTES
            or sum(self.parts[item.source].triangles for item in objects)
            > MAX_PLATE_TRIANGLES
        ):
            raise ValueError("Project exceeds geometry budget")
        slots = max(1, len(self.filaments))
        for item in objects:
            triangles = self.parts[item.source].triangles
            if (
                item.filament > slots
                or any(color.filament > slots for color in item.colors)
                or any(r.last >= triangles for r in (*item.supports, *item.colors))
            ):
                raise ValueError("Invalid assignment")
        return self


@dataclass(frozen=True)
class ImportedSource:
    manifest: ImportManifest
    parts: tuple[Path, ...]


class Refusal(StrEnum):
    INVALID = "slicing_invalid_source"
    STALE = "slicing_stale"
    LIMIT = "slicing_import_limit"
    UNSUPPORTED = "slicing_import_unsupported"
    UNAVAILABLE = "slicing_import_unavailable"
    CAPACITY = "storage_capacity_exceeded"

    def error(self) -> OperationError:
        return OperationError(
            self.value,
            kind={
                Refusal.STALE: ErrorKind.CONFLICT,
                Refusal.LIMIT: ErrorKind.TOO_LARGE,
                Refusal.UNAVAILABLE: ErrorKind.UNAVAILABLE,
                Refusal.CAPACITY: ErrorKind.CAPACITY,
            }.get(self, ErrorKind.UNPROCESSABLE),
        )


def _check_part(path: Path, part: ImportPart) -> None:
    with open_worker_output(path) as stream:
        info = os.fstat(stream.fileno())
        if (
            info.st_nlink != 1
            or info.st_size != part.size_bytes
            or part.size_bytes != 84 + 50 * part.triangles
            or manifest_for(stream).sha256 != part.sha256
            or struct.unpack_from("<I", stream.read(84), 80)[0] != part.triangles
        ):
            raise Refusal.INVALID.error()


def inspect_source(
    source: Path, *, file_type: FileType, source_sha256: str, directory: Path
) -> ImportedSource:
    """Keep parts in the caller's reserved workspace until its owner releases it."""
    if file_type not in (FileType.THREE_MF, FileType.STEP):
        raise Refusal.UNSUPPORTED.error()
    source = source.absolute()
    try:
        before = FileIdentity.of(source.stat())
        if before.size > MAX_SOURCE_BYTES:
            raise Refusal.LIMIT.error()
        with mesh_isolation.prepared_worker_result(
            "app.modules.slicing.imports_worker",
            {"path": str(source), "format": file_type.value, "sha256": source_sha256},
            workspace=directory.absolute(),
            sources=(MeshSource(source, "." + file_type.value),),
            work=GeometryWork(),
            reply_limit=MAX_MANIFEST_BYTES,
        ) as (reply, staging):
            if reply.payload.startswith((b"slicing_", b"storage_")):
                raise Refusal(reply.payload.decode("ascii")).error()
            manifest = ImportManifest.model_validate_json(reply.payload)
            if (
                manifest.source_sha256 != source_sha256
                or manifest.format != file_type.value
                or FileIdentity.of(source.stat()) != before
            ):
                raise Refusal.STALE.error()
            paths = tuple(
                staging / f"{index}.stl" for index in range(len(manifest.parts))
            )
            try:
                for path, part in zip(paths, manifest.parts, strict=True):
                    _check_part(path, part)
            except MeshWorkerError as exc:
                raise Refusal.INVALID.error() from exc
            target = directory / uuid4().hex
            target.mkdir(mode=0o700)
            return ImportedSource(
                manifest, tuple(path.rename(target / path.name) for path in paths)
            )
    except MeshWorkerError as exc:
        reason = (
            Refusal.LIMIT
            if exc.reason
            in {ThumbnailFailureReason.RESOURCE_LIMIT, ThumbnailFailureReason.TIMEOUT}
            else Refusal.UNAVAILABLE
        )
        raise reason.error() from exc
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise Refusal.CAPACITY.error() from exc
        raise Refusal.INVALID.error() from exc
    except (ValidationError, ValueError, struct.error) as exc:
        raise Refusal.INVALID.error() from exc


def receipt(manifest: ImportManifest, *, acknowledged: bool) -> ProjectSource:
    canonical = json.dumps(
        manifest.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()
    return ProjectSource(
        format=manifest.format,
        manifest_sha256=hashlib.sha256(canonical).hexdigest(),
        parts=tuple(part.sha256 for part in manifest.parts),
        acknowledged=acknowledged,
        warnings=tuple(w.value for w in manifest.warnings),
    )


def checked_parts(plan: SlicePlan, source: Path, directory: Path) -> tuple[Path, ...]:
    project = plan.project
    if project is None:
        raise OperationError("slicing_invalid_source", kind=ErrorKind.UNPROCESSABLE)
    prepared = inspect_source(
        source,
        file_type=FileType(project.format),
        source_sha256=plan.source_sha256,
        directory=directory,
    )
    if project != receipt(prepared.manifest, acknowledged=project.acknowledged):
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    if prepared.manifest.requires_confirmation and not project.acknowledged:
        raise OperationError("slicing_project_review", kind=ErrorKind.UNPROCESSABLE)
    return prepared.parts
