"""Whether a completed print came out well."""

from typing import Annotated, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field

from app.db.models.types import FailureCategory, PrintVerdict
from app.schemas.instants import UtcInstant


class GoodPrint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Literal[PrintVerdict.GOOD]


class BadPrint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Literal[PrintVerdict.BAD]
    failure_category: FailureCategory | None = None


PrintReviewWrite = Annotated[GoodPrint | BadPrint, Field(discriminator="verdict")]


class PrintReviewRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    verdict: PrintVerdict
    failure_category: FailureCategory | None
    reviewed_at: UtcInstant


class PrintReviewFields(TypedDict):
    """What every print list says about the verdict of a job."""

    review: PrintReviewRead | None
    can_review: bool
