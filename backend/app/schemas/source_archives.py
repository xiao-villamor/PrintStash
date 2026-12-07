"""Archive files listed from Library sources."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from app.modules.ingestion.archive_formats import ArchiveFormat


class SourceArchiveRead(BaseModel):
    id: int
    name: str = Field(description="The archive's file name in its folder.")
    format: ArchiveFormat
    size_bytes: int
    modified_at: datetime | None = Field(
        description="When the source last changed it; null when the source "
        "does not say."
    )
    collection_id: int | None = Field(
        description="The folder's collection; null at the library root."
    )
    library_id: int
    library_name: str


class SourceArchivePage(BaseModel):
    items: list[SourceArchiveRead]
    total: int = Field(description="Archives in the folder, across every page.")
