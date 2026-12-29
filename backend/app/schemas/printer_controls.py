"""What a person changes on a machine that its provider declares a control for."""

from printstash_core.printers import PrinterLight, SpeedProfile
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool


class SetLight(BaseModel):
    model_config = ConfigDict(extra="forbid")

    light: PrinterLight
    on: StrictBool


class SetSpeedProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: SpeedProfile


class PrintObjectRead(BaseModel):
    """One object of a print, under the name that the printer gives it."""

    model_config = ConfigDict(from_attributes=True)

    name: str
    center: tuple[float, float] | None
    skipped: bool
    printing: bool


class PrintObjectsRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    filename: str
    started_at: AwareDatetime | None
    objects: list[PrintObjectRead]


class SkipObject(BaseModel):
    """The object, and the run of the file in which the person saw it."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=1024)
    filename: str = Field(min_length=1, max_length=1024)
    started_at: AwareDatetime | None
