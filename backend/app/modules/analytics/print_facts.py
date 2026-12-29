"""Source contract for terminal print jobs and the first monthly report."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import NamedTuple

from sqlalchemy import ColumnElement, case, func, inspect, literal, or_, select
from sqlmodel import col

from app.db.models import (
    Collection,
    FailureCategory,
    File,
    Model,
    Printer,
    PrintFailure,
    PrintJob,
    PrintJobState,
    PrintReview,
    PrintVerdict,
    ProductionAttempt,
)
from app.db.models.types import MONITORING_PROVIDERS, PROVIDER_JOB_DISAPPEARED
from app.db.scopes import live

_TERMINAL_STATES = (
    PrintJobState.COMPLETED,
    PrintJobState.FAILED,
    PrintJobState.CANCELLED,
)

REVIEWED_STATES = (PrintJobState.COMPLETED, PrintJobState.CANCELLED)
"""The endings a person may judge; a failed print already says how it came out."""


@dataclass(frozen=True)
class MonthlyPrinterTotals:
    month: date
    printer_id: int | None
    printer_name: str | None
    completed: int
    failed: int
    cancelled: int
    filament_g: float | None
    total_cost: float | None
    known_filament: int
    known_cost: int


class DashboardPrint(NamedTuple):
    """The terminal job data shared by both Statistics readers."""

    state: PrintJobState
    cost: float | None
    filament_g: float | None
    filament_used_g: float | None
    actual_duration_s: int | None
    occurred_at: datetime
    collection_id: int | None
    model_id: int
    model_name: str | None
    collection_name: str | None
    collection_path: str | None
    printer_id: int | None
    registered_printer_name: str | None
    printer_name: str | None
    material_type: str | None
    material_brand: str | None
    estimated_time_s: int | None


def _came_out_bad(*reported: PrintJobState) -> ColumnElement[bool]:
    return col(PrintJob.state).in_(reported) & col(PrintJob.id).in_(
        select(col(PrintReview.job_id)).where(
            col(PrintReview.verdict) == PrintVerdict.BAD
        )
    )


def _stopped_but_good() -> ColumnElement[bool]:
    good = (
        select(col(PrintReview.job_id))
        .where(
            col(PrintReview.job_id) == col(PrintJob.id),
            col(PrintReview.verdict) == PrintVerdict.GOOD,
        )
        .correlate(PrintJob)
        .exists()
    )
    return (col(PrintJob.state) == PrintJobState.CANCELLED) & good


def print_outcome() -> ColumnElement[PrintJobState]:
    """The result a print counts as, which a person may correct.

    A completed or stopped print counts as the verdict someone gave it.
    ``PrintJob.state`` keeps what the printer reported.
    """
    state = inspect(PrintJob).columns["state"].type
    return case(
        (_came_out_bad(*REVIEWED_STATES), literal(PrintJobState.FAILED, state)),
        (_stopped_but_good(), literal(PrintJobState.COMPLETED, state)),
        else_=col(PrintJob.state),
    )


def counts_as(outcomes: Sequence[PrintJobState]) -> ColumnElement[bool]:
    """``print_outcome()`` is one of these, in a form the state index can answer."""
    counted = col(PrintJob.state).in_(outcomes)
    failed = PrintJobState.FAILED in outcomes
    judged_bad = [
        state for state in REVIEWED_STATES if (state in outcomes) is not failed
    ]
    if judged_bad:
        bad = _came_out_bad(*judged_bad)
        counted = counted | bad if failed else counted & ~bad
    completed = PrintJobState.COMPLETED in outcomes
    if completed is not (PrintJobState.CANCELLED in outcomes):
        good = _stopped_but_good()
        counted = counted | good if completed else counted & ~good
    return counted


def projected_failure_category():
    reason = (
        select(col(PrintReview.failure_category))
        .where(col(PrintReview.job_id) == col(PrintJob.id))
        .correlate(PrintJob)
        .scalar_subquery()
    )
    return case(
        (
            col(PrintJob.state) == PrintJobState.FAILED,
            func.coalesce(col(PrintFailure.category), FailureCategory.UNKNOWN.value),
        ),
        (
            _came_out_bad(*REVIEWED_STATES),
            func.coalesce(reason, FailureCategory.UNKNOWN.value),
        ),
    ).label("failure_category")


def confirmed_terminal_print() -> ColumnElement[bool]:
    """A read-only monitor losing a live job does not establish a failed print."""
    recorded_provider = (
        select(col(ProductionAttempt.provider))
        .where(
            col(ProductionAttempt.job_id) == col(PrintJob.id),
            col(ProductionAttempt.is_current),
        )
        .correlate(PrintJob)
        .scalar_subquery()
    )
    provider = func.coalesce(recorded_provider, col(Printer.provider))
    return col(PrintJob.state).in_(_TERMINAL_STATES) & or_(
        col(PrintJob.error).is_distinct_from(PROVIDER_JOB_DISAPPEARED),
        col(PrintJob.source) != "external",
        provider.in_(MONITORING_PROVIDERS).is_not(True),
    )


def live_terminal_prints():
    """Read the fields shared by the snapshot and incremental report."""
    return (
        select(
            col(PrintJob.id),
            col(PrintJob.printer_id),
            col(Printer.name).label("printer_name"),
            func.coalesce(col(PrintJob.finished_at), col(PrintJob.created_at)).label(
                "occurred_at"
            ),
            print_outcome().label("state"),
            col(PrintJob.filament_g_effective).label("filament_g"),
            col(PrintJob.cost),
        )
        .select_from(PrintJob)
        .join(File, col(File.id) == PrintJob.file_id)
        .join(
            Model,
            (col(Model.id) == PrintJob.model_id) & (col(Model.id) == File.model_id),
        )
        .outerjoin(Collection, col(Collection.id) == Model.collection_id)
        .outerjoin(Printer, col(Printer.id) == PrintJob.printer_id)
        .where(
            live(PrintJob),
            live(File),
            live(Model),
            live(Collection),
            live(Printer),
            confirmed_terminal_print(),
        )
    )
