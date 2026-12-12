"""Claim, collect and apply meter evidence across short transactions."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from random import uniform
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlmodel import Session, col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import Job, JobKind, JobState, LaneName, Printer, User
from app.db.models.energy import (
    EnergyBinding,
    EnergyConnection,
    EnergyCredential,
    EnergyHealth,
    EnergyWork,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.work.contracts import (
    JobContext,
    JobDefinition,
    JobOutcome,
    RetryPolicy,
    Step,
)
from app.modules.work.sources import ScheduleSource, fixed
from app.schemas.energy import ProbeRequest

from . import EnergyError, ErrorCode, ReadingQuality, collector, sampling

_LEASE = timedelta(seconds=2 * collector.PASS_TIMEOUT)
_CONNECTION_LIMIT = 4
_RETRY_SECONDS = (5, 15, 60, 300)


class ConnectionBusy(Exception):
    """Retry admission without spending another provider request."""


@dataclass(frozen=True, slots=True)
class Failure:
    code: str
    health: EnergyHealth
    park: bool = True
    retry_after: int = 0


@dataclass(frozen=True, slots=True)
class LockedWork:
    item: EnergyWork
    connection: EnergyConnection
    binding: EnergyBinding | None
    printer: Printer | None
    refused: Failure | None


@dataclass(frozen=True, slots=True)
class Claim:
    lease: UUID
    version: int
    target: collector.Target
    selection: ProbeRequest


def _identity(subject: str) -> UUID:
    prefix, _, value = subject.partition("/")
    work_id = UUID(value)
    if prefix != "energy" or value != str(work_id):
        raise ValueError("invalid_energy_subject")
    return work_id


def _job(session: Session, ctx: JobContext) -> Job | None:
    row = session.get(Job, ctx.job_id, with_for_update=True)
    if (
        row is None
        or row.kind != JobKind.PRINTING_ENERGY
        or row.subject_key != ctx.subject_key
        or row.state != JobState.RUNNING
        or row.attempts != ctx.attempt
        or row.execution_epoch != ctx.execution_epoch
    ):
        return None
    return row


def _lock(session: Session, work_id: UUID) -> LockedWork | None:
    item = session.get(EnergyWork, work_id)
    if item is None:
        return None
    # Match the API lock order (actor, connection, printer, binding, work).
    # Read credentials only after these locks establish authority.
    actor_id = item.actor_id
    actor = None
    if item.binding_id is None and actor_id is not None:
        actor = session.exec(
            select(User)
            .where(User.id == actor_id, User.is_superuser, User.is_active, live(User))
            .with_for_update()
        ).first()
    connection = session.get(EnergyConnection, item.connection_id, with_for_update=True)
    if connection is None:
        return None
    binding = (
        session.get(EnergyBinding, item.binding_id)
        if item.binding_id is not None
        else None
    )
    printer = None
    if binding is not None:
        printer = session.exec(
            select(Printer)
            .where(Printer.id == binding.printer_id, live(Printer))
            .with_for_update()
        ).first()
        session.refresh(binding, with_for_update=True)
    session.refresh(item, with_for_update=True)

    refused = None
    if connection.version != item.connection_version or connection.health in (
        EnergyHealth.PAUSED,
        EnergyHealth.RETIRED,
    ):
        refused = Failure("energy_connection_changed", EnergyHealth.PAUSED)
    elif item.binding_id is None:
        if actor is None or actor.id != item.actor_id:
            refused = Failure("energy_admin_required", EnergyHealth.UNAUTHORIZED)
        elif item.expires_at is None or ensure_utc(item.expires_at) <= utcnow():
            refused = Failure("energy_probe_expired", EnergyHealth.NO_DATA)
    elif (
        binding is None
        or printer is None
        or binding.printer_id != printer.id
        or binding.ended_at is not None
        or binding.connection_id != connection.id
        or binding.connection_version != connection.version
    ):
        refused = Failure("energy_binding_changed", EnergyHealth.PAUSED)
    elif binding.health == EnergyHealth.REVIEW:
        refused = Failure("energy_binding_requires_review", EnergyHealth.REVIEW)
    elif connection.health == EnergyHealth.UNAUTHORIZED:
        refused = Failure(
            "energy_connection_unauthorized", EnergyHealth.UNAUTHORIZED, park=False
        )
    return LockedWork(item, connection, binding, printer, refused)


def _problem(error: EnergyError) -> Failure:
    code = error.code
    if code in (ErrorCode.AUTHENTICATION, ErrorCode.INVALID_CREDENTIAL):
        return Failure(code.value, EnergyHealth.UNAUTHORIZED)
    if code in (
        ErrorCode.DNS_FAILURE,
        ErrorCode.TRANSPORT_FAILURE,
        ErrorCode.TIMEOUT,
        ErrorCode.RATE_LIMITED,
        ErrorCode.UPSTREAM_FAILURE,
        ErrorCode.UNAVAILABLE,
    ):
        health = (
            EnergyHealth.NO_DATA
            if code == ErrorCode.UNAVAILABLE
            else EnergyHealth.DELAYED
        )
        return Failure(
            code.value, health, park=False, retry_after=error.retry_after_seconds or 0
        )
    return Failure(code.value, EnergyHealth.REVIEW)


def _backoff(failures: int, retry_after: int) -> timedelta:
    base = _RETRY_SECONDS[min(failures - 1, len(_RETRY_SECONDS) - 1)]
    return timedelta(
        seconds=max(min(retry_after, 300), min(300, base * uniform(1.0, 1.2)))
    )


def _fail(work: LockedWork, failure: Failure, *, now: datetime, current: bool) -> None:
    item, binding, connection = work.item, work.binding, work.connection
    item.lease_id = None
    item.error_code = failure.code
    item.health = failure.health
    item.failures += 1
    item.due_at = (
        now + _backoff(item.failures, failure.retry_after)
        if item.binding_id is not None and not failure.park
        else None
    )
    if item.binding_id is None:
        item.result = None
    if not current:
        return
    if binding is not None:
        binding.health = failure.health
        binding.error_code = failure.code
    # Preserve a shared auth failure until rotation or a successful admin test.
    # A missing or changed entity on one printer is channel-local evidence.
    if failure.health == EnergyHealth.UNAUTHORIZED or (
        connection.health != EnergyHealth.UNAUTHORIZED
        and (binding is None or failure.health == EnergyHealth.DELAYED)
    ):
        connection.health = failure.health
        connection.error_code = failure.code


def _channels(selection: ProbeRequest) -> set[str | int]:
    return {
        value
        for value in (
            selection.output,
            selection.energy_entity,
            selection.power_entity,
            selection.topic,
        )
        if value is not None
    }


def _busy(
    session: Session, item: EnergyWork, selection: ProbeRequest, now: datetime
) -> bool:
    # The connection lock serializes admission across workers. The short
    # deadline also frees slots after an executor dies without settling.
    held = session.exec(
        select(col(EnergyWork.selection))
        .where(
            EnergyWork.connection_id == item.connection_id,
            EnergyWork.id != item.id,
            col(EnergyWork.lease_id).is_not(None),
            col(EnergyWork.due_at) > now,
        )
        .limit(_CONNECTION_LIMIT)
    ).all()
    if len(held) == _CONNECTION_LIMIT:
        return True
    channels = _channels(selection)
    return any(
        channels & _channels(ProbeRequest.model_validate(other)) for other in held
    )


def _claim(ctx: JobContext, work_id: UUID) -> Claim | Failure | None:
    with get_session_factory().scoped_session() as session:
        begin_write(session, immediate=True)
        job = _job(session, ctx)
        if job is None:
            return None
        work = _lock(session, work_id)
        if work is None or work.item.due_at is None:
            return None
        item = work.item
        if item.binding_id is None and job.owner_user_id != item.actor_id:
            # An unrelated Job cannot revoke or publish another admin's test.
            return Failure("energy_admin_required", EnergyHealth.UNAUTHORIZED)
        now = utcnow()
        if work.refused is not None:
            _fail(work, work.refused, now=now, current=False)
            session.commit()
            return work.refused
        if item.due_at is not None and ensure_utc(item.due_at) > now:
            if item.binding_id is None and item.lease_id is not None:
                raise ConnectionBusy
            return None
        try:
            selection = ProbeRequest.model_validate(item.selection)
        except ValidationError:
            failure = Failure("invalid_selection", EnergyHealth.REVIEW)
            _fail(work, failure, now=now, current=True)
            session.commit()
            return failure
        if _busy(session, item, selection, now):
            if item.binding_id is None:
                raise ConnectionBusy
            item.lease_id = None
            item.due_at = now + _backoff(1, 0)
            session.commit()
            return None
        try:
            credential = session.get(EnergyCredential, item.connection_id)
        except ValueError, OSError:
            # Encrypted columns can fail to materialize after a key loss.
            credential = None
        if credential is None:
            failure = Failure(
                "energy_credentials_unavailable", EnergyHealth.UNAUTHORIZED
            )
            _fail(work, failure, now=now, current=True)
            session.commit()
            return failure
        item.lease_id = uuid4()
        item.due_at = now + _LEASE
        claim = Claim(
            item.lease_id,
            item.connection_version,
            collector.Target(
                work.connection.provider,
                credential.endpoint,
                credential.token,
                work.connection.allow_http,
                credential.username,
            ),
            selection,
        )
        session.commit()
        return claim


def _owns(work: LockedWork, claim: Claim) -> bool:
    return (
        work.item.lease_id == claim.lease
        and work.item.connection_version == claim.version
    )


def _lease_valid(work: LockedWork, now: datetime) -> bool:
    return work.item.due_at is not None and ensure_utc(work.item.due_at) > now


def _authorized(ctx: JobContext, work_id: UUID, claim: Claim) -> bool:
    with get_session_factory().scoped_session() as session:
        begin_write(session, immediate=True)
        if _job(session, ctx) is None:
            return False
        work = _lock(session, work_id)
        return bool(
            work
            and _owns(work, claim)
            and work.refused is None
            and _lease_valid(work, utcnow())
        )


def _apply(
    session: Session,
    work: LockedWork,
    collection: collector.Collection,
    *,
    now: datetime,
) -> Failure | None:
    item, binding, connection = work.item, work.binding, work.connection
    if item.binding_id is None:
        evidence = collection.evidence
        item.due_at = None
        if any(
            reading.quality == ReadingQuality.STALE for reading in collection.readings
        ):
            evidence = evidence.model_copy(update={"fingerprint": None})
            item.health = EnergyHealth.DELAYED
            item.error_code = "energy_stale"
        elif not evidence.sensors:
            item.health = EnergyHealth.NO_DATA
            item.error_code = "energy_no_sensors"
        else:
            item.health = EnergyHealth.CONNECTED
            item.error_code = None
        item.result = evidence.model_dump(mode="json")
    else:
        assert binding is not None and work.printer is not None
        if (
            not binding.fingerprint
            or collection.evidence.fingerprint != binding.fingerprint
        ):
            return Failure(ErrorCode.IDENTITY_CHANGED.value, EnergyHealth.REVIEW)
        try:
            fresh = sampling.store(session, binding, collection.readings, now=now)
        except sampling.ReportConflict:
            return Failure("energy_report_conflict", EnergyHealth.REVIEW)
        item.due_at = now + sampling.interval(binding, work.printer.status)
        if fresh is None or any(
            reading.quality == ReadingQuality.STALE for reading in collection.readings
        ):
            item.health = EnergyHealth.DELAYED
            item.error_code = (
                "energy_stale"
                if any(reading.report_id for reading in collection.readings)
                else "energy_freshness_unverified"
            )
        else:
            item.health = EnergyHealth.CONNECTED
            item.error_code = None
        if fresh is not None and (
            binding.last_success is None or ensure_utc(binding.last_success) < fresh
        ):
            binding.last_success = fresh
        binding.health = item.health
        binding.error_code = item.error_code
    item.lease_id = None
    item.failures = 0
    connection.health = EnergyHealth.CONNECTED
    connection.error_code = None
    connection.last_success = now
    return None


def _finish(
    ctx: JobContext,
    work_id: UUID,
    claim: Claim,
    outcome: collector.Collection | Failure | None,
) -> Failure | None:
    with get_session_factory().scoped_session() as session:
        begin_write(session, immediate=True)
        if _job(session, ctx) is None:
            return None
        work = _lock(session, work_id)
        if work is None or not _owns(work, claim):
            return None
        now = utcnow()
        failure = work.refused
        if failure is not None:
            _fail(work, failure, now=now, current=False)
        elif not _lease_valid(work, now):
            failure = Failure("energy_lease_expired", EnergyHealth.DELAYED, park=False)
            _fail(work, failure, now=now, current=False)
        elif isinstance(outcome, Failure):
            failure = outcome
            _fail(work, failure, now=now, current=True)
        elif outcome is not None:
            failure = _apply(session, work, outcome, now=now)
            if failure is not None:
                _fail(work, failure, now=now, current=True)
        session.commit()
        return failure


def _collect(ctx: JobContext) -> None:
    work_id = _identity(ctx.subject_key)
    claim = _claim(ctx, work_id)
    if isinstance(claim, Failure):
        ctx.finish(JobOutcome.FAILED, error=claim.code)
    if not isinstance(claim, Claim):
        return
    outcome: collector.Collection | Failure | None
    try:
        outcome = collector.collect(
            claim.target,
            claim.selection,
            authorized=lambda: _authorized(ctx, work_id, claim),
        )
    except EnergyError as error:
        outcome = _problem(error)
    except collector.CollectionWithdrawn:
        outcome = None
    failure = _finish(ctx, work_id, claim, outcome)
    if failure is not None:
        ctx.finish(JobOutcome.FAILED, error=failure.code)


def _cancel(session: Session, subject: str) -> None:
    work = _lock(session, _identity(subject))
    if work is None or work.item.due_at is None:
        return
    item = work.item
    item.lease_id = None
    item.due_at = None
    item.health = EnergyHealth.PAUSED
    item.error_code = "energy_cancelled"
    if work.binding is not None and work.binding.ended_at is None:
        work.binding.health = item.health
        work.binding.error_code = item.error_code


def _retry(session: Session, subject: str) -> bool:
    work = _lock(session, _identity(subject))
    if work is None or work.refused is not None:
        return False
    item = work.item
    if item.result is not None and item.binding_id is None:
        return False
    item.health = EnergyHealth.CHECKING
    item.lease_id = None
    item.error_code = None
    item.due_at = utcnow()
    return True


def _failed(session: Session, subject: str, _error: str) -> None:
    # The engine only runs this for the current Job. Preserve a committed
    # result or diagnostic, and let recurring leases expire for rediscovery.
    work = _lock(session, _identity(subject))
    if work is None or work.item.binding_id is not None or work.item.due_at is None:
        return
    failure = work.refused or Failure("energy_probe_interrupted", EnergyHealth.DELAYED)
    _fail(work, failure, now=utcnow(), current=False)


def _compact(ctx: JobContext) -> None:
    from .alerts import evaluate
    from .retention import compact

    if ctx.cancelled():
        return
    with get_session_factory().scoped_session() as session:
        counts = compact(session, now=utcnow())
        session.commit()
    # Alert evaluation owns a separate, bounded transaction. Its retries must
    # never roll back an already completed retention pass.
    if not ctx.cancelled():
        with get_session_factory().scoped_session() as session:
            alerts = evaluate(session, now=utcnow())
            session.commit()
        counts.update({f"alerts_{name}": count for name, count in alerts.items()})
    ctx.update(result=counts)


def definitions() -> list[JobDefinition]:
    return [
        JobDefinition(
            name=JobKind.PRINTING_ENERGY_RETENTION,
            lane=LaneName.MAINTENANCE,
            label="Summarize energy readings",
            source=ScheduleSource(
                JobKind.PRINTING_ENERGY_RETENTION, fixed("*/5 * * * *")
            ),
            steps=(Step("printing.energy_retention.compact", _compact),),
            survives_restore=False,
        ),
        JobDefinition(
            name=JobKind.PRINTING_ENERGY,
            lane=LaneName.NETWORK,
            label="Printer energy",
            source=sampling.SamplingSource(),
            steps=(
                Step(
                    "printing.energy.collect",
                    _collect,
                    RetryPolicy(
                        max_attempts=6,
                        interval_seconds=5,
                        backoff_rate=1,
                        retry_on=(ConnectionBusy,),
                    ),
                ),
            ),
            cancel=_cancel,
            on_failure=_failed,
            retry=_retry,
            survives_restore=False,
        ),
    ]
