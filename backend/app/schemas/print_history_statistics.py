"""Administrator reporting on finished jobs for one registered printer."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.db.models import FailureCategory
from app.schemas.print_reviews import PrintReviewRead

StatsPeriod = Literal["7d", "30d", "90d", "1y", "all"]
FinishedPrintState = Literal["completed", "failed", "cancelled"]


class PrintHistoryTotals(BaseModel):
    completed: int
    failed: int
    cancelled: int
    known_cost: int
    total_cost: float | None


class PrintedRevision(BaseModel):
    file_id: int
    model_name: str
    filename: str
    version: int
    label: str | None


class PrintedRevisionTotals(PrintHistoryTotals):
    revision: PrintedRevision | None


class PrinterPrintHistoryRead(BaseModel):
    end_at: datetime
    totals: PrintHistoryTotals
    revisions: list[PrintedRevisionTotals]
    has_more: bool


class PrintHistoryJobRead(BaseModel):
    id: int
    filename: str
    revision: PrintedRevision | None
    state: FinishedPrintState
    occurred_at: datetime
    cost: float | None
    failure_category: FailureCategory | None
    error: str | None
    finish_photo_id: int | None
    review: PrintReviewRead | None
    can_review: bool


class PrintHistoryJobsRead(BaseModel):
    items: list[PrintHistoryJobRead]
    has_more: bool
