"""When a queued print may start: the plan, its clock, and a missed window.

A plan is an earliest start, plus the latest one a person accepted when they
asked for cheap electricity. Before the earliest start the dispatcher does not
see the job. After it, the job is an ordinary candidate and every routing,
filament, bed and maintenance check runs then. A job that could not start by its
latest start waits for a person instead of starting at a price nobody chose.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from printstash_core.gcode import declared_print_artifact_format
from sqlalchemy import ColumnElement, and_, or_
from sqlalchemy.orm import aliased
from sqlmodel import Session, col, func, select

from app.core.errors import OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    File,
    Metadata,
    Printer,
    PrintJob,
    RoutingStrategy,
    ScheduleHoldReason,
    StartMode,
)
from app.db.models.energy_tariffs import TariffKind
from app.db.models.printing import SCHEDULED_START_PREDICATE
from app.db.scopes import live
from app.db.transactions import begin_write
from app.modules.printing import needs_you
from app.modules.printing.costing import sliced_metadata
from app.modules.printing.energy.cheapest_start import (
    PricedStart,
    TariffPeriod,
    cheapest_start,
    is_flat,
    rate_from,
)
from app.modules.printing.energy.tariff_revisions import (
    calendar_for,
    revisions_for_starts,
)
from app.modules.printing.native_dispatch import effective_capabilities
from app.modules.printing.printer_names import FleetMachines, MachineFit
from app.modules.printing.printer_provider import (
    CapabilityLookup,
    can_schedule_printer,
    capabilities_for_provider,
    routing_capabilities,
)
from app.modules.printing.production_costing import printer_power_watts
from app.schemas.energy_tariffs import TariffCalendar
from app.schemas.print_start import (
    CheapestStart,
    CheapestStartRead,
    CheapestStartUnavailable,
    CheapestUnavailable,
    StartAsap,
    StartAtTime,
    StartRequest,
)

MAX_AT_TIME = timedelta(days=366)
MAX_CHEAPEST = timedelta(days=14)
BED_NOT_RELEASED = "bed_release_required"
KEPT_FOR_SCHEDULED_PRINT = "kept_for_scheduled_print"
PRINTER_REPORTS_ERROR = "printer_reports_error"
_REVISION_MARGIN = timedelta(minutes=1)
WAITS_FOR_A_PRINTER = frozenset(
    {
        "printer_unavailable",
        "default_printer_unavailable",
        "no_eligible_printer",
        BED_NOT_RELEASED,
        KEPT_FOR_SCHEDULED_PRINT,
        PRINTER_REPORTS_ERROR,
    }
)


@dataclass(frozen=True, slots=True)
class StartTarget:
    """What will print and where it may go: all a cheapest start depends on."""

    file_id: int
    plate_index: int | None
    strategy: RoutingStrategy
    printer_id: int | None
    target_group: str | None

    @classmethod
    def of(cls, job: PrintJob) -> "StartTarget":
        return cls(
            job.file_id,
            job.plate_index,
            job.routing_strategy,
            job.printer_id if job.routing_strategy is RoutingStrategy.MANUAL else None,
            job.target_group,
        )


@dataclass(frozen=True, slots=True)
class StartPlan:
    mode: StartMode
    at: datetime
    latest: datetime | None


@dataclass(frozen=True, slots=True)
class _CheapestChoice:
    start: PricedStart
    now: PricedStart | None
    duration: timedelta
    printers: tuple[Printer, ...]


def _naive(value: datetime) -> datetime:
    return ensure_utc(value).replace(tzinfo=None)


def due(now: datetime) -> ColumnElement[bool]:
    """Jobs whose earliest start has come, or that never had one."""
    start = col(PrintJob.scheduled_start_at)
    return or_(start.is_(None), start <= _naive(now))


def not_due_until(job: PrintJob, now: datetime) -> datetime | None:
    """The start a waiting job still has ahead of it, or None once it may start."""
    start = job.scheduled_start_at
    return start if start is not None and start > _naive(now) else None


def _batch_began() -> ColumnElement[bool]:
    """Another copy of the batch has started, so this one follows it at once."""
    sibling = aliased(PrintJob)
    return (
        select(sibling.id)
        .where(
            col(sibling.batch_id) == col(PrintJob.batch_id),
            or_(
                col(sibling.started_at) >= col(PrintJob.scheduled_start_at),
                col(sibling.dispatch_claimed_at) >= col(PrintJob.scheduled_start_at),
            ),
        )
        .correlate(PrintJob)
        .exists()
    )


def _missed(now: datetime) -> ColumnElement[bool]:
    """A latest start that passed. It governs a batch's first copy to start."""
    return and_(
        col(PrintJob.latest_start_at).is_not(None),
        col(PrintJob.latest_start_at) < _naive(now),
        or_(col(PrintJob.batch_id).is_(None), ~_batch_began()),
    )


def may_start(now: datetime) -> ColumnElement[bool]:
    return and_(due(now), ~_missed(now))


def next_start(session: Session, now: datetime) -> datetime | None:
    """The first moment a waiting job becomes a candidate."""
    return session.exec(
        select(func.min(col(PrintJob.scheduled_start_at))).where(
            SCHEDULED_START_PREDICATE,
            col(PrintJob.scheduled_start_at) > _naive(now),
            col(PrintJob.hold_reason).is_(None),
            live(PrintJob),
        )
    ).one()


def hold_missed(session: Session, now: datetime) -> int:
    """Hand every job that missed its window to a person. Commits."""
    overdue = (
        select(PrintJob)
        .where(
            SCHEDULED_START_PREDICATE,
            col(PrintJob.scheduled_start_at) <= _naive(now),
            col(PrintJob.hold_reason).is_(None),
            col(PrintJob.dispatch_claimed_at).is_(None),
            live(PrintJob),
            _missed(now),
        )
        .order_by(col(PrintJob.id))
    )
    if session.exec(overdue.limit(1)).first() is None:
        return 0
    session.rollback()
    begin_write(session, immediate=True)
    jobs = session.exec(
        overdue.with_for_update(of=PrintJob).execution_options(populate_existing=True)
    ).all()
    for job in jobs:
        job.hold_reason = ScheduleHoldReason.WINDOW_MISSED
        job.blocked_reason = None
        job.updated_at = utcnow()
        session.add(job)
    session.flush()
    needs_you.held(session, [job.id for job in jobs])
    session.commit()
    return len(jobs)


def _candidate_printers(
    session: Session, target: StartTarget, file: File, capabilities: CapabilityLookup
) -> tuple[Printer, ...]:
    """Every printer routing could send this print to, busy or not."""
    query = select(Printer).where(live(Printer)).order_by(col(Printer.id))
    if target.strategy is RoutingStrategy.MANUAL:
        query = query.where(Printer.id == target.printer_id)
    elif target.strategy is RoutingStrategy.DEFAULT:
        query = query.where(col(Printer.is_default).is_(True))
    if target.target_group is not None:
        query = query.where(Printer.group == target.target_group)
    artifact_format = declared_print_artifact_format(file.original_filename)
    sliced_for = session.exec(
        select(Metadata.printer_model).where(Metadata.file_id == file.id)
    ).first()
    automatic = target.strategy is not RoutingStrategy.MANUAL
    machines = (
        FleetMachines.read(session) if automatic and sliced_for else FleetMachines()
    )

    def takes_it(printer: Printer) -> bool:
        assert printer.id is not None
        if machines.fit(sliced_for, printer.id) is MachineFit.OTHER:
            return False
        base = routing_capabilities(capabilities, printer.provider)
        if base is None:
            return False
        caps = effective_capabilities(printer, base)
        return can_schedule_printer(caps) and caps.accepts_format(artifact_format)

    return tuple(row for row in session.exec(query) if takes_it(row))


def _periods(
    session: Session, printer_id: int, now: datetime, latest: datetime
) -> tuple[TariffPeriod, ...] | CheapestUnavailable:
    """The tariff of every start up to the latest one.

    A start asked for at the last instant of a revision reaches the printer a few
    seconds later, under the next one, so each period ends a margin early.
    """
    revisions = revisions_for_starts(session, printer_id, now, latest)
    if not revisions:
        return CheapestUnavailable.NO_TARIFF
    periods = []
    for index, (first, row) in enumerate(revisions):
        last = (
            revisions[index + 1][0] - _REVISION_MARGIN
            if index + 1 < len(revisions)
            else latest
        )
        if row.kind is TariffKind.DISABLED or last < first:
            continue
        calendar = calendar_for(row, TariffCalendar.model_validate(row.calendar))
        periods.append(TariffPeriod(first, last, calendar))
    if not periods or _one_price(periods):
        return CheapestUnavailable.FIXED_TARIFF
    return tuple(periods)


def _one_price(periods: Sequence[TariffPeriod]) -> bool:
    return (
        all(is_flat(period.tariff) for period in periods)
        and len({p.tariff.weekdays[0][0].rate_per_kwh for p in periods}) == 1
    )


def _prices(periods: Sequence[TariffPeriod]) -> list[tuple[object, ...]]:
    """What the periods charge, leaving out which printer's revision says so."""
    return [
        (
            period.first,
            period.last,
            period.tariff.revision.currency,
            period.tariff.zone.key,
            period.tariff.weekdays,
            period.tariff.exceptions,
        )
        for period in periods
    ]


def _choose(
    session: Session,
    target: StartTarget,
    latest: datetime,
    now: datetime,
    capabilities: CapabilityLookup,
) -> _CheapestChoice | CheapestUnavailable:
    file = session.get(File, target.file_id)
    if file is None or file.deleted_at is not None:
        return CheapestUnavailable.NO_ESTIMATE
    metadata = sliced_metadata(session, file, target.plate_index)
    seconds = metadata.estimated_time_s if metadata is not None else None
    if not seconds or seconds <= 0:
        return CheapestUnavailable.NO_ESTIMATE
    printers = _candidate_printers(session, target, file, capabilities)
    if not printers:
        return CheapestUnavailable.PICK_PRINTER
    read = [_periods(session, printer.id or 0, now, latest) for printer in printers]
    first = read[0]
    if isinstance(first, CheapestUnavailable):
        shared = all(item == first for item in read)
        return first if shared else CheapestUnavailable.PICK_PRINTER
    if any(
        isinstance(item, CheapestUnavailable) or _prices(item) != _prices(first)
        for item in read
    ):
        return CheapestUnavailable.PICK_PRINTER
    duration = timedelta(seconds=seconds)
    start = cheapest_start(first, duration)
    assert start is not None
    priced_now = (
        rate_from(first[0].tariff, now, duration) if first[0].first <= now else None
    )
    return _CheapestChoice(start, priced_now, duration, printers)


def preview(
    session: Session,
    target: StartTarget,
    latest_start_at: datetime,
    *,
    capabilities: CapabilityLookup = capabilities_for_provider,
) -> CheapestStartRead:
    """The start a cheapest request would get now, and what it saves."""
    now = _naive(utcnow())
    latest = _accepted_latest(latest_start_at, now)
    choice = _choose(session, target, latest, now, capabilities)
    if isinstance(choice, CheapestUnavailable):
        return CheapestStartUnavailable(reason=choice)
    percent = amount = None
    if choice.now is not None and choice.now.currency == choice.start.currency:
        saved = choice.now.rate_per_kwh - choice.start.rate_per_kwh
        if choice.now.rate_per_kwh:
            percent = float(saved / choice.now.rate_per_kwh * 100)
        watts = (
            printer_power_watts(session, choice.printers[0])
            if len(choice.printers) == 1
            else None
        )
        if watts:
            hours = choice.duration / timedelta(hours=1)
            amount = float(saved) * watts / 1000 * hours
    return CheapestStart(
        start_at=choice.start.at,
        saving_percent=percent,
        saving_amount=amount,
        currency=choice.start.currency,
    )


def _accepted_latest(latest: datetime, now: datetime) -> datetime:
    value = _naive(latest)
    if value <= now:
        raise OperationError("start_time_past")
    if value > now + MAX_CHEAPEST:
        raise OperationError("start_time_too_late")
    return value


def plan(
    session: Session,
    request: StartRequest,
    target: StartTarget,
    *,
    capabilities: CapabilityLookup = capabilities_for_provider,
) -> StartPlan | None:
    """Turn what a person asked for into instants, or say why it cannot be."""
    if isinstance(request, StartAsap):
        return None
    now = _naive(utcnow())
    if isinstance(request, StartAtTime):
        at = _naive(request.at)
        if at <= now:
            raise OperationError("start_time_past")
        if at > now + MAX_AT_TIME:
            raise OperationError("start_time_too_late")
        return StartPlan(StartMode.AT_TIME, at, None)
    latest = _accepted_latest(request.latest_start_at, now)
    choice = _choose(session, target, latest, now, capabilities)
    if isinstance(choice, CheapestUnavailable):
        raise OperationError(choice.value)
    return StartPlan(StartMode.CHEAPEST, choice.start.at, latest)


def apply(job: PrintJob, planned: StartPlan | None) -> None:
    """Store a plan a person just made, which also answers a missed window."""
    job.start_mode = planned.mode if planned else None
    job.scheduled_start_at = planned.at if planned else None
    job.latest_start_at = planned.latest if planned else None
    if job.hold_reason is ScheduleHoldReason.WINDOW_MISSED:
        job.hold_reason = None
    if job.hold_reason_before_restore is ScheduleHoldReason.WINDOW_MISSED:
        job.hold_reason_before_restore = None
    quiet_until_start(job)


def quiet_until_start(job: PrintJob) -> None:
    """A busy printer is no problem for a print that is not due yet."""
    if (
        job.scheduled_start_at is not None
        and job.scheduled_start_at > _naive(utcnow())
        and job.blocked_reason in WAITS_FOR_A_PRINTER
    ):
        job.blocked_reason = None


def replan(
    session: Session,
    job: PrintJob,
    *,
    capabilities: CapabilityLookup = capabilities_for_provider,
) -> bool:
    """Choose a cheapest job's start again. It keeps its time when none is known."""
    now = _naive(utcnow())
    if (
        job.start_mode is not StartMode.CHEAPEST
        or job.latest_start_at is None
        or job.latest_start_at <= now
        or session.exec(
            select(PrintJob.id).where(PrintJob.id == job.id, _batch_began())
        ).first()
        is not None
    ):
        return False
    choice = _choose(
        session, StartTarget.of(job), job.latest_start_at, now, capabilities
    )
    if (
        isinstance(choice, CheapestUnavailable)
        or choice.start.at == job.scheduled_start_at
        or (
            job.scheduled_start_at is not None
            and job.scheduled_start_at <= now
            and choice.start.at <= now
        )
    ):
        return False
    job.scheduled_start_at = choice.start.at
    job.updated_at = utcnow()
    quiet_until_start(job)
    session.add(job)
    return True


def replan_for_printer(
    session: Session,
    printer_id: int,
    *,
    capabilities: CapabilityLookup = capabilities_for_provider,
) -> int:
    """Follow a changed tariff or default printer, in the caller's transaction."""
    jobs = session.exec(
        select(PrintJob)
        .where(
            SCHEDULED_START_PREDICATE,
            col(PrintJob.latest_start_at) > _naive(utcnow()),
            col(PrintJob.dispatch_claimed_at).is_(None),
            live(PrintJob),
            or_(
                col(PrintJob.printer_id) == printer_id,
                col(PrintJob.routing_strategy) != RoutingStrategy.MANUAL,
            ),
        )
        .order_by(col(PrintJob.id))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    return sum(replan(session, job, capabilities=capabilities) for job in jobs)
