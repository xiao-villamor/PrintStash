"""API contracts for exporting a Multipart Model as an editable 3MF."""

from __future__ import annotations

from enum import StrEnum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

MAX_COPIES = 1000


class ExportRefusal(StrEnum):
    """Why a part has no file that can be exported."""

    NO_MESH = "no_mesh"
    UNSUPPORTED_FORMAT = "unsupported_format"


class LeftOutReason(StrEnum):
    """Why pieces that were asked for are not in the export."""

    UNREADABLE = "unreadable"
    TOO_DETAILED = "too_detailed"
    TOO_LARGE = "too_large"
    NO_ROOM = "no_room"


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


class PlannedLeftOut(BaseModel):
    part_id: int
    quantity: int
    reason: LeftOutReason


class ExportPlanRead(BaseModel):
    """What the export would hold, from the sizes already measured."""

    placed: int
    left_out: list[PlannedLeftOut]
    unmeasured: list[int]


class LeftOutPieces(BaseModel):
    part: str
    quantity: int
    reason: LeftOutReason


class ExportResult(BaseModel):
    """The ``result`` of a completed export Job."""

    export_id: str
    filename: str
    size_bytes: int
    requested_pieces: int
    placed_pieces: int
    left_out: list[LeftOutPieces]
