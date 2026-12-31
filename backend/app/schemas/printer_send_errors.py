"""Refusals published for a printer upload."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class SendDomainError(BaseModel):
    model_config = ConfigDict(extra="forbid")

    detail: Literal[
        "integer_out_of_range",
        "spool_id_invalid",
        "spool_plan_mixes_whole_print_and_tools",
        "spool_plan_duplicate_tool",
        "spool_plan_unknown_tool",
    ]


class SendValidationIssue(BaseModel):
    loc: list[str | int]
    type: str
    msg: str


class SendValidationError(BaseModel):
    model_config = ConfigDict(extra="forbid")

    detail: Literal["request_validation_failed"]
    errors: list[SendValidationIssue] = Field(min_length=1)
