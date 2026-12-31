"""Database fence shared by all PrintStash paths that talk to a printer to dispatch."""

import secrets
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from printstash_core.printers import LastRun
from printstash_core.printers.models import ProviderError, StartRefusal
from sqlalchemy import and_, case, delete, false, func, inspect, literal, or_, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.sql import ColumnElement
from sqlmodel import Session, col, select
from sqlmodel.sql.expression import SelectOfScalar

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    CollectionRole,
    DispatchResolution,
    File,
    Model,
    OperatorGateState,
    PrintDispatchResolution,
    Printer,
    PrinterDispatchLease,
    PrinterRole,
    PrintJob,
    PrintJobState,
    RoutingStrategy,
    StockReason,
    User,
)
from app.db.models.printing import (
    ACTIVE_PRINT_STATE_PREDICATE,
    PENDING_RELEASE_PREDICATE,
)
from app.db.models.production_attempts import TERMINAL
from app.db.models.types import DISPATCH_OUTCOME_UNKNOWN as OUTCOME_UNKNOWN
from app.db.models.types import MONITORING_PROVIDERS, PROVIDER_JOB_DISAPPEARED
from app.db.scopes import live
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.identity import printer_rbac, rbac
from app.modules.printing import materials, production_attempts, spool_reservations
from app.modules.printing.job_lifecycle import PRINT_JOB
from app.modules.printing.native_dispatch import effective_capabilities
from app.modules.printing.printer_provider import (
    can_schedule_printer,
    capabilities_for_provider,
    routing_capabilities,
)
from app.modules.printing.production_costing import restore_launch_cost
from app.modules.printing.start_schedule import BED_NOT_RELEASED

DISPATCH_LEASE_MAX_AGE = timedelta(minutes=30)
START_OBSERVATION_MAX_AGE = timedelta(minutes=1)
NEXT_RUN_NAMED_FOR = timedelta(minutes=5)
"""How long a Bambu printer can name an accepted print and still show the last one.

The longest wait in a published recording is three and a half minutes.
"""
INTERRUPTED_BEFORE_START = "dispatch_interrupted_before_start"
REVISION_UNAVAILABLE = "revision_unavailable"
_ON_THE_BED = (PrintJobState.STARTED, PrintJobState.PRINTING, PrintJobState.PAUSED)
_STARTED_AT_THE_PRINTER = ("external", "printer_history")
WATCHED_SOURCES = ("external", "vault")
_WATCHED = and_(
    col(PrintJob.source).in_(WATCHED_SOURCES), col(PrintJob.started_at).is_not(None)
)
_RELEASES_LOOKED_AT = 100
"""How many of the printer's last prints are searched for a release.

It bounds the read on a long history. A release given after an unseen run belongs
to one of the last prints before it.
"""


@dataclass(frozen=True)
class DispatchAttempt:
    """One transfer of a job, which a later retry of the same job does not share.

    A sender can outlive its reservation: the operator settles the job, retries
    it, and the first transfer is still uploading. Every claim of the queue
    raises the job's ``dispatch_attempts``, so whatever a sender writes names
    the attempt that made it and can neither start nor settle the retry.
    """

    job_id: int
    number: int

    @classmethod
    def of(cls, job: PrintJob) -> DispatchAttempt:
        assert job.id is not None
        return cls(job.id, job.dispatch_attempts)

    def owns(self, job: PrintJob) -> bool:
        """Whether ``job`` is still being transferred by this attempt."""
        return (
            job.id == self.job_id
            and job.dispatch_attempts == self.number
            and job.state == PrintJobState.UPLOADING
        )

    def transferring(self) -> ColumnElement[bool]:
        """``owns``, for the statement that must compare and set in one step."""
        return and_(
            col(PrintJob.id) == self.job_id,
            col(PrintJob.dispatch_attempts) == self.number,
            col(PrintJob.state) == PrintJobState.UPLOADING,
        )


def acquire(session: Session, printer_id: int, job_id: int) -> bool:
    try:
        with session.begin_nested():
            session.add(PrinterDispatchLease(printer_id=printer_id, job_id=job_id))
            session.flush()
    except IntegrityError:
        if session.get(PrinterDispatchLease, printer_id) is None:
            raise
        return False
    return True


def project_subtask_id(session: Session, printer_id: int) -> str:
    """Allocate below the firmware's int32 clamp while holding the printer lease."""
    while True:
        identity = str(secrets.randbelow(2**31 - 2) + 1)
        if (
            session.exec(
                select(PrintJob.id)
                .where(
                    PrintJob.printer_id == printer_id,
                    or_(
                        col(PrintJob.provider_job_id) == identity,
                        col(PrintJob.external_subtask_id) == identity,
                    ),
                )
                .limit(1)
            ).first()
            is None
        ):
            return identity


def stranded_attempts(now: datetime):
    cutoff = now - DISPATCH_LEASE_MAX_AGE
    return (
        select(PrintJob)
        .outerjoin(
            PrinterDispatchLease, col(PrinterDispatchLease.job_id) == col(PrintJob.id)
        )
        .where(
            col(PrintJob.state) == PrintJobState.UPLOADING,
            live(PrintJob),
            or_(
                col(PrinterDispatchLease.acquired_at) <= cutoff,
                and_(
                    col(PrinterDispatchLease.job_id).is_(None),
                    or_(
                        col(PrintJob.dispatch_claimed_at).is_not(None),
                        col(PrintJob.created_at) <= cutoff,
                    ),
                ),
            ),
        )
    )


def _lock_uploading(session: Session, attempt: DispatchAttempt) -> bool:
    return (
        session.exec(
            update(PrintJob)
            .where(attempt.transferring())
            .values(updated_at=PrintJob.updated_at)
        ).rowcount
        == 1
    )


def reconcile_attempt(session: Session, job: PrintJob, now: datetime) -> bool:
    attempt = DispatchAttempt.of(job)
    if not _lock_uploading(session, attempt):
        return False
    session.refresh(job)
    lease = (
        session.get(PrinterDispatchLease, job.printer_id, populate_existing=True)
        if job.printer_id is not None
        else None
    )
    if (
        lease is not None
        and lease.job_id == job.id
        and ensure_utc(lease.acquired_at) > now - DISPATCH_LEASE_MAX_AGE
    ):
        return False
    if (
        lease is not None
        and lease.job_id == job.id
        and job.spool_selection_target is not None
        and job.start_requested_at is None
    ):
        return fail(
            session,
            attempt,
            INTERRUPTED_BEFORE_START,
            queued=job.dispatch_claimed_at is not None,
        )
    return settle_as_unknown(session, job)


def settle_as_unknown(session: Session, job: PrintJob) -> bool:
    """End an upload nobody can vouch for, and keep its printer reserved."""
    assert job.id is not None
    if not fail(session, DispatchAttempt.of(job), OUTCOME_UNKNOWN):
        return False
    if (
        job.printer_id is not None
        and session.get(PrinterDispatchLease, job.printer_id) is None
    ):
        acquire(session, job.printer_id, job.id)
    return True


@dataclass(frozen=True)
class FleetStockClaim:
    job_id: int
    printer_id: int
    dispatch_number: int
    selection_target: str
    actor: spool_reservations.StockActor
    printer_version: int

    @property
    def attempt(self) -> DispatchAttempt:
        return DispatchAttempt(self.job_id, self.dispatch_number)

    def owns(self, job: PrintJob) -> bool:
        return (
            self.attempt.owns(job)
            and job.printer_id == self.printer_id
            and job.spool_selection_target == self.selection_target
            and job.requested_by == self.actor.user_id
            and job.dispatch_claimed_at is not None
            and job.deleted_at is None
            and job.dedupe_absorbed_at is None
        )


@dataclass(frozen=True)
class StockStart:
    actor: spool_reservations.StockActor
    selection_target: str
    printer_id: int
    printer_version: int
    job_version: datetime
    file_id: int
    artifact_sha256: str
    plate_index: int | None
    remote_filename: str
    claim: FleetStockClaim | None = None


class StockStartRefused(ProviderError):
    """The managed start fence stopped execution before the command."""

    def __init__(self, code: str, *, needs_hold_check: bool = True) -> None:
        super().__init__(code, code=code)
        self.needs_hold_check = needs_hold_check


class StockHoldWriteError(ProviderError):
    """Keep local persistence failures distinguishable through the provider gate."""

    def __init__(self, error: SQLAlchemyError) -> None:
        super().__init__("stock_hold_write_failed", code="stock_hold_write_failed")
        self.error = error


def stock_refusal_reason(code: str) -> StockReason | None:
    match code:
        case "spoolman_permission_denied" | materials.CONFIRMATION_REQUIRED:
            return StockReason.REVIEW_REQUIRED
        case "spool_selection_target_changed":
            return StockReason.SELECTION_CHANGED
        case "edit_conflict":
            return StockReason.OBSERVATION_STALE
        case _:
            try:
                return StockReason(code)
            except ValueError:
                return None


def lock_stock_claim(session: Session, claim: FleetStockClaim) -> PrintJob | None:
    begin_write(session, immediate=True)
    production_attempts.lock_printer(session, claim.printer_id)
    job = production_attempts.lock_job(session, claim.job_id)
    if job is None or not claim.owns(job):
        return None
    lease = session.exec(
        select(col(PrinterDispatchLease.job_id))
        .where(col(PrinterDispatchLease.printer_id) == claim.printer_id)
        .with_for_update()
    ).one_or_none()
    return job if lease == claim.job_id else None


def _stage_start_refusal(
    session: Session,
    job: PrintJob,
    reason: StockReason,
    *,
    blocked_reason: str | None = None,
) -> bool:
    if job.start_requested_at is not None or job.start_confirmed_at is not None:
        return False
    if not spool_reservations.stage_execution_hold(session, job, reason, claimed=True):
        return False
    assert job.id is not None
    PRINT_JOB.enter(job, PrintJobState.QUEUED)
    if blocked_reason is not None:
        job.blocked_reason = blocked_reason
    job.provider_job_id = None
    job.dispatch_claimed_at = None
    job.production_cost = None
    job.production_rates = None
    job.updated_at = max(
        utcnow().replace(tzinfo=None), job.updated_at + timedelta(microseconds=1)
    )
    release(session, job.id)
    return True


def hold_stock_claim(claim: FleetStockClaim, reason: StockReason) -> bool:
    """Settle an external refusal only while this worker owns the unstarted claim."""
    with get_session_factory().scoped_session() as session:
        job = lock_stock_claim(session, claim)
        if job is None or not _stage_start_refusal(session, job, reason):
            return False
        session.commit()
        return True


def stock_start_for(
    job: PrintJob,
    printer: Printer,
    actor: spool_reservations.StockActor,
    *,
    printer_version: int,
    artifact_sha256: str,
    claim: FleetStockClaim | None = None,
) -> StockStart:
    assert printer.id is not None and job.spool_selection_target is not None
    return StockStart(
        actor,
        job.spool_selection_target,
        printer.id,
        printer_version,
        job.updated_at,
        job.file_id,
        artifact_sha256,
        job.plate_index,
        job.remote_filename,
        claim,
    )


def _check_stock_start(session: Session, job: PrintJob, expected: StockStart) -> None:
    printer = session.get(Printer, expected.printer_id, populate_existing=True)
    artifact = session.get(File, expected.file_id, populate_existing=True)
    model = session.get(Model, job.model_id, populate_existing=True)
    if (
        printer is None
        or printer.deleted_at is not None
        or artifact is None
        or artifact.deleted_at is not None
        or artifact.sha256 != expected.artifact_sha256
        or model is None
        or model.deleted_at is not None
        or artifact.model_id != model.id
        or job.deleted_at is not None
        or job.dedupe_absorbed_at is not None
        or job.requested_by != expected.actor.user_id
        or job.printer_id != expected.printer_id
        or printer.edit_version != expected.printer_version
        or job.updated_at != expected.job_version
        or job.file_id != expected.file_id
        or job.plate_index != expected.plate_index
        or job.remote_filename != expected.remote_filename
        or job.spool_selection_target != expected.selection_target
    ):
        raise StockStartRefused("stock_selection_changed")
    actor = session.get(User, expected.actor.user_id, populate_existing=True)
    if (
        actor is None
        or not actor.is_active
        or not actor.is_superuser
        or actor.deleted_at is not None
        or actor.auth_version != expected.actor.auth_version
        or not printer_rbac.role_allows(
            printer_rbac.effective_printer_role(session, actor, expected.printer_id),
            PrinterRole.PRINT,
        )
        or not rbac.role_allows(
            rbac.effective_collection_role(session, actor, model.collection_id),
            CollectionRole.EDIT,
        )
    ):
        raise StockStartRefused("spoolman_permission_denied")
    try:
        spool_reservations.require_saved_compatibility(
            session, job, expected.printer_id
        )
    except OperationError as exc:
        if (
            job.routing_strategy != RoutingStrategy.MANUAL
            and exc.code == materials.CONFIRMATION_REQUIRED
        ):
            raise StockStartRefused("stock_selection_changed") from exc
        raise


def _settle_expired_direct(
    session: Session, job: PrintJob, stock: StockStart, now: datetime
) -> bool:
    """Only our expired upload can prove a definite refusal to the sender."""
    if (
        job.start_requested_at is not None
        or job.start_confirmed_at is not None
        or job.dispatch_claimed_at is not None
        or job.printer_id != stock.printer_id
        or job.requested_by != stock.actor.user_id
        or job.spool_selection_target != stock.selection_target
        or job.updated_at != stock.job_version
    ):
        return False
    lease = session.get(PrinterDispatchLease, stock.printer_id, with_for_update=True)
    if (
        lease is None
        or lease.job_id != job.id
        or ensure_utc(lease.acquired_at) > ensure_utc(now) - DISPATCH_LEASE_MAX_AGE
        or not spool_reservations.has_unstarted_claim(session, job)
    ):
        return False
    return fail(session, DispatchAttempt.of(job), INTERRUPTED_BEFORE_START)


def _live_revision(file_id: int, model_id: int):
    return (
        select(col(File.id))
        .join(Model, col(File.model_id) == col(Model.id))
        .where(
            col(File.id) == file_id,
            col(Model.id) == model_id,
            live(File),
            live(Model),
        )
    )


def _revision_available(session: Session, file_id: int, model_id: int) -> bool:
    return session.exec(_live_revision(file_id, model_id)).one_or_none() is not None


def lock_revision(session: Session, file_id: int, model_id: int) -> bool:
    """Keep a live Revision from being purged until the caller commits its job.

    The request validated the Revision before its last external call, so it may
    have been withdrawn since; that is what ``False`` reports. Take this lock
    last, where the job's own foreign key would take it.
    """
    begin_write(session, immediate=True)
    revision = _live_revision(file_id, model_id).with_for_update(
        read=True, key_share=True
    )
    return session.exec(revision).one_or_none() is not None


@dataclass(frozen=True)
class DispatchAuthority:
    printer_id: int
    user_id: int
    auth_version: int
    setup: str | None

    @classmethod
    def capture(cls, printer: Printer, user: User | None) -> "DispatchAuthority":
        """Take this with the client: ``setup`` is how it reads the start's answer."""
        if (
            user is None
            or user.id is None
            or not user.is_active
            or user.deleted_at is not None
        ):
            raise OperationError("printer_permission_denied", kind=ErrorKind.FORBIDDEN)
        assert printer.id is not None
        return cls(printer.id, user.id, user.auth_version, printer.provider_variant)

    def require_current(self, session: Session, model_id: int | None) -> None:
        actor = session.get(User, self.user_id, populate_existing=True)
        printer = session.get_one(Printer, self.printer_id, populate_existing=True)
        if printer.provider_variant != self.setup:
            raise OperationError(StartRefusal.NOT_READY.value, kind=ErrorKind.CONFLICT)
        if actor is None or self.capture(printer, actor) != self:
            raise OperationError("printer_permission_denied", kind=ErrorKind.FORBIDDEN)
        printer_rbac.require_printer_role(
            session, actor, self.printer_id, PrinterRole.PRINT
        )
        if model_id is not None:
            model = session.get_one(Model, model_id)
            rbac.require_model_collection_role(
                session, actor, model.collection_id, CollectionRole.EDIT
            )


def authorize_upload(
    file_id: int,
    model_id: int,
    *,
    managed: bool,
    authority: DispatchAuthority | None = None,
) -> None:
    """This read authorizes only the upload. A later start needs its own decision."""
    with get_session_factory().scoped_session() as session:
        if not _revision_available(session, file_id, model_id):
            if managed:
                raise StockStartRefused("stock_selection_changed")
            raise ProviderError(REVISION_UNAVAILABLE, code=REVISION_UNAVAILABLE)
        if authority is not None:
            authority.require_current(session, model_id)


def begin_start(
    attempt: DispatchAttempt,
    *,
    authority: DispatchAuthority | None = None,
    stock: StockStart | None = None,
    observation: spool_reservations.StockObservation | None = None,
    command_feed_slots: dict[int, str] | None = None,
    last_run: LastRun | None = None,
) -> datetime:
    """Fence the command before issuing it, including after a long transfer.

    ``last_run`` is the newest run the printer named just before, which later
    tells this start's run from that one.
    """
    with get_session_factory().scoped_session() as session:
        claim = stock.claim if stock is not None else None
        if claim is not None:
            assert attempt == claim.attempt
            job = lock_stock_claim(session, claim)
            if (
                job is None
                or job.start_requested_at is not None
                or job.start_confirmed_at is not None
            ):
                raise StockStartRefused("stock_review_required", needs_hold_check=False)
        else:
            admitted = stock or authority
            if admitted is not None:
                begin_write(session, immediate=True)
                production_attempts.lock_printer(session, admitted.printer_id)
                require_released_bed(session, admitted.printer_id)
            if not _lock_uploading(session, attempt):
                raise ProviderError(OUTCOME_UNKNOWN, code=OUTCOME_UNKNOWN)
            job = session.get_one(PrintJob, attempt.job_id, populate_existing=True)
        now = utcnow().replace(tzinfo=None)
        if job.start_requested_at is not None:
            raise ProviderError(OUTCOME_UNKNOWN, code=OUTCOME_UNKNOWN)
        if job.spool_selection_target is not None and stock is None:
            raise StockStartRefused("stock_review_required")
        result = session.exec(
            update(PrinterDispatchLease)
            .where(
                col(PrinterDispatchLease.job_id) == attempt.job_id,
                col(PrinterDispatchLease.acquired_at) > now - DISPATCH_LEASE_MAX_AGE,
            )
            .values(acquired_at=now)
        )
        if result.rowcount != 1:
            if claim is not None:
                raise StockStartRefused("stock_review_required", needs_hold_check=False)
            if stock is not None and _settle_expired_direct(session, job, stock, now):
                session.commit()
                raise StockStartRefused(INTERRUPTED_BEFORE_START)
            raise ProviderError(OUTCOME_UNKNOWN, code=OUTCOME_UNKNOWN)
        if stock is not None:
            assert observation is not None
            refusal = None
            reason = None
            try:
                spool_reservations.lock_stock(session)
                _check_stock_start(session, job, stock)
                decision = spool_reservations.stage_start(
                    session,
                    stock.actor,
                    job,
                    observation,
                    command_feed_slots=command_feed_slots,
                )
                if decision.reason is not None:
                    refusal = decision.reason.value
                    reason = decision.reason
            except (OperationError, StockStartRefused) as exc:
                refusal = exc.code
                reason = (
                    StockReason.SELECTION_CHANGED
                    if refusal == spool_reservations.FEED_MAPPING_CONFLICT
                    else stock_refusal_reason(refusal)
                )
            if refusal is not None:
                if claim is not None and reason is not None:
                    try:
                        if _stage_start_refusal(
                            session,
                            job,
                            reason,
                            blocked_reason=(
                                refusal
                                if refusal == materials.CONFIRMATION_REQUIRED
                                else None
                            ),
                        ):
                            session.commit()
                    except SQLAlchemyError as exc:
                        raise StockHoldWriteError(exc) from exc
                    raise StockStartRefused(refusal, needs_hold_check=False)
                raise StockStartRefused(refusal)
        elif job.source == "vault" and not _revision_available(
            session, job.file_id, job.model_id
        ):
            raise ProviderError(REVISION_UNAVAILABLE, code=REVISION_UNAVAILABLE)
        if authority is not None:
            if job.printer_id != authority.printer_id or (
                job.requested_by is not None and job.requested_by != authority.user_id
            ):
                raise OperationError(
                    "printer_permission_denied", kind=ErrorKind.FORBIDDEN
                )
            authority.require_current(
                session, job.model_id if job.source == "vault" else None
            )
        job.start_requested_at = now
        job.start_confirmed_at = None
        job.last_run_before_start = asdict(last_run) if last_run is not None else None
        session.add(job)
        session.commit()
        return now


def confirm_start(session: Session, job_id: int, requested_at: datetime) -> bool:
    """Record the successful acknowledgement of this exact command once."""
    now = utcnow().replace(tzinfo=None)
    state = col(PrintJob.state)
    started_at = col(PrintJob.started_at)
    uploading = state == PrintJobState.UPLOADING
    columns = inspect(PrintJob).columns
    acknowledged = session.exec(
        update(PrintJob)
        .where(
            col(PrintJob.id) == job_id,
            col(PrintJob.start_requested_at) == requested_at,
            col(PrintJob.start_confirmed_at).is_(None),
            col(PrintJob.finished_at).is_(None),
            state.in_(
                (PrintJobState.UPLOADING, PrintJobState.PRINTING, PrintJobState.PAUSED)
            ),
            live(PrintJob),
        )
        .values(
            start_confirmed_at=now,
            state=case(
                (uploading, literal(PrintJobState.STARTED, columns.state.type)),
                else_=state,
            ),
            started_at=case(
                (uploading, literal(now, columns.started_at.type)), else_=started_at
            ),
            start_time_known=uploading | col(PrintJob.start_time_known),
            error=None,
            retryable=False,
            blocked_reason=None,
            updated_at=now,
        )
        .returning(col(PrintJob.id))
    ).scalar_one_or_none()
    if acknowledged is None:
        return False
    release(session, job_id)
    return True


def fresh_start_request(job: PrintJob, now: datetime) -> bool:
    return (
        job.start_requested_at is not None
        and timedelta(0)
        <= ensure_utc(now) - ensure_utc(job.start_requested_at)
        <= START_OBSERVATION_MAX_AGE
    )


def has_start_intent(session: Session, job: PrintJob, now: datetime) -> bool:
    """A transfer lease alone never grants a live report the queued plan."""
    if job.printer_id is None or not fresh_start_request(job, now):
        return False
    lease = session.get(PrinterDispatchLease, job.printer_id)
    return lease is not None and lease.job_id == job.id


def lock_stock_settlement(session: Session, jobs: Sequence[PrintJob]) -> None:
    """With jobs locked, fence their leases and stock before mutating job state.

    On PostgreSQL even an autoflush of a state change takes the shared library
    revision row. Admission already owns stock when its insert takes that row.
    All terminal writers must use that order, including multi-job observations.
    """
    if not any(job.spool_selection_target is not None for job in jobs):
        return
    session.exec(
        select(col(PrinterDispatchLease.printer_id))
        .where(col(PrinterDispatchLease.job_id).in_(job.id for job in jobs))
        .order_by(col(PrinterDispatchLease.job_id))
        .with_for_update()
    ).all()
    spool_reservations.lock_stock(session)


def release(session: Session, job_id: int) -> None:
    started = session.exec(
        select(PrintJob)
        .where(col(PrintJob.id) == job_id, col(PrintJob.state) == PrintJobState.STARTED)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if started is not None:
        production_attempts.record(session, started)
    session.exec(
        delete(PrinterDispatchLease).where(col(PrinterDispatchLease.job_id) == job_id)
    )


def _queue_would_print_next(printer: Printer) -> bool:
    capabilities = routing_capabilities(capabilities_for_provider, printer.provider)
    return capabilities is not None and can_schedule_printer(
        effective_capabilities(printer, capabilities)
    )


def needs_bed_release(printer: Printer) -> bool:
    """Whether a managed print's part keeps the next one off this printer's bed."""
    return printer.operator_release_required or printer.provider in MONITORING_PROVIDERS


def _stored(moment: datetime) -> datetime:
    return ensure_utc(moment).replace(tzinfo=None)


def _awaited_releases(printer_id: int | None) -> SelectOfScalar[PrintJob]:
    return select(PrintJob).where(
        PrintJob.printer_id == printer_id, PENDING_RELEASE_PREDICATE, live(PrintJob)
    )


def require_released_bed(session: Session, printer_id: int) -> None:
    """Refuse a direct start while a person still has to clear the bed.

    The queue waits by itself. A bed an operator deliberately holds drains the queue
    and leaves a direct start to that person.
    """
    if session.exec(_awaited_releases(printer_id).limit(1)).first() is not None:
        raise OperationError(BED_NOT_RELEASED, kind=ErrorKind.CONFLICT)


def withdraw_earlier_holds(session: Session, job: PrintJob) -> None:
    """Withdraw the releases awaited for prints that ended before *job* began.

    Nothing prints over a part, so the bed was cleared for *job*, and its own release
    answers for all of them. What an operator already decided stays.
    """
    began = job.started_at or job.start_requested_at
    if began is None:
        return
    earlier = _awaited_releases(job.printer_id).where(
        col(PrintJob.id) != job.id, col(PrintJob.finished_at) <= _stored(began)
    )
    for replaced in session.exec(earlier.with_for_update()).all():
        replaced.operator_gate_state = OperatorGateState.NOT_REQUIRED
        replaced.updated_at = utcnow()
        session.add(replaced)


def _later_print_awaits_release(session: Session, job: PrintJob) -> bool:
    if job.finished_at is None:
        return False
    later = _awaited_releases(job.printer_id).where(
        col(PrintJob.id) != job.id,
        col(PrintJob.started_at) >= _stored(job.finished_at),
    )
    return session.exec(later.limit(1)).first() is not None


def hold_bed(
    session: Session, job: PrintJob, printer: Printer | None, *, part_left: bool
) -> None:
    """Keep the next print off a bed that an ended one may still occupy.

    Every path that ends a managed print which reached the printer calls this,
    whether it completed, failed or was cancelled, and whether the printer
    reported the end live, its history told it, or an operator recorded it. So
    does a print that vanished, as after a power cut. A bed the operator already
    answered for is not asked about again when history later explains the print.

    A print started at the printer leaves a part too. It holds the bed only where
    the queue would start the next one, and only with evidence that its part may
    still be there (``part_left``): PrintStash saw it running, or
    ``hold_bed_of_last_run`` found nothing that cleared the bed since. A run that
    replaced it shows that somebody cleared the bed.

    One bed waits for one release: that of the latest print on it.
    """
    if (
        job.state in TERMINAL
        and job.operator_gate_state is OperatorGateState.NOT_REQUIRED
        and printer is not None
        and needs_bed_release(printer)
        and (job.source == "vault" or (part_left and _queue_would_print_next(printer)))
        and not _later_print_awaits_release(session, job)
    ):
        job.operator_gate_state = OperatorGateState.PENDING
        withdraw_earlier_holds(session, job)


def bed_used_since(session: Session, job: PrintJob) -> bool:
    """Whether a later managed print already ran where this vanished one did.

    History can end a print months after it vanished. Ask this only of a vanished
    print: start times decide here, and a clock set back would make the print
    before one that has just ended look later. The bed was cleared for the
    later print, which asks for its own release, so the old one has nothing left
    to ask. A later job counts only with evidence that it reached the printer.
    """
    if job.started_at is None:
        return False
    return _another_print_reached_the_bed(
        session,
        job,
        job.started_at,
        PrintJob.source == "vault",
        col(PrintJob.started_at) > job.started_at,
    )


def _another_print_reached_the_bed(
    session: Session, job: PrintJob, since: datetime, *which: ColumnElement[bool] | bool
) -> bool:
    ran = or_(
        col(PrintJob.state) == PrintJobState.COMPLETED,
        col(PrintJob.error) == PROVIDER_JOB_DISAPPEARED,
        col(PrintJob.provider_started_at).is_not(None),
        col(PrintJob.operator_gate_state) != OperatorGateState.NOT_REQUIRED,
    )
    others = (
        select(PrintJob.id)
        .where(
            PrintJob.printer_id == job.printer_id,
            col(PrintJob.id) != job.id,
            *which,
            live(PrintJob),
        )
        .limit(1)
    )
    ended = others.where(col(PrintJob.finished_at) > since, ran)
    running = others.where(
        ACTIVE_PRINT_STATE_PREDICATE, col(PrintJob.state).in_(_ON_THE_BED)
    )
    return any(session.exec(query).first() is not None for query in (ended, running))


@dataclass(frozen=True)
class LastRunOnBed:
    """The newest run a read of the printer's history brought, on its clock.

    ``read_before`` is when PrintStash last read that history to its end, on its
    own clock. The run was not there yet, so it ended after that. ``read_at`` is
    when this read took place. ``seen_at`` is when PrintStash saw the run begin, if
    it watched it. Two watched prints are ordered by that and not by their dates,
    which a corrected printer clock can put the wrong way round.
    """

    started_at: datetime
    finished_at: datetime | None
    read_before: datetime | None
    read_at: datetime
    seen_at: datetime | None = None

    @property
    def ended_by(self) -> datetime:
        ended = self.finished_at or self.started_at
        if self.seen_at is None:
            return ended
        return max(ended, self.seen_at + (ended - self.started_at))

    def later_than(self, moment: datetime) -> datetime:
        """The earliest time on PrintStash's clock that is surely after ``moment``.

        A slow printer clock dates the run too early, and what came before it
        would then look later.
        """
        return max(moment, self.read_before or moment)

    def _dated_ahead(self) -> ColumnElement[bool]:
        """Prints whose date is from before the printer's clock was corrected.

        If this run is dated ahead too, the clock still is, and dates compare.
        """
        if self.started_at > self.read_at:
            return false()
        return func.coalesce(
            col(PrintJob.provider_started_at) > self.read_at, literal(False)
        )

    def began_later(self) -> ColumnElement[bool]:
        """Prints that began after this run, on the printer's clock if it tells."""
        later = self._dated_later()
        if self.seen_at is None:
            return later
        return case((_WATCHED, col(PrintJob.started_at) > self.seen_at), else_=later)

    def _dated_later(self) -> ColumnElement[bool]:
        return or_(
            and_(
                col(PrintJob.provider_started_at) > self.started_at,
                ~self._dated_ahead(),
            ),
            and_(
                or_(
                    col(PrintJob.provider_started_at).is_(None),
                    and_(
                        self._dated_ahead(), col(PrintJob.source) != "printer_history"
                    ),
                ),
                col(PrintJob.started_at) > self.later_than(self.started_at),
            ),
        )

    def began_before(self) -> ColumnElement[bool]:
        earlier = or_(
            func.coalesce(PrintJob.provider_started_at, PrintJob.started_at)
            < self.started_at,
            and_(self._dated_ahead(), ~self._dated_later()),
        )
        if self.seen_at is None:
            return earlier
        return case((_WATCHED, col(PrintJob.started_at) < self.seen_at), else_=earlier)


def hold_bed_of_last_run(
    session: Session, printer: Printer, job: PrintJob | None, run: LastRunOnBed
) -> bool:
    """Hold the bed for the last run in the printer's history, if nobody saw it end.

    PrintStash learns of such a run after it ended, so only what happened since
    can tell whether its part is still there. A print that began after it, or a
    release given after it ended, shows that the bed was cleared. Without either,
    the next queued print waits. Every older run was cleared away for this one, so
    a hold that an earlier read left on one is withdrawn.

    ``job`` is the record of the run, or None when no job shows it any more. A
    print PrintStash sent follows ``hold_bed`` alone, and one that a person logged
    has been seen by that person. Returns whether the bed is held from now on.
    """
    if not printer.operator_release_required:
        return False
    older = select(PrintJob).where(
        PrintJob.printer_id == printer.id,
        PENDING_RELEASE_PREDICATE,
        col(PrintJob.source).in_(_STARTED_AT_THE_PRINTER),
        run.began_before(),
        live(PrintJob),
    )
    for replaced in session.exec(older.with_for_update()).all():
        if job is None or replaced.id != job.id:
            replaced.operator_gate_state = OperatorGateState.NOT_REQUIRED
            replaced.updated_at = utcnow()
            session.add(replaced)
    if (
        job is None
        or job.source not in _STARTED_AT_THE_PRINTER
        or job.operator_gate_state is not OperatorGateState.NOT_REQUIRED
        or _cleared_since(session, job, run)
    ):
        return False
    hold_bed(session, job, printer, part_left=True)
    session.add(job)
    return job.operator_gate_state is OperatorGateState.PENDING


def _cleared_since(session: Session, job: PrintJob, run: LastRunOnBed) -> bool:
    if _another_print_reached_the_bed(session, job, run.started_at, run.began_later()):
        return True
    recent = (
        select(PrintJob.operator_gate_state, PrintJob.operator_decided_at)
        .where(
            PrintJob.printer_id == job.printer_id,
            col(PrintJob.finished_at).is_not(None),
            live(PrintJob),
        )
        .order_by(col(PrintJob.finished_at).desc())
        .limit(_RELEASES_LOOKED_AT)
        .subquery()
    )
    released = select(recent.c.operator_decided_at).where(
        recent.c.operator_gate_state == OperatorGateState.RELEASED,
        recent.c.operator_decided_at > run.later_than(run.ended_by),
    )
    return session.exec(released.limit(1)).first() is not None


def release_for_purge(session: Session, scope: ColumnElement[bool]) -> bool:
    """Drop the reservations of jobs about to lose their history or printer.

    An upload in progress still needs its reservation, so nothing is dropped
    and the purge must wait for it to settle.
    """
    leases = (
        select(PrinterDispatchLease.printer_id, PrintJob.state)
        .join(PrintJob, col(PrintJob.id) == col(PrinterDispatchLease.job_id))
        .where(scope)
        .order_by(col(PrinterDispatchLease.job_id))
        .with_for_update(of=PrinterDispatchLease)
    )
    reserved = session.exec(leases).all()
    if any(state == PrintJobState.UPLOADING for _, state in reserved):
        return False
    session.exec(
        delete(PrinterDispatchLease).where(
            col(PrinterDispatchLease.printer_id).in_(
                [printer_id for printer_id, _ in reserved]
            )
        )
    )
    return True


def release_unstarted(
    session: Session, job: PrintJob, *, confirmed: bool = False
) -> None:
    assert job.id is not None
    release(session, job.id)
    if job.spool_selection_target is not None and (
        job.requested_by is not None or job.dispatch_claimed_at is not None
    ):
        spool_reservations.stage_no_start(session, job, confirmed=confirmed)


def complete_upload(session: Session, attempt: DispatchAttempt) -> bool:
    """Finish a transfer that was never going to start a print."""
    now = utcnow()
    changed = (
        session.exec(
            update(PrintJob)
            .where(attempt.transferring())
            .values(state=PrintJobState.COMPLETED, finished_at=now, updated_at=now)
        ).rowcount
        == 1
    )
    if changed:
        release(session, attempt.job_id)
    return changed


def withdraw(session: Session, attempt: DispatchAttempt, printer_id: int) -> bool:
    """Forget a direct send that its printer was not ready to receive."""
    begin_write(session, immediate=True)
    production_attempts.lock_printer(session, printer_id)
    job = production_attempts.lock_job(session, attempt.job_id)
    if job is None or not attempt.owns(job) or job.start_requested_at is not None:
        return False
    release_unstarted(session, job)
    session.delete(job)
    session.commit()
    return True


def fail(
    session: Session,
    attempt: DispatchAttempt,
    code: str,
    *,
    queued: bool = False,
    definitely_not_started: bool = False,
) -> bool:
    """Settle only our still-uploading attempt, so a live report can win."""
    now = utcnow()
    job = production_attempts.lock_job(session, attempt.job_id)
    if job is None or not attempt.owns(job):
        return False
    unknown = code == OUTCOME_UNKNOWN or (
        job.spool_selection_target is not None
        and job.start_requested_at is not None
        and not definitely_not_started
    )
    if unknown:
        code = OUTCOME_UNKNOWN
    else:
        lock_stock_settlement(session, [job])
    values = {
        "state": PrintJobState.FAILED,
        "error": code,
        "finished_at": now,
        "updated_at": now,
        "retryable": queued and not unknown,
        "production_cost": None,
    }
    changed = (
        session.exec(
            update(PrintJob).where(attempt.transferring()).values(**values)
        ).rowcount
        == 1
    )
    if changed and not unknown:
        release_unstarted(session, job, confirmed=definitely_not_started)
    return changed


def settle_unknown(
    session: Session,
    job: PrintJob,
    resolution: DispatchResolution,
    *,
    actor_id: int | None = None,
) -> bool:
    """Compare and set so an operator decision and an MQTT report cannot both win."""
    assert job.id is not None
    if job.spool_selection_target is not None:
        current = production_attempts.lock_job(session, job.id)
        if current is None:
            return False
        lock_stock_settlement(session, [current])
    now = utcnow()
    values = {
        "error": None,
        "updated_at": now,
        "updated_by": actor_id,
        "retryable": resolution is DispatchResolution.DID_NOT_PRINT,
    }
    if resolution is DispatchResolution.REBOUND:
        values.update(state=PrintJobState.STARTED, finished_at=None)
    elif resolution is DispatchResolution.PRINTED:
        values.update(state=PrintJobState.COMPLETED, finished_at=now, progress=1.0)
    else:
        values.update(
            error="operator_confirmed_not_printed",
            production_cost=None,
            provider_job_id=None,
            provider_started_at=None,
        )
    result = session.exec(
        update(PrintJob)
        .where(
            col(PrintJob.id) == job.id,
            col(PrintJob.state) == PrintJobState.FAILED,
            col(PrintJob.error) == OUTCOME_UNKNOWN,
        )
        .values(**values)
    )
    if result.rowcount != 1:
        return False
    session.refresh(job)
    if resolution is DispatchResolution.REBOUND:
        restore_launch_cost(job)
    session.add(
        PrintDispatchResolution(
            job_id=job.id, resolution=resolution, resolved_by=actor_id
        )
    )
    release(session, job.id)
    if resolution is DispatchResolution.DID_NOT_PRINT:
        spool_reservations.stage_no_start(session, job, confirmed=True)
    return True
