"""Wire contracts for camera management and image access."""

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints

from app.db.models.cameras import (
    CameraHardware,
    CameraHttpAuth,
    CameraKind,
    CameraRole,
    CameraTranscode,
)
from app.schemas.instants import UtcInstant

CameraName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
]
CameraUrl = Annotated[SecretStr, Field(min_length=1, max_length=4096)]


class CameraCredential(BaseModel):
    # Keep both fields secret even when an input is rejected.
    mode: CameraHttpAuth
    username: SecretStr = Field(min_length=1, max_length=256)
    password: SecretStr = Field(max_length=1024)


class CameraSourceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: CameraKind
    url: CameraUrl | None = None
    credential: CameraCredential | None = None
    webcam_id: str | None = Field(default=None, max_length=128)
    transcode: CameraTranscode = CameraTranscode.NONE
    hardware: CameraHardware = CameraHardware.NONE


class CameraCreate(CameraSourceInput):
    name: CameraName
    enabled: bool = True
    is_primary: bool = False


class CameraUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: CameraName | None = None
    enabled: bool | None = None
    is_primary: bool | None = None
    url: CameraUrl | None = None
    credential: CameraCredential | None = None
    transcode: CameraTranscode | None = None
    hardware: CameraHardware | None = None


class CameraRead(BaseModel):
    id: UUID
    name: str
    kind: CameraKind
    enabled: bool
    is_primary: bool
    has_credential: bool
    can_live: bool
    transcode: CameraTranscode
    hardware: CameraHardware
    updated_at: UtcInstant


class CameraCatalog(BaseModel):
    printer_name: str
    role: CameraRole
    can_configure_source: bool
    gateway_configured: bool
    chamber_available: bool
    sources_enabled: bool
    photo_on_finish: bool
    cameras: list[CameraRead]


class FinishPhotoSetting(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class CameraPermissionRead(BaseModel):
    user_id: int
    role: CameraRole


class CameraPermissionWrite(BaseModel):
    role: CameraRole


class AdvertisedCamera(BaseModel):
    id: str
    name: str
