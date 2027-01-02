"""Source contract for terminal print jobs and the first monthly report."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import NamedTuple

from sqlalchemy import ColumnElement, case, func, inspect, literal, null, or_, select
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
from app.db.models.types import (
    MONITORING_PROVIDERS,
    PRINT_END_UNEXPLAINED,
    PROVIDER_JOB_DISAPPEARED,
)
from app.db.scopes import live
from app.modules.printing.print_durations import elapsed_seconds
from app.modules.printing.sent_files import is_print
from app.schemas.print_history_statistics import LeftOutPrintReason

TERMINAL_STATES = (
    PrintJobState.COMPLETED,
    PrintJobState.FAILED,
    PrintJobState.CANCELLED,
)

_OVERRULED_BY_BAD = (PrintJobState.COMPLETED, PrintJobState.CANCELLED)
_OVERRULED_BY_GOOD = (PrintJobState.FAILED, PrintJobState.CANCELLED)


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
    started_at: datetime | None
    finished_at: datetime | None
    elapsed_known: bool

    @property
    def observed_duration_s(self) -> int | None:
        """The recorded duration, else the time between a known start and finish."""
        if self.actual_duration_s is not None:
            return self.actual_duration_s
        if self.state is not PrintJobState.COMPLETED or not self.elapsed_known:
            return None
        return elapsed_seconds(self.started_at, self.finished_at)


def _came_out_bad(*reported: PrintJobState) -> ColumnElement[bool]:
    return col(PrintJob.state).in_(reported) & col(PrintJob.id).in_(
        select(col(PrintReview.job_id)).where(
            col(PrintReview.verdict) == PrintVerdict.BAD
        )
    )


def _judged(*verdicts: PrintVerdict) -> ColumnElement[bool]:
    return (
        select(col(PrintReview.job_id))
        .where(
            col(PrintReview.job_id) == col(PrintJob.id),
            col(PrintReview.verdict).in_(verdicts),
        )
        .correlate(PrintJob)
        .exists()
    )


def _came_out_good(*reported: PrintJobState) -> ColumnElement[bool]:
    return col(PrintJob.state).in_(reported) & _judged(PrintVerdict.GOOD)


def _unexplained() -> ColumnElement[bool]:
    """The printer said the print is over and not how, and nobody has answered."""
    return (
        (col(PrintJob.state) == PrintJobState.FAILED)
        & col(PrintJob.error).is_not_distinct_from(PRINT_END_UNEXPLAINED)
        & ~_judged(*PrintVerdict)
    )


def print_outcome() -> ColumnElement[PrintJobState | None]:
    """The result a print counts as, which a person may correct.

    A print that ended counts as the verdict someone gave it, and as nothing
    while only its end is known. ``PrintJob.state`` keeps what the printer
    reported.
    """
    state = inspect(PrintJob).columns["state"].type
    return case(
        (_came_out_bad(*_OVERRULED_BY_BAD), literal(PrintJobState.FAILED, state)),
        (_came_out_good(*_OVERRULED_BY_GOOD), literal(PrintJobState.COMPLETED, state)),
        (_unexplained(), null()),
        else_=col(PrintJob.state),
    )


def counts_as(outcomes: Sequence[PrintJobState]) -> ColumnElement[bool]:
    """``print_outcome()`` is one of these, in a form the state index can answer."""
    counted = col(PrintJob.state).in_(outcomes)
    failed = PrintJobState.FAILED in outcomes
    moved = [state for state in _OVERRULED_BY_BAD if (state in outcomes) is not failed]
    if moved:
        bad = _came_out_bad(*moved)
        counted = counted | bad if failed else counted & ~bad
    completed = PrintJobState.COMPLETED in outcomes
    moved = [
        state for state in _OVERRULED_BY_GOOD if (state in outcomes) is not completed
    ]
    if moved:
        good = _came_out_good(*moved)
        counted = counted | good if completed else counted & ~good
    return counted & ~_unexplained() if failed else counted


def projected_failure_category():
    """Why a print counts as failed: the cause a person gave, else the printer's."""
    reason = (
        select(col(PrintReview.failure_category))
        .where(col(PrintReview.job_id) == col(PrintJob.id))
        .correlate(PrintJob)
        .scalar_subquery()
    )
    return case(
        (
            (col(PrintJob.state) == PrintJobState.FAILED) & ~_judged(PrintVerdict.GOOD),
            func.coalesce(
                reason, col(PrintFailure.category), FailureCategory.UNKNOWN.value
            ),
        ),
        (
            _came_out_bad(*_OVERRULED_BY_BAD),
            func.coalesce(reason, FailureCategory.UNKNOWN.value),
        ),
    ).label("failure_category")


def confirmed_terminal_print() -> ColumnElement[bool]:
    """A read-only monitor losing a live job does not establish a failed print.

    Nor does a printer that says the print is over and not how. Someone saying
    how it came out does. A file that was only sent, or could not be, is no print.
    """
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
    known_end = or_(
        col(PrintJob.error).is_distinct_from(PRINT_END_UNEXPLAINED)
        & or_(
            col(PrintJob.error).is_distinct_from(PROVIDER_JOB_DISAPPEARED),
            col(PrintJob.source) != "external",
            provider.in_(MONITORING_PROVIDERS).is_not(True),
        ),
        _judged(*PrintVerdict),
    )
    return col(PrintJob.state).in_(TERMINAL_STATES) & is_print() & known_end


def _terminal_prints():
    """Every confirmed print and its owners, whether or not those owners are live."""
    return _ended_jobs().where(confirmed_terminal_print())


def _ended_jobs():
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
        .where(live(PrintJob))
    )


def left_out_prints():
    """The prints ``live_terminal_prints`` skips, by reason and outcome.

    A print whose printer and Model are both gone counts once, under its printer.
    """
    prints = _terminal_prints()
    owners_live = live(File) & live(Model) & live(Collection)
    return (
        prints.with_only_columns(
            case(
                (~live(Printer), literal(LeftOutPrintReason.REMOVED_PRINTER.value)),
                else_=literal(LeftOutPrintReason.TRASHED_MODEL.value),
            ).label("reason"),
            print_outcome().label("state"),
            prints.selected_columns.occurred_at,
        )
        .where(~(owners_live & live(Printer)))
        .order_by(None)
    )


def live_terminal_prints():
    """Read the fields shared by the snapshot and incremental report."""
    return _terminal_prints().where(
        live(File), live(Model), live(Collection), live(Printer)
    )


def live_print_facts():
    """The live terminal prints, and the dispatches that never became one.

    A job whose dispatch the printer refused printed nothing, so it has neither
    an outcome nor a time to count it by. It keeps when its dispatch ended.
    """
    jobs = _ended_jobs()
    printed = confirmed_terminal_print()
    dispatched = col(PrintJob.state).in_(TERMINAL_STATES) & (
        col(PrintJob.dispatch_attempts) > 0
    )
    columns = jobs.selected_columns
    ended_at = func.coalesce(col(PrintJob.finished_at), col(PrintJob.created_at))
    return jobs.with_only_columns(
        columns.id,
        columns.printer_id,
        columns.printer_name,
        case((printed, ended_at)).label("occurred_at"),
        case((printed, print_outcome())).label("state"),
        columns.filament_g,
        columns.cost,
        case((dispatched, ended_at)).label("dispatch_ended_at"),
    ).where(
        printed | dispatched, live(File), live(Model), live(Collection), live(Printer)
    )
