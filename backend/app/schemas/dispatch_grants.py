"""Permission to send to one printer, and what has been tried on its machines."""

from enum import StrEnum

from printstash_core.printers import Capability
from printstash_core.printers.evidence import EvidenceLevel
from pydantic import BaseModel, ConfigDict, Field


class DispatchGrantState(StrEnum):
    """Whether PrintStash may send to a printer, and what decides it."""

    OFF = "off"
    GRANTED = "granted"
    CONNECTION_CHANGED = "connection_changed"
    ENABLED_BY_SERVER = "enabled_by_server"
    NEEDS_SERVER = "needs_server"


class ActionEvidence(BaseModel):
    """How far one action has been tried, on the least tried of the machines."""

    action: Capability
    level: EvidenceLevel


class DispatchGrantRead(BaseModel):
    """``address`` is null while the saved connection is incomplete."""

    state: DispatchGrantState
    address: str | None
    machines: list[str]
    evidence: list[ActionEvidence]


class DispatchGrantWrite(BaseModel):
    """``address`` is the one the superuser saw when allowing commands."""

    model_config = ConfigDict(extra="forbid")

    address: str = Field(min_length=1, max_length=512)
