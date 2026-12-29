"""Light, speed and the memory card of a Bambu printer."""

from printstash_core.printers.bambu_device import SpeedProfile
from pydantic import BaseModel, ConfigDict, Field, StrictBool


class SetLight(BaseModel):
    model_config = ConfigDict(extra="forbid")

    on: StrictBool


class SetSpeedProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: SpeedProfile


class CardFileRead(BaseModel):
    name: str
    size_bytes: int
    delete_etag: str = Field(
        description="Send this exact value in If-Match to delete the listed file."
    )
