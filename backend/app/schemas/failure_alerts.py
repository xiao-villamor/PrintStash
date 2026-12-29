"""Failure alerts: the vault's detector, a printer's switch, and what it suspects."""

from enum import StrEnum
from typing import Annotated, Literal
from urllib.parse import urlsplit

from printstash_core.networking.url_safety import UnsafeUrlError, normalize_http_url
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.db.models.failure_alerts import (
    DetectorKind,
    DetectorProblem,
    FailureSensitivity,
)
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


class _DetectorHealth(BaseModel):
    problem: DetectorProblem | None
    checked_at: UtcInstant | None


class DetectorServerRead(_DetectorHealth):
    kind: Literal[DetectorKind.SERVER] = DetectorKind.SERVER
    url: str
    photo_base_url: str
    has_access_token: bool


class DetectorModelRead(_DetectorHealth):
    kind: Literal[DetectorKind.MODEL] = DetectorKind.MODEL


class ModelInstallProblem(StrEnum):
    """Why the model could not be installed."""

    NO_SPACE = "no_space"
    DOWNLOAD_FAILED = "download_failed"
    WRONG_FILE = "wrong_file"
    DOES_NOT_RUN = "does_not_run"
    INTERRUPTED = "interrupted"


class ModelInstalling(BaseModel):
    """``progress`` is the part downloaded, from 0 to 1."""

    state: Literal["installing"] = "installing"
    job_id: str
    progress: float


class ModelInstallFailed(BaseModel):
    state: Literal["failed"] = "failed"
    problem: ModelInstallProblem


class FailureModelRead(BaseModel):
    """Obico's model: where it comes from, and its last installation if unfinished."""

    size_bytes: int
    source_url: str
    installation: (
        Annotated[ModelInstalling | ModelInstallFailed, Field(discriminator="state")]
        | None
    )


class FailureDetectorState(BaseModel):
    """``model`` is null where PrintStash cannot run one, as in the lite image."""

    detector: (
        Annotated[DetectorServerRead | DetectorModelRead, Field(discriminator="kind")]
        | None
    )
    model: FailureModelRead | None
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
