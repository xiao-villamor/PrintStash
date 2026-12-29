"""What a person changes on a machine that its provider declares a control for."""

from printstash_core.printers import PrinterLight, SpeedProfile
from pydantic import BaseModel, ConfigDict, StrictBool


class SetLight(BaseModel):
    model_config = ConfigDict(extra="forbid")

    light: PrinterLight
    on: StrictBool


class SetSpeedProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: SpeedProfile
