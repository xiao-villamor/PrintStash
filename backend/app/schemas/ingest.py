"""Request and manifest shapes of the ingestion endpoints.

Job status lives in ``app.schemas.jobs``; every ingest endpoint returns a
``JobAccepted``.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Optional

from pydantic import BaseModel, Field

from app.modules.ingestion.archive_plan import ArchiveIntake
from app.modules.ingestion.nested_archives import ArchiveSkipReason


class UrlIngestRequest(BaseModel):
    """Body for POST /ingest/url.

    ``url`` may be a direct file/.zip link *or* a model *page* on a supported
    host (Printables / Thingiverse); pages are resolved to their download link
    server-side. Authenticated MakerWorld packages are captured by the browser
    extension and uploaded through the inbox. The optional cookie fields remain
    accepted for backwards compatibility; ``makerworld_cookie`` is ignored.
    """

    url: str
    collection: Optional[str] = None
    tags: Optional[str] = None
    makerworld_cookie: Optional[str] = None
    thingiverse_cookie: Optional[str] = None
    # When ``url`` is a *collection*, review the member list before importing
    # instead of auto-importing every member.
    review: bool = False


class KnownFileState(StrEnum):
    """What the library holds of some bytes, the most useful answer first."""

    LIVE = "live"
    FILE_TRASHED = "file_trashed"
    MODEL_TRASHED = "model_trashed"
    FILE_MISSING = "file_missing"


class KnownFilesRequest(BaseModel):
    """Body for POST /ingest/known-files: the digests about to be uploaded."""

    sha256: list[Annotated[str, Field(pattern=r"^[0-9a-fA-F]{64}$")]] = Field(
        min_length=1, max_length=200
    )


class KnownFileRead(BaseModel):
    """The Model that already holds an upload's bytes, one the caller may edit."""

    sha256: str
    state: KnownFileState
    model_id: int
    model_name: str
    collection_label: str | None
    original_filename: str | None


class KnownFilesRead(BaseModel):
    matches: list[KnownFileRead]


class ArchiveEntryRead(BaseModel):
    entry_id: str
    name: str
    size_bytes: int
    file_type: Optional[str] = None  # FileType value if importable, else None
    is_image: bool = False
    is_document: bool = False


class ExpandedArchiveRead(BaseModel):
    """An archive inside the archive, opened as the folder ``path``."""

    path: str
    layer: int


class SkippedArchiveRead(BaseModel):
    """An archive inside the archive that was not opened, and why."""

    path: str
    layer: int
    size_bytes: int
    reason: ArchiveSkipReason


class ArchiveManifest(BaseModel):
    """Returned after staging an archive; entries are selectable for import.

    ``archive_layers`` is how many archive layers the review opened, the
    uploaded archive being layer 1.
    """

    archive_id: str
    archive_name: str
    entries: list[ArchiveEntryRead]
    archive_layers: int
    expanded_archives: list[ExpandedArchiveRead]
    skipped_archives: list[SkippedArchiveRead]


class ArchiveTrashedFileRead(KnownFileRead):
    """An archive entry whose bytes belong to something in the Trash."""

    entry_name: str


class ArchiveTrashedFilesRead(BaseModel):
    matches: list[ArchiveTrashedFileRead]


class ArchiveRestore(BaseModel):
    """The Model an entry was shown to restore from the Trash, and agreed to."""

    entry_name: str
    model_id: int = Field(ge=1)


class ArchiveSelectRequest(BaseModel):
    """Body for POST /ingest/archive/{archive_id}/select."""

    entry_ids: list[str] = []
    names: list[str] = []
    collection: Optional[str] = None
    tags: Optional[str] = None
    intake: ArchiveIntake | None = None
    restore: list[ArchiveRestore] = Field(
        default=[],
        description=(
            "Entries to bring back from the Trash instead of failing. Ask GET "
            "/ingest/archive/{archive_id}/trashed-files for them first."
        ),
    )


class ModelFileRead(BaseModel):
    file_id: str
    name: str
    file_type: str  # stl / gcode / sla / other
    size: Optional[int] = None


class ModelFilesManifest(BaseModel):
    """Returned (as a job result) when a model page exposes multiple files."""

    files_token: str
    page_title: str
    files: list[ModelFileRead]


class FileSelectRequest(BaseModel):
    """Body for POST /ingest/url/files/{files_token}/select."""

    file_ids: list[str]
    collection: Optional[str] = None
    tags: Optional[str] = None


class CollectionMemberRead(BaseModel):
    source_id: str
    title: str
    page_url: str


class CollectionManifest(BaseModel):
    """Returned (as a job result) when a collection URL is imported in review mode."""

    collection_token: str
    collection_name: str
    target_collection: str
    members: list[CollectionMemberRead]


class CollectionSelectRequest(BaseModel):
    """Body for POST /ingest/collection/{collection_token}/select."""

    member_ids: list[str]
    collection: Optional[str] = None
    tags: Optional[str] = None
