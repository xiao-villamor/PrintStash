"""Duration limits shared by environment configuration and the settings API."""

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field

MAX_DAYS = 3650


class Days(BaseModel):
    mode: Literal["days"] = "days"
    days: int = Field(strict=True, ge=1, le=MAX_DAYS)


class Forever(BaseModel):
    mode: Literal["forever"] = "forever"


class Inherit(BaseModel):
    mode: Literal["inherit"] = "inherit"


Retention = Annotated[Days | Forever, Field(discriminator="mode")]
RetentionSelection = Annotated[Days | Forever | Inherit, Field(discriminator="mode")]


def decode_retention(value: str) -> Days | Forever:
    if value == "forever":
        return Forever()
    digits = value.removesuffix("d")
    if (
        len(digits) > 4
        or digits == value
        or not digits.isascii()
        or not digits.isdecimal()
    ):
        raise ValueError("use a duration such as 90d or forever")
    return Days(days=int(digits))


def encode_retention(value: Days | Forever) -> str:
    return f"{value.days}d" if isinstance(value, Days) else "forever"


def _validated_retention(value: str) -> str:
    return encode_retention(decode_retention(value))


RetentionText = Annotated[str, AfterValidator(_validated_retention)]
