"""Public contracts for metering. Neither credentials nor LAN targets are read models."""

from datetime import datetime
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)

from app.db.models.energy import EnergyHealth, EnergyProvider, Quantity

Name = Annotated[str, Field(min_length=1, max_length=100)]
Sensor = Annotated[str, Field(pattern=r"^sensor\.[a-z0-9_]+$", max_length=255)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Version(Input):
    version: int = Field(ge=1)


class Credentials(Input):
    username: SecretStr | None = Field(default=None, min_length=1, max_length=128)
    token: SecretStr | None = None
    allow_http: bool = False

    @field_validator("token", "username")
    @classmethod
    def validate_token(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            raw = value.get_secret_value()
            if (
                not raw.strip()
                or len(raw) > 8192
                or raw.startswith("enc:v1:")
                or any(ord(c) < 32 for c in raw)
            ):
                raise ValueError("invalid_token")
        return value

    def validate_endpoint(self, endpoint: str) -> None:
        # The transport independently validates DNS and the connected peer on every request.
        parsed = urlsplit(endpoint)
        if (
            parsed.scheme
            not in ({"https", "http"} if self.allow_http else {"https", "mqtts"})
            or (
                parsed.scheme == "mqtts"
                and (not parsed.port or not endpoint.startswith("mqtts://"))
            )
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
            or parsed.port == 0
            or any(c in endpoint for c in "\\?#%")
            or any(c.isspace() for c in endpoint)
        ):
            raise ValueError("invalid_endpoint")

    def validate_provider(self, provider: EnergyProvider, endpoint: str | None) -> None:
        mqtt = provider == EnergyProvider.TASMOTA
        if endpoint and mqtt != (urlsplit(endpoint).scheme == "mqtts"):
            raise ValueError("invalid_protocol")
        if mqtt and (self.allow_http or not self.username or not self.token):
            raise ValueError("mqtt_credentials_required")
        if mqtt and self.token and len(self.token.get_secret_value().encode()) > 1024:
            raise ValueError("invalid_mqtt_credential")
        if not mqtt and self.username is not None:
            raise ValueError("unexpected_username")


class ConnectionCreate(Credentials):
    name: Name
    provider: EnergyProvider
    endpoint: str = Field(max_length=512)

    @model_validator(mode="after")
    def check(self) -> Self:
        self.validate_endpoint(self.endpoint)
        self.validate_provider(self.provider, self.endpoint)
        if self.provider == EnergyProvider.HOME_ASSISTANT and not self.token:
            raise ValueError("token_required")
        return self


class ConnectionPatch(Credentials, Version):
    name: Name | None = None
    endpoint: str | None = Field(default=None, max_length=512)

    @model_validator(mode="after")
    def check(self) -> Self:
        if self.username is not None and not self.token:
            raise ValueError("token_required")
        if self.endpoint is not None:
            self.validate_endpoint(self.endpoint)
            if "token" not in self.model_fields_set:
                raise ValueError("new_destination_requires_credential")
        elif "allow_http" in self.model_fields_set:
            raise ValueError("endpoint_required")
        if (
            self.name is None
            and self.endpoint is None
            and "token" not in self.model_fields_set
        ):
            raise ValueError("empty_update")
        return self


class ConnectionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    provider: EnergyProvider
    version: int
    health: EnergyHealth
    allow_http: bool
    last_success: datetime | None
    error_code: str | None


class ConnectionPage(BaseModel):
    items: list[ConnectionRead]
    next_cursor: int | None


class ProbeRequest(Version):
    physical_id: str | None = Field(default=None, min_length=1, max_length=160)
    energy_entity: Sensor | None = None
    power_entity: Sensor | None = None
    topic: str | None = Field(
        default=None, pattern=r"^tele/[a-zA-Z0-9_-]{1,64}/SENSOR$"
    )
    output: int | None = Field(default=None, ge=0, le=31)
    confirmed_total: bool = False
    derived: bool = False
    cadence_s: Literal[5, 15, 30, 60] = 30
    publication_s: int = Field(default=30, ge=1, le=3600)
    max_power_w: int = Field(default=3600, ge=1, le=100000)

    @model_validator(mode="after")
    def check(self) -> Self:
        if self.energy_entity and self.energy_entity == self.power_entity:
            raise ValueError("different_sensors_required")
        if self.topic and (
            self.energy_entity
            or self.power_entity
            or self.output is not None
            or not self.physical_id
        ):
            raise ValueError("invalid_channel")
        if self.output is not None and (self.energy_entity or self.power_entity):
            raise ValueError("invalid_channel")
        if (
            self.power_entity or self.energy_entity or self.output is not None
        ) and not self.physical_id:
            raise ValueError("dedicated_outlet_required")
        return self


class ProbeAccepted(BaseModel):
    job_id: str
    probe_id: UUID
    expires_at: datetime


class SensorRead(BaseModel):
    entity_id: str
    name: str | None = None
    quantity: Quantity
    unit: str
    value: int
    observed_at: datetime
    verified_time: bool


class ProbeEvidence(BaseModel):
    sensors: list[SensorRead]
    fingerprint: str | None = None


class ProbeRead(BaseModel):
    probe_id: UUID
    expires_at: datetime
    health: EnergyHealth
    error_code: str | None
    sensors: list[SensorRead]
    bindable: bool


class BindingWrite(Input):
    probe_id: UUID
    previous_id: int | None
    immediate: bool = False


class BindingRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    connection_id: int
    physical_id: str
    energy_entity: str | None
    power_entity: str | None
    cadence_s: int
    publication_s: int
    max_power_w: int
    derived: bool
    started_at: datetime
    health: EnergyHealth
    last_success: datetime | None
    error_code: str | None


class Point(BaseModel):
    binding_id: int
    quantity: Quantity
    observed_at: datetime
    value: int
    verified_time: bool
    epoch: int


class MeterRead(BaseModel):
    health: EnergyHealth | None
    last_success: datetime | None
    next_due: datetime | None
    error_code: str | None
    points: list[Point]
    truncated: bool
