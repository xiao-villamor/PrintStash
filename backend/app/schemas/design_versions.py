"""Design Version reads and writes: a Model's design history."""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.db.models import DesignVersionOrigin


class DesignVersionParentRead(BaseModel):
    id: int
    number: int


class DesignVersionPrintsRead(BaseModel):
    """Recorded print outcomes of the version's own G-code Revisions."""

    completed: int = 0
    failed: int = 0
    last_printed_at: Optional[datetime] = None


class DesignVersionDimensionsRead(BaseModel):
    """Measured extent of the version's primary geometry."""

    x_mm: float
    y_mm: float
    z_mm: float


class DesignVersionRead(BaseModel):
    id: int
    model_id: int
    number: int
    label: Optional[str] = None
    notes: Optional[str] = None
    origin: DesignVersionOrigin
    created_at: datetime
    created_by: Optional[int] = None
    created_by_name: Optional[str] = None
    archived_at: Optional[datetime] = None
    is_active: bool
    # In recorded order. A parent may lie outside the returned page.
    parents: list[DesignVersionParentRead] = Field(default_factory=list)
    file_count: int = 0
    gcode_count: int = 0
    # The oldest live geometry file, the one the version was published with.
    primary_file_id: Optional[int] = None
    recommended_file_id: Optional[int] = None
    prints: DesignVersionPrintsRead = Field(default_factory=DesignVersionPrintsRead)
    # Slicer estimates of the recommended Revision; None when it has none.
    estimated_filament_g: Optional[float] = None
    estimated_time_s: Optional[int] = None
    dimensions: Optional[DesignVersionDimensionsRead] = None


class DesignVersionPage(BaseModel):
    """Newest first. ``next_before`` continues with older numbers."""

    model_id: int
    active_design_version_id: Optional[int] = None
    total: int
    items: list[DesignVersionRead]
    next_before: Optional[int] = None


class DesignVersionActivate(BaseModel):
    # The active version the caller saw; a concurrent activation is refused.
    expected_active_version_id: int = Field(ge=1)


class DesignVersionUpdate(BaseModel):
    label: Optional[str] = Field(default=None, max_length=128)
    notes: Optional[str] = Field(default=None, max_length=4096)
    archived: Optional[bool] = None


class DesignVersionPreflight(BaseModel):
    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    parent_version_ids: list[int] = Field(default_factory=list, max_length=8)


class DesignVersionPreflightRead(BaseModel):
    """Whether geometry with this digest can found a new version here.

    ``duplicate`` names the version of this Model that already holds it.
    ``conflict`` names another Model only when the caller may view it.
    """

    status: Literal["available", "duplicate", "conflict"]
    design_version_id: Optional[int] = None
    design_version_number: Optional[int] = None
    model_id: Optional[int] = None
    model_name: Optional[str] = None
