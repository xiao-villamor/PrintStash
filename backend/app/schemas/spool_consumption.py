"""Administrative Spoolman ownership and consumption wire contracts."""

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.db.models.spool_consumption import (
    SpoolConsumptionBasis,
    SpoolConsumptionReason,
    SpoolConsumptionResolution,
)
from app.schemas.editing import EditingBase


class SpoolOwnershipReason(StrEnum):
    INTEGRATION_DISABLED = "integration_disabled"
    WRITE_DISABLED = "write_disabled"
    COMPONENT_ABSENT = "component_absent"
    SLICER_ESTIMATE = "slicer_estimate"
    NATIVE_ACTIVE = "native_active"
    NATIVE_PENDING = "native_pending"
    NOT_CONFIGURED = "not_configured"
    PROVIDER_UNSUPPORTED = "provider_unsupported"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    PROVIDER_PERMISSION_DENIED = "provider_permission_denied"
    PROVIDER_TIMEOUT = "provider_timeout"
    EVIDENCE_INCOMPLETE = "evidence_incomplete"
    CONTROLLER_IDENTITY_UNAVAILABLE = "controller_identity_unavailable"
    NATIVE_INACTIVE = "native_inactive"
    NATIVE_OFFLINE = "native_offline"
    CONFIGURATION_CHANGED = "configuration_changed"


class SpoolOwnershipRead(BaseModel):
    printer_id: int
    owner: Literal["disabled", "printstash", "native", "unknown"]
    reason: SpoolOwnershipReason
    observed_at: datetime
    fresh_until: datetime
    active_spool_id: int | None


class SpoolConsumptionRead(EditingBase):
    id: int
    print_job_id: int
    printer_id: int
    printer_name: str
    spool_id: int | None
    feed_key: str | None
    grams: float
    basis: SpoolConsumptionBasis
    state: Literal["applied", "needs_review", "reconciled"]
    reason: SpoolConsumptionReason
    effect: Literal["none", "possible", "confirmed", "native_tracking"]
    finished_at: datetime
    observed_at: datetime | None
    target_matches_current: bool
    can_reconcile: bool
    resolution: SpoolConsumptionResolution | None
    resolved_at: datetime | None


class SpoolConsumptionPage(BaseModel):
    items: list[SpoolConsumptionRead]
    next_cursor: str | None


class SpoolConsumptionSpool(BaseModel):
    """The spool that was in a tray nobody chose for the print."""

    model_config = ConfigDict(extra="forbid")
    spool_id: int = Field(ge=1)
    spool_selection_target: str = Field(min_length=1, max_length=70)


class SpoolConsumptionReconcile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resolution: SpoolConsumptionResolution
