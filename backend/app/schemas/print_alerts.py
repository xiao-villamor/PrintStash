"""Chronological print outcomes for scheduled checks."""

from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel

from app.db.models import PrintJobState
from app.schemas.instants import UtcInstant, utc_input_validator

AlertInstant = Annotated[AwareDatetime, utc_input_validator("instant_out_of_range")]


class PrintAlert(BaseModel):
    job_id: int
    printer_id: int
    printer_name: str
    finished_at: UtcInstant
    state: Literal[
        PrintJobState.COMPLETED, PrintJobState.CANCELLED, PrintJobState.FAILED
    ]
    outcome_unknown: bool


class PrintAlertPage(BaseModel):
    alerts: list[PrintAlert]
    has_more: bool
