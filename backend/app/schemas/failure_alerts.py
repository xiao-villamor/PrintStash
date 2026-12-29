"""Failure alerts: the vault's detector, a printer's switch, and what it suspects."""

from enum import StrEnum
from typing import Annotated
from urllib.parse import urlsplit

from printstash_core.networking.url_safety import UnsafeUrlError, normalize_http_url
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.db.models.failure_alerts import DetectorProblem, FailureSensitivity
from app.schemas.instants import UtcInstant


def _service_address(value: str) -> str:
    try:
        address = normalize_http_url(value)
    except UnsafeUrlError as exc:
        raise ValueError("invalid_address") from exc
    parts = urlsplit(address)
    if parts.query or parts.fragment:
        raise ValueError("invalid_address")
    return address.rstrip("/")


ServiceAddress = Annotated[
    str, Field(min_length=1, max_length=512), AfterValidator(_service_address)
]


class FailureDetectorWrite(BaseModel):
    """Omit ``access_token`` to keep the saved one; ``null`` removes it."""

    model_config = ConfigDict(extra="forbid")

    url: ServiceAddress
    photo_base_url: ServiceAddress
    access_token: Annotated[str, Field(min_length=1, max_length=512)] | None = Field(
        default=None, repr=False
    )


class FailureDetectorRead(BaseModel):
    url: str
    photo_base_url: str
    has_access_token: bool
    problem: DetectorProblem | None
    checked_at: UtcInstant | None


class FailureDetectorState(BaseModel):
    detector: FailureDetectorRead | None
    public_url: str | None


class FailureDetectorTest(BaseModel):
    problem: DetectorProblem | None


class FailureWatchStatus(StrEnum):
    NOT_CONFIGURED = "not_configured"
    OFF = "off"
    IDLE = "idle"
    STARTING = "starting"
    WATCHING = "watching"
    PAUSED = "paused"
    NO_CAMERA = "no_camera"
    CAMERA_UNAVAILABLE = "camera_unavailable"
    DETECTOR_UNAVAILABLE = "detector_unavailable"
    DELAYED = "delayed"


class PrintFailureAlertRead(BaseModel):
    """``photo_id`` is null without a photo or without access to the camera."""

    id: int
    job_id: int
    raised_at: UtcInstant
    photo_id: int | None


class PrinterFailureAlertsWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    sensitivity: FailureSensitivity


class PrinterFailureAlertsRead(BaseModel):
    enabled: bool
    sensitivity: FailureSensitivity
    status: FailureWatchStatus
    checked_at: UtcInstant | None
    alert: PrintFailureAlertRead | None
