from __future__ import annotations

from enum import Enum
from typing import Annotated, Literal, Optional

from printstash_core.search.passages import SubjectType
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.schemas.instants import UtcInstant
from app.schemas.library_browse import LibraryView
from app.schemas.models import ModelFilters, ModelSort
from app.schemas.printable import ReadyFilter


class SavedViewSection(str, Enum):
    """The screen a view opens on, whichever menu it is chosen from."""

    MODELS = "models"
    DOCUMENTS = "documents"
    SEARCH = "search"


class CollectionScope(str, Enum):
    HERE = "here"
    ALL = "all"


class SavedViewDestination(str, Enum):
    LIBRARY = "library"
    COLLECTION = "collection"
    UNCONFIRMED = "unconfirmed"
    UNAVAILABLE = "unavailable"


class SavedViewFilters(ModelFilters):
    model_config = ConfigDict(extra="forbid")

    collection_id: int | None = Field(
        default=None,
        gt=0,
        description="Identity of the collection; `collection` is only its path today.",
    )
    section: SavedViewSection = SavedViewSection.MODELS
    scope: CollectionScope | None = Field(
        default=None, description="Unset lets the collection decide."
    )
    mode: Literal["lexical", "hybrid"] | None = Field(
        default=None, description="How Search matches; other screens match words."
    )
    result_types: list[SubjectType] = Field(
        default_factory=list, max_length=len(SubjectType)
    )

    # Omitted by existing API clients; their historical presentation is Everything.
    library_view: LibraryView = LibraryView.ALL
    sort: ModelSort | None = None
    ready: ReadyFilter | None = Field(
        default=None, description="Set when the view lists what can print now."
    )


def _normalize_name(value: str) -> str:
    name = value.strip()
    if not name:
        raise ValueError("Saved view name cannot be blank")
    return name


SavedViewName = Annotated[
    str, Field(min_length=1, max_length=128), AfterValidator(_normalize_name)
]


class SavedViewCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: SavedViewName
    filters: SavedViewFilters


class SavedViewUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: SavedViewName | None = None
    filters: Optional[SavedViewFilters] = None


class SavedViewRead(BaseModel):
    id: int
    name: str
    filters: SavedViewFilters
    destination: SavedViewDestination = Field(
        description=(
            "Where the view looks. An unconfirmed one names a path that may belong "
            "to another collection now; an unavailable one names nothing."
        )
    )
    created_at: UtcInstant
    updated_at: UtcInstant


class ModelStarRead(BaseModel):
    model_id: int
    starred: bool
