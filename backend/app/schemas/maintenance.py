from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.db.models import (
    VaultAuditFindingState,
    VaultAuditMode,
    VaultAuditRunState,
    VaultAuditSeverity,
)
from app.schemas.instants import UtcInstant


class VaultAuditCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: VaultAuditMode = VaultAuditMode.QUICK


class VaultAuditFindingRead(BaseModel):
    id: int
    run_id: int
    code: str
    severity: VaultAuditSeverity
    resource_type: str
    resource_identifier: str
    repair_action: str | None = None
    state: VaultAuditFindingState
    details: dict = Field(default_factory=dict)
    # The stored details are not a JSON object: ``details`` is empty and a
    # repair is refused rather than acting on a guessed target.
    details_unreadable: bool = False
    created_at: UtcInstant
    resolved_at: UtcInstant | None = None
    resolved_by: int | None = None


class VaultAuditRunRead(BaseModel):
    id: int
    requested_by: int
    mode: VaultAuditMode
    state: VaultAuditRunState
    info_count: int
    warning_count: int
    critical_count: int
    progress: float
    current_phase: str | None = None
    error_code: str | None = None
    started_at: UtcInstant | None = None
    finished_at: UtcInstant | None = None
    created_at: UtcInstant
    trigger: str = "manual"
    scope: str = "vault"
    scheduled_for: UtcInstant | None = None
    deadline_at: UtcInstant | None = None
    baseline_run_id: int | None = None
    planned_bytes: int = 0
    bytes_read: int = 0
    findings: list[VaultAuditFindingRead] = Field(default_factory=list)
