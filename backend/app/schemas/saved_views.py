from __future__ import annotations

from typing import Annotated, Optional

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.schemas.instants import UtcInstant
from app.schemas.library_browse import LibraryView
from app.schemas.models import ModelFilters, ModelSort
from app.schemas.printable import ReadyFilter


class SavedViewFilters(ModelFilters):
    model_config = ConfigDict(extra="forbid")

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
    created_at: UtcInstant
    updated_at: UtcInstant


class ModelStarRead(BaseModel):
    model_id: int
    starred: bool
