from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from app.db.models.cameras import CameraRole
from app.db.models.types import ApiKeyAccess, PrinterRole
from app.schemas.instants import UtcInstant


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=128)
    password: Optional[str] = Field(default=None, min_length=1, max_length=256)
    api_key: Optional[str] = Field(default=None, min_length=1, max_length=256)
    remember_me: bool = False


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: Optional[str] = None
    scope: str = "write"
    token_type: str = "bearer"


class AuthProvidersRead(BaseModel):
    oidc_enabled: bool = False
    oidc_display_name: str = "Single sign-on"


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh_token: str = Field(min_length=1, max_length=512)


class LogoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh_token: Optional[str] = Field(default=None, max_length=512)


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    email: Optional[str] = None
    is_superuser: bool
    is_active: bool
    oidc_managed: bool = False
    avatar_version: str | None = None
    created_at: UtcInstant
    updated_at: UtcInstant


class UserAccessCounts(BaseModel):
    """How much one person was given; an administrator opens everything besides."""

    user_id: int
    collections: int
    printers: int


class UserAccessOverview(BaseModel):
    printer_count: int
    users: list[UserAccessCounts]


class UserPrinterAccess(BaseModel):
    """One printer as one person sees it; ``None`` is no grant at all."""

    printer_id: int
    name: str
    group: Optional[str]
    role: Optional[PrinterRole]
    camera_role: Optional[CameraRole]


class UserCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=3, max_length=128)
    password: str = Field(min_length=8, max_length=256)
    email: Optional[str] = Field(default=None, max_length=255)


class UserUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Optional[str] = Field(default=None, max_length=255)
    is_superuser: Optional[bool] = None
    is_active: Optional[bool] = None


class UserPasswordUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str = Field(min_length=8, max_length=256)


class ApiKeyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    prefix: str
    created_at: UtcInstant
    last_used_at: Optional[UtcInstant] = None
    access: ApiKeyAccess
    expires_at: Optional[AwareDatetime]

    @field_validator("expires_at", mode="before")
    @classmethod
    def load_utc_expiry(cls, value: object) -> object:
        if isinstance(value, datetime) and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class ApiKeyCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="Programmatic access", min_length=1, max_length=128)
    access: ApiKeyAccess = ApiKeyAccess.ACCOUNT
    expires_at: AwareDatetime | None = None

    @field_validator("expires_at")
    @classmethod
    def require_future_expiry(cls, value: datetime | None) -> datetime | None:
        if value is not None and value <= datetime.now(timezone.utc):
            raise ValueError("API key expiry must be in the future")
        return value


class ApiKeyCreateResponse(ApiKeyRead):
    api_key: str
