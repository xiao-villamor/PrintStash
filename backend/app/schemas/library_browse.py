"""Revision-checked heterogeneous library card contract."""

from enum import Enum
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from app.db.models import Collection, FileRevisionStatus, PrintJobState
from app.db.text_bounds import column_length
from app.schemas.models import (
    ModelBoundingBoxRead,
    ModelFilters,
    ModelListItem,
    ModelSort,
)
from app.schemas.multipart_models import MultipartModelListItem
from app.schemas.previews import ModelPreviewRead


class LibraryView(str, Enum):
    ALL = "all"
    GROUPED = "grouped"
    """Every set, and the Models that no listed set already stands for."""
    MULTIPART = "multipart"


class BrowseKind(str, Enum):
    MODEL = "model"
    MULTIPART = "multipart"


class BrowseQuery(ModelFilters):
    auto_scope: bool = Field(
        default=False,
        description="Expand an empty direct listing to its subtree in the same read.",
    )
    view: LibraryView = LibraryView.ALL
    sort: ModelSort = ModelSort.DATE_DESC
    limit: int = Field(default=60, ge=1, le=100)
    cursor: str | None = Field(default=None, max_length=4096)

    def filters(self) -> ModelFilters:
        return ModelFilters.model_validate(
            self.model_dump(include=set(ModelFilters.model_fields))
        )


class BrowseModel(BaseModel):
    kind: Literal[BrowseKind.MODEL] = BrowseKind.MODEL
    model: ModelListItem


class BrowseMultipart(BaseModel):
    kind: Literal[BrowseKind.MULTIPART] = BrowseKind.MULTIPART
    multipart: MultipartModelListItem


BrowseEntry = Annotated[BrowseModel | BrowseMultipart, Field(discriminator="kind")]


class BrowsePage(BaseModel):
    items: list[BrowseEntry]
    next_cursor: str | None
    total: int = Field(
        ge=0, description="Combined Model and Multipart Model card count."
    )
    browse_revision: str
    authorization_revision: str
    geometry_revision: str | None = Field(
        description="Derived-geometry revision the page depends on; set only when it filters by measured extent."
    )
    effective_direct: bool


class BrowseSelectionQuery(BrowseQuery):
    limit: int = Field(default=10_000, ge=1, le=10_000)


class BrowseSelectionModel(BaseModel):
    id: int
    name: str
    edit_version: int
    collection_id: int | None
    tag_ids: list[int]


class BrowseSelectionMultipart(BaseModel):
    id: int
    name: str


class BrowseSelectionCollection(BaseModel):
    id: int
    path: str


class BrowseSelectionTag(BaseModel):
    id: int
    name: str


class BrowseSelectionPage(BaseModel):
    """What a batch action needs of each listed item; labels are sent once."""

    edit_epoch: str = Field(description="Editing history every edit_version is in.")
    models: list[BrowseSelectionModel]
    multipart: list[BrowseSelectionMultipart]
    collections: list[BrowseSelectionCollection]
    tags: list[BrowseSelectionTag]
    next_cursor: str | None
    total: int = Field(ge=0, description="Items the whole view lists.")
    authorization_revision: str


class BrowseRevisionRead(BaseModel):
    browse_revision: str
    authorization_revision: str
    geometry_revision: str = Field(
        description="Advanced by derived mesh measurements, which browse_revision ignores."
    )


class BrowseThumbnailQuery(BaseModel):
    model_id: list[Annotated[int, Field(gt=0)]] = Field(min_length=1, max_length=24)


class BrowseThumbnail(BaseModel):
    previews: ModelPreviewRead
    model_id: int
    thumbnail_url: str | None
    # Measured with the previews; browse_revision ignores measurements.
    bounding_box: ModelBoundingBoxRead | None


class BrowseThumbnailsRead(BaseModel):
    items: list[BrowseThumbnail]
    authorization_revision: str


class BrowseCardRevisionQuery(BaseModel):
    model_id: list[Annotated[int, Field(gt=0)]] = Field(min_length=1, max_length=100)


class CardPrintOutcome(BaseModel):
    state: PrintJobState
    printer_name: str
    count: int = Field(gt=0)


class BrowseCardRevision(BaseModel):
    model_id: int
    file_id: int
    original_filename: str
    revision_number: int = Field(gt=0)
    revision_label: str | None
    revision_status: FileRevisionStatus | None
    is_recommended: bool
    outcomes: list[CardPrintOutcome] | None = Field(
        description="Every live print of this revision, latest group first; null for readers without access to print history."
    )


class BrowseCardRevisionsRead(BaseModel):
    items: list[BrowseCardRevision] = Field(
        description="One entry per requested Model with a readable G-code revision; any other Model is left out."
    )


class CollectionPreviewQuery(BaseModel):
    collection: str = Field(min_length=1, max_length=column_length(Collection.path))


class LibraryPreviewItem(BaseModel):
    kind: BrowseKind
    id: int
    thumbnail_url: str | None


class CollectionPreviewRead(BaseModel):
    items: list[LibraryPreviewItem] = Field(max_length=4)
    authorization_revision: str
    image_url: str | None = None
