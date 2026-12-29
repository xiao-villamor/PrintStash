"""API contracts for exporting a Multipart Model as an editable 3MF."""

from __future__ import annotations

from enum import StrEnum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from app.db.models.multipart_exports import MAX_EXPORT_BEDS

MAX_COPIES = 1000


class ExportRefusal(StrEnum):
    """Why a part has no file that can be exported."""

    NO_MESH = "no_mesh"
    UNSUPPORTED_FORMAT = "unsupported_format"


class ExportBeds(StrEnum):
    """Which beds to write when the pieces need more than one."""

    ALL = "all"
    FIRST = "first"


class LeftOutReason(StrEnum):
    """Why pieces that were asked for are not in the export."""

    UNREADABLE = "unreadable"
    TOO_DETAILED = "too_detailed"
    TOO_LARGE = "too_large"
    OTHER_BED = "other_bed"


class ExportFileRead(BaseModel):
    id: int
    model_name: str
    filename: str
    width_mm: Optional[float] = None
    depth_mm: Optional[float] = None


class ExportPartRead(BaseModel):
    """One part of the set. ``files`` starts with the suggested one."""

    id: int
    name: str
    quantity: int
    files: list[ExportFileRead]
    reason: Optional[ExportRefusal] = None


class ExportOptionsRead(BaseModel):
    parts: list[ExportPartRead]
    unavailable_parts: int


class ExportPartSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    part_id: int = Field(gt=0)
    file_id: int = Field(gt=0)
    quantity: int = Field(ge=1, le=MAX_COPIES)


class ExportLayoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parts: list[ExportPartSelection] = Field(min_length=1, max_length=100)
    bed_width_mm: float = Field(ge=10, le=5000)
    bed_depth_mm: float = Field(ge=10, le=5000)
    spacing_mm: float = Field(default=4, ge=0, le=100)


class ExportRequest(ExportLayoutRequest):
    beds: ExportBeds = ExportBeds.ALL


class ExportPiecesRead(BaseModel):
    part_id: int
    quantity: int


class ExportBedRead(BaseModel):
    pieces: list[ExportPiecesRead]


class ExportPlanRead(BaseModel):
    """What the export would hold, from the sizes already measured."""

    beds: list[ExportBedRead] = Field(max_length=MAX_EXPORT_BEDS)
    too_large: list[int]
    unmeasured: list[int]


class ExportedFile(BaseModel):
    number: int
    filename: str
    size_bytes: int


class LeftOutPieces(BaseModel):
    part: str
    quantity: int
    reason: LeftOutReason


class ExportResult(BaseModel):
    """The ``result`` of a completed export Job."""

    export_id: str
    exported: list[ExportedFile]
    left_out: list[LeftOutPieces]
