"""Public Connect administration contract. Addresses and printer secrets stay local."""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Device = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]


class ConnectApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fingerprint: Digest


class ConnectBind(ConnectApproval):
    printer: Device
    generation: Digest


class ConnectPrinter(BaseModel):
    id: Device
    name: str = Field(min_length=1, max_length=128)
    provider: Literal["moonraker", "bambu_lan"]
    generation: Digest
    upload: bool = Field(strict=True)
    start: bool = Field(strict=True)
    printer_id: int | None = None

    @model_validator(mode="after")
    def check_policy(self) -> Self:
        if self.start and not self.upload:
            raise ValueError("connect_invalid")
        return self


class ConnectSite(BaseModel):
    id: Device
    state: Literal["unpaired", "pending", "offline", "online", "revoked"]
    fingerprint: Digest | None
    printers: list[ConnectPrinter] = Field(max_length=1024)

    @model_validator(mode="after")
    def check_identity(self) -> Self:
        if self.state in {"online", "pending"} and self.fingerprint is None:
            raise ValueError("connect_invalid")
        if len({printer.id for printer in self.printers}) != len(self.printers):
            raise ValueError("connect_invalid")
        if self.printers and (
            self.state not in {"online", "offline"} or self.fingerprint is None
        ):
            raise ValueError("connect_invalid")
        return self


class ConnectSites(BaseModel):
    enabled: bool
    sites: list[ConnectSite]


class ConnectInvite(BaseModel):
    invitation: str = Field(min_length=1, max_length=65536)
