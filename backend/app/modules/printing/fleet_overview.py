"""Bounded views for the workshop's printer state and actionable queue entries."""

from collections.abc import Sequence
from datetime import datetime
from typing import cast

from sqlalchemy import CTE, ColumnElement, and_, case, false, func, or_, true
from sqlalchemy import select as sql_select
from sqlalchemy.orm import QueryableAttribute, lazyload, load_only
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    File,
    Model,
    OperatorGateState,
    Printer,
    PrinterPermission,
    PrinterRole,
    PrinterStatus,
    PrintFailureAlert,
    PrintJob,
    PrintJobState,
    User,
)
from app.db.models.printing import (
    ACTIVE_PRINT_STATE_PREDICATE,
    LIVE_UNKNOWN_DISPATCH_PREDICATE,
    PENDING_RELEASE_PREDICATE,
)
from app.db.scopes import live
from app.modules.identity.printer_rbac import role_allows
from app.modules.identity.rbac import accessible_live_model_ids_stmt
from app.modules.media.thumbnail_urls import thumb_url
from app.modules.printing import start_schedule
from app.modules.printing.failure_alerts.alerts import open_alerts
from app.modules.printing.observations import LivePrintObservation, active_prints
from app.modules.printing.queue_page import queue_order
from app.schemas.fleet import (
    FleetAttentionKind,
    FleetAttentionRead,
    FleetOverviewJob,
    FleetOverviewModel,
    FleetOverviewPrinter,
    FleetOverviewRead,
    FleetRunningRead,
)

_LIMIT = 6
_RUNNING_STATES = (PrinterStatus.PRINTING, PrinterStatus.PAUSED)
_BLOCKED_QUEUE = and_(
    col(PrintJob.state) == PrintJobState.QUEUED,
    or_(
        col(PrintJob.blocked_reason) != start_schedule.KEPT_FOR_SCHEDULED_PRINT,
        col(PrintJob.hold_reason).is_not(None),
    ),
)
_ATTENTION_ORDER = {
    FleetAttentionKind.FAILURE_SUSPECTED: 0,
    FleetAttentionKind.DISPATCH_OUTCOME_UNKNOWN: 1,
    FleetAttentionKind.ERROR: 2,
    FleetAttentionKind.PAUSED: 3,
    FleetAttentionKind.PENDING_RELEASE: 4,
    FleetAttentionKind.BLOCKED: 5,
}


def _printer_scope(user: User):
    statement = select(
        col(Printer.id), Printer.name, Printer.status, Printer.updated_at
    )
    if user.is_superuser:
        return (
            statement.add_columns(
                true().label("can_print"), true().label("can_control")
            )
            .where(live(Printer))
            .cte("overview_printers")
        )
    role = col(PrinterPermission.role)
    return (
        statement.add_columns(
            role.in_(
                [r for r in PrinterRole if role_allows(r, PrinterRole.PRINT)]
            ).label("can_print"),
            role.in_(
                [r for r in PrinterRole if role_allows(r, PrinterRole.CONTROL)]
            ).label("can_control"),
        )
        .join(PrinterPermission, col(PrinterPermission.printer_id) == col(Printer.id))
        .where(col(PrinterPermission.user_id) == user.id, live(Printer))
        .cte("overview_printers")
    )


def _attention_jobs(
    user: User, *, focused_stock_hold: ColumnElement[bool] | None = None
):
    printers = _printer_scope(user)
    blocked = and_(
        _BLOCKED_QUEUE,
        # A manually assigned job may just be waiting for its current run.
        ~and_(
            col(PrintJob.hold_reason).is_(None),
            col(PrintJob.blocked_reason).in_(
                (
                    "printer_unavailable",
                    "default_printer_unavailable",
                    start_schedule.PRINTER_REPORTS_ERROR,
                )
            ),
            func.coalesce(printers.c.status.in_(_RUNNING_STATES), false()),
        ),
    )
    if focused_stock_hold is not None:
        blocked = or_(blocked, focused_stock_hold)
    # Match the requirements of operator decision, queue edit and dispatch
    # resolution so a direct focus cannot enumerate non-actionable history.
    kind = case(
        (
            and_(printers.c.can_control, LIVE_UNKNOWN_DISPATCH_PREDICATE),
            FleetAttentionKind.DISPATCH_OUTCOME_UNKNOWN.value,
        ),
        (
            and_(
                printers.c.can_print,
                col(PrintJob.operator_gate_state) == OperatorGateState.PENDING,
            ),
            FleetAttentionKind.PENDING_RELEASE.value,
        ),
        (
            and_(
                or_(
                    printers.c.can_print,
                    and_(
                        true() if user.is_superuser else false(),
                        col(PrintJob.printer_id).is_(None),
                    ),
                ),
                blocked,
            ),
            FleetAttentionKind.BLOCKED.value,
        ),
    )
    return (
        select(PrintJob, printers.c.name, kind)
        .outerjoin(printers, printers.c.id == col(PrintJob.printer_id))
        .where(live(PrintJob), kind.is_not(None)),
        kind,
    )


def _attention_candidates():
    # Keep the three lanes separate so each can use its own partial index.
    # Applying just the attention CASE to PrintJob would scan ordinary history.
    ids = sql_select(col(PrintJob.id))
    return ids.where(live(PrintJob), PENDING_RELEASE_PREDICATE).union(
        ids.where(
            live(PrintJob),
            ACTIVE_PRINT_STATE_PREDICATE,
            _BLOCKED_QUEUE,
        ),
        ids.where(LIVE_UNKNOWN_DISPATCH_PREDICATE),
    )


def _authorized_job_models(
    session: Session, user: User, jobs: Sequence[PrintJob]
) -> dict[int, FleetOverviewModel]:
    if not jobs:
        return {}
    model_scope = accessible_live_model_ids_stmt(session, user).where(
        col(Model.id).in_({job.model_id for job in jobs})
    )
    rows = session.exec(
        select(col(File.id), Model)
        .join(Model, col(File.model_id) == col(Model.id))
        .where(
            col(File.id).in_({job.file_id for job in jobs}),
            live(File),
            col(Model.id).in_(model_scope),
        )
        .options(
            lazyload("*"),
            load_only(
                cast("QueryableAttribute[int]", Model.id),
                cast("QueryableAttribute[str]", Model.name),
                Model.cover_filename,
                cast("QueryableAttribute[int | None]", Model.thumbnail_file_id),
                cast("QueryableAttribute[str | None]", Model.thumbnail_path),
            ),
        )
    )
    return {
        file_id: FleetOverviewModel(
            id=model.id, name=model.name, thumbnail_url=thumb_url(model)
        )
        for file_id, model in rows
        if file_id is not None and model.id is not None
    }


def focused_job(
    session: Session,
    user: User,
    job_id: int,
    *,
    stock_hold: ColumnElement[bool] | None = None,
) -> PrintJob | None:
    statement, _ = _attention_jobs(user, focused_stock_hold=stock_hold)
    row = session.execute(statement.where(PrintJob.id == job_id)).one_or_none()
    if row is None:
        return None
    job = row[0]
    model = _authorized_job_models(session, user, [job]).get(job.file_id)
    return job if model is not None and model.id == job.model_id else None


def _suspected_failures(
    session: Session, printers: CTE
) -> list[tuple[PrintFailureAlert, PrintJob, str]]:
    found = open_alerts(session)
    if not found:
        return []
    names = {
        printer_id: name
        for printer_id, name in session.execute(
            sql_select(printers.c.id, printers.c.name).where(
                printers.c.id.in_([alert.printer_id for alert, _ in found])
            )
        )
    }
    return [
        (alert, job, names[alert.printer_id])
        for alert, job in found
        if alert.printer_id in names
    ][:_LIMIT]


def read_overview(
    session: Session,
    user: User,
) -> FleetOverviewRead:
    now = utcnow()
    printers = _printer_scope(user)
    running = session.execute(
        sql_select(printers)
        .where(printers.c.status.in_(_RUNNING_STATES))
        .order_by(
            case((printers.c.status == PrinterStatus.PRINTING, 0), else_=1),
            printers.c.id,
        )
        .limit(_LIMIT)
    ).all()
    has_printers = (
        bool(running)
        or session.execute(select(printers.c.id).limit(1)).first() is not None
    )

    incident_printers = session.execute(
        sql_select(printers)
        .where(printers.c.status.in_((PrinterStatus.ERROR, PrinterStatus.PAUSED)))
        .order_by(
            case((printers.c.status == PrinterStatus.ERROR, 0), else_=1),
            printers.c.updated_at.desc(),
            printers.c.id.desc(),
        )
        .limit(_LIMIT)
    ).all()
    suspected = _suspected_failures(session, printers)
    statement, kind = _attention_jobs(user)
    incident_jobs = session.execute(
        statement.where(col(PrintJob.id).in_(_attention_candidates()))
        .order_by(
            case(_ATTENTION_ORDER_BY_VALUE, value=kind),
            col(PrintJob.updated_at).desc(),
            col(PrintJob.id).desc(),
        )
        .limit(_LIMIT)
    ).all()

    eligible = {row.id for row in running if row.can_print}
    observations = active_prints(session, {row.id for row in running})
    observed = {
        row.id: observation
        for row in running
        if (observation := observations.get(row.id)) is not None
        and observation.status == row.status
    }
    active_ids = {
        observation.job_id
        for printer_id, observation in observed.items()
        if printer_id in eligible and observation.job_id is not None
    }
    current = (
        {
            row.printer_id: row
            for row in session.exec(
                select(PrintJob).where(
                    live(PrintJob),
                    col(PrintJob.id).in_(active_ids),
                    col(PrintJob.state).in_(
                        (PrintJobState.PRINTING, PrintJobState.PAUSED)
                    ),
                )
            )
            if row.printer_id in eligible
            and (observation := observed.get(row.printer_id)) is not None
            and row.id == observation.job_id
        }
        if active_ids
        else {}
    )
    upcoming = _next_jobs(session, eligible, now)
    models = _authorized_job_models(
        session,
        user,
        [
            *(job for _, job, _ in suspected),
            *(row[0] for row in incident_jobs),
            *current.values(),
            *upcoming.values(),
        ],
    )

    attention = [
        FleetAttentionRead(
            kind=FleetAttentionKind(row.status.value),
            updated_at=row.updated_at,
            printer=FleetOverviewPrinter(id=row.id, name=row.name),
            job=None,
        )
        for row in incident_printers
    ]
    attention.extend(
        FleetAttentionRead(
            kind=FleetAttentionKind.FAILURE_SUSPECTED,
            updated_at=alert.raised_at,
            printer=FleetOverviewPrinter(id=alert.printer_id, name=name),
            job=_job(job, models, now),
        )
        for alert, job, name in suspected
    )
    attention.extend(
        FleetAttentionRead(
            kind=FleetAttentionKind(reason),
            updated_at=job.updated_at,
            printer=FleetOverviewPrinter(id=job.printer_id, name=name)
            if job.printer_id is not None
            else None,
            job=_job(job, models, now),
        )
        for job, name, reason in incident_jobs
    )
    # Each source contributes at most the response limit. The final merge uses
    # the same priority, recency and source identity order as its SQL readers.
    attention.sort(
        key=lambda item: (
            -_ATTENTION_ORDER[item.kind],
            item.updated_at,
            item.job.id if item.job else item.printer.id if item.printer else 0,
        ),
        reverse=True,
    )
    return FleetOverviewRead(
        has_printers=has_printers,
        attention=attention[:_LIMIT],
        running=[
            _running(
                row.id,
                row.name,
                row.status,
                observed.get(row.id),
                current.get(row.id),
                upcoming.get(row.id),
                models,
                now,
            )
            for row in running
        ],
    )


_ATTENTION_ORDER_BY_VALUE = {
    kind.value: rank for kind, rank in _ATTENTION_ORDER.items()
}


def _next_jobs(
    session: Session, printer_ids: set[int], now: datetime
) -> dict[int, PrintJob]:
    if not printer_ids:
        return {}
    waiting = ~start_schedule.due(now)
    ranked = (
        select(
            col(PrintJob.id),
            func.row_number()
            .over(
                partition_by=col(PrintJob.printer_id),
                order_by=(
                    waiting,
                    case((waiting, col(PrintJob.scheduled_start_at))),
                    *queue_order(),
                ),
            )
            .label("position"),
        )
        .where(
            live(PrintJob),
            ACTIVE_PRINT_STATE_PREDICATE,
            col(PrintJob.state) == PrintJobState.QUEUED,
            col(PrintJob.printer_id).in_(printer_ids),
        )
        .subquery()
    )
    return {
        job.printer_id: job
        for job in session.exec(
            select(PrintJob)
            .join(ranked, ranked.c.id == col(PrintJob.id))
            .where(ranked.c.position == 1)
        )
        if job.printer_id is not None
    }


def _job(
    job: PrintJob | None, models: dict[int, FleetOverviewModel], now: datetime
) -> FleetOverviewJob | None:
    if job is None:
        return None
    assert job.id is not None
    model = models.get(job.file_id)
    return FleetOverviewJob(
        id=job.id,
        state=job.state,
        model=model if model and model.id == job.model_id else None,
        start_at=start_schedule.not_due_until(job, now)
        if job.state is PrintJobState.QUEUED
        else None,
    )


def _running(
    printer_id: int,
    name: str,
    status: PrinterStatus,
    observation: LivePrintObservation | None,
    current: PrintJob | None,
    upcoming: PrintJob | None,
    models: dict[int, FleetOverviewModel],
    now: datetime,
) -> FleetRunningRead:
    return FleetRunningRead(
        printer=FleetOverviewPrinter(id=printer_id, name=name),
        status=status,
        observed_at=observation.observed_at if observation else None,
        progress=observation.progress if observation else None,
        estimated_finish_at=observation.estimated_finish_at if observation else None,
        current_job=_job(current, models, now),
        next_job=_job(upcoming, models, now),
    )
