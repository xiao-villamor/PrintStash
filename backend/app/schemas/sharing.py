"""Schemas for shared Collections and the print requests they receive.

The ``Shared*`` and ``PublicPrintRequest*`` classes are the whole projection
visitors get. They name things by opaque references, never by database id, and
omit paths, printers, users, costs, notes and slicer settings.
"""

from __future__ import annotations

import unicodedata
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from printstash_core.mesh.preview_profile import PreviewLook
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints

from app.db.models import FileType, PrintJobState
from app.schemas.instants import UtcInstant

_BIDI_CONTROLS = frozenset(
    "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)


def _visible(value: object, *, keep: str = "") -> object:
    """Drop characters that would hide or reorder what the owner reads."""
    if not isinstance(value, str):
        return value
    return "".join(
        char
        for char in value.replace("\r\n", "\n")
        if char in keep
        or (unicodedata.category(char) != "Cc" and char not in _BIDI_CONTROLS)
    ).strip()


def _line(value: object) -> object:
    return _visible(value)


def _text(value: object) -> object:
    return _visible(value, keep="\n")


def _optional(value: object) -> object:
    return None if value == "" else value


Line = BeforeValidator(_line)
Text = BeforeValidator(_text)
Blank = BeforeValidator(_optional)


class PrintRequestStatus(StrEnum):
    """What a request looks like to both sides, its print jobs included."""

    RECEIVED = "received"
    ACCEPTED = "accepted"
    PRINTING = "printing"
    READY = "ready"
    DECLINED = "declined"


class CollectionShareCreate(BaseModel):
    expires_in_days: int = Field(default=7, ge=1, le=365)
    include_descendants: bool = True
    allow_download: bool = False
    allow_requests: bool = False


class CollectionShareRead(BaseModel):
    """Owner view of a Collection's share link. Never includes the raw token."""

    id: int
    collection_id: int
    expires_at: UtcInstant
    include_descendants: bool
    allow_download: bool
    allow_requests: bool
    access_count: int
    created_at: UtcInstant
    is_active: bool


class CollectionShareCreated(CollectionShareRead):
    """Returned once, at creation, with the raw token and its relative URL."""

    token: str
    url: str


class SharedImageCover(BaseModel):
    kind: Literal["image"]
    url: str


class SharedModelsCover(BaseModel):
    kind: Literal["models"]
    model_refs: list[str] = Field(min_length=1, max_length=4)


SharedCover = Annotated[
    SharedImageCover | SharedModelsCover, Field(discriminator="kind")
]


class SharedCollectionRead(BaseModel):
    name: str
    readme: str | None
    cover: SharedCover | None
    allow_download: bool
    allow_requests: bool
    request_retention_days: int


class SharedModelSummary(BaseModel):
    ref: str
    name: str
    has_thumbnail: bool


class SharedModelPage(BaseModel):
    items: list[SharedModelSummary]
    next_cursor: str | None


class SharedFileRead(BaseModel):
    ref: str
    original_filename: str
    file_type: FileType
    size_bytes: int
    bbox_x_mm: float | None
    bbox_y_mm: float | None
    bbox_z_mm: float | None
    triangle_count: int | None
    viewer_mesh_version: str | None


class SharedModelRead(SharedModelSummary):
    description: str | None
    files: list[SharedFileRead]
    preview_look: PreviewLook


class PrintRequestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_key: UUID
    """Chosen once per form, so sending it twice makes one request."""
    name: Annotated[str, Line, StringConstraints(min_length=1, max_length=80)]
    contact: Annotated[
        Annotated[str, StringConstraints(max_length=200)] | None, Blank, Line
    ] = None
    quantity: int = Field(ge=1, le=100, strict=True)
    material_wish: Annotated[
        Annotated[str, StringConstraints(max_length=200)] | None, Blank, Line
    ] = None
    message: Annotated[
        Annotated[str, StringConstraints(max_length=1000)] | None, Blank, Text
    ] = None


class PrintRequestReceipt(BaseModel):
    token: str
    url: str


class PublicPrintRequestRead(BaseModel):
    """What the holder of a status link sees. It repeats no contact details."""

    model_name: str
    quantity: int
    material_wish: str | None
    status: PrintRequestStatus
    decline_message: str | None
    created_at: UtcInstant
    retention_days: int


class PrintRequestJobRead(BaseModel):
    id: int
    state: PrintJobState


class PrintRequestRead(BaseModel):
    id: int
    model_id: int | None
    """Absent once the Model is gone or the reader may not see it."""
    model_name: str
    collection_name: str
    requester_name: str
    contact: str | None
    quantity: int
    material_wish: str | None
    message: str | None
    status: PrintRequestStatus
    decline_message: str | None
    created_at: UtcInstant
    closed_at: UtcInstant | None
    jobs: list[PrintRequestJobRead]


class PrintRequestPage(BaseModel):
    items: list[PrintRequestRead]
    next_before_id: int | None


class PrintRequestSummary(BaseModel):
    visible: bool
    """Whether this user has requests, or a link that accepts them."""
    open: int


class PrintRequestDecline(BaseModel):
    message: Annotated[
        Annotated[str, StringConstraints(max_length=500)] | None, Blank, Text
    ] = None


class PrintRequestJobs(BaseModel):
    job_ids: list[Annotated[int, Field(ge=1, le=2**63 - 1)]] = Field(
        min_length=1, max_length=100
    )
