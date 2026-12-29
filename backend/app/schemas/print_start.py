"""When a queued print may start, as asked for and as planned."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.db.models.types import StartMode
from app.schemas.instants import UtcInstant, utc_input_validator

StartInstant = Annotated[AwareDatetime, utc_input_validator("instant_out_of_range")]


class _StartSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class StartAsap(_StartSchema):
    mode: Literal["asap"] = "asap"


class StartAtTime(_StartSchema):
    mode: Literal[StartMode.AT_TIME]
    at: StartInstant = Field(description="The earliest start, with a UTC offset.")


class StartWhenCheapest(_StartSchema):
    mode: Literal[StartMode.CHEAPEST]
    latest_start_at: StartInstant = Field(
        description="The last acceptable start, with a UTC offset."
    )


StartRequest = Annotated[
    StartAsap | StartAtTime | StartWhenCheapest,
    Field(
        discriminator="mode",
        description=(
            "Start as soon as possible, at a time, or when the printer's electricity "
            "tariff is cheapest before a latest start."
        ),
    ),
]


class CheapestUnavailable(StrEnum):
    """Why a cheapest start cannot be worked out for a queue choice."""

    PICK_PRINTER = "cheapest_start_needs_printer"
    NO_TARIFF = "cheapest_start_no_tariff"
    FIXED_TARIFF = "cheapest_start_fixed_tariff"
    NO_ESTIMATE = "cheapest_start_no_estimate"


class CheapestStart(BaseModel):
    status: Literal["available"] = "available"
    start_at: UtcInstant
    saving_percent: float | None = Field(
        description="Cheaper than starting now; null when the price now is unknown."
    )
    saving_amount: float | None = Field(
        description="In the tariff's currency; null without the printer's power rating."
    )
    currency: str


class CheapestStartUnavailable(BaseModel):
    status: Literal["unavailable"] = "unavailable"
    reason: CheapestUnavailable


CheapestStartRead = Annotated[
    CheapestStart | CheapestStartUnavailable, Field(discriminator="status")
]
