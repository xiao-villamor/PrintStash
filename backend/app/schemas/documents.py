from __future__ import annotations

from datetime import datetime
from typing import Annotated, Optional

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.db.models import CollectionRole, DocumentKind, DocumentVisibility
from app.schemas.editing import EditingBase


class DocumentListItem(EditingBase):
    id: int
    name: str
    kind: DocumentKind
    collection: Optional[str] = None
    collection_id: Optional[int] = None
    multipart_model_id: Optional[int] = None
    model_id: Optional[int]
    filename: Optional[str] = None
    effective_role: Optional[CollectionRole] = None
    updated_at: datetime


class SharedDocument(BaseModel):
    id: int
    name: str
    collection_id: int
    collection_name: str


class DocumentRead(DocumentListItem):
    model_visibility: DocumentVisibility | None
    body: Optional[str] = None  # markdown content (None for binary docs)


def _require_document_name(value: str) -> str:
    if not value.strip():
        raise ValueError("Document name cannot be blank")
    return value


DocumentName = Annotated[
    str, Field(min_length=1, max_length=255), AfterValidator(_require_document_name)
]


class DocumentCreate(BaseModel):
    """Create a markdown document. Binary docs come in via the upload endpoint."""

    model_config = ConfigDict(extra="forbid")

    name: DocumentName
    collection_id: Optional[int] = None
    multipart_model_id: Optional[int] = None
    model_id: int | None = Field(default=None, gt=0)
    model_visibility: DocumentVisibility | None = None
    body: Optional[str] = Field(default=None, max_length=1_000_000)


class DocumentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: DocumentName | None = None
    model_visibility: DocumentVisibility | None = None
    body: Optional[str] = Field(default=None, max_length=1_000_000)


class DocumentImageUpload(BaseModel):
    url: str
