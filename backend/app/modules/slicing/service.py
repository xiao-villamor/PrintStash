from sqlalchemy import func
from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.db.models import Job, JobKind, SliceRequest, SliceStage, User
from app.db.stored_ids import stored_id
from app.db.transactions import rollback_on_failure
from app.modules.storage.capacity import CapacityManager
from app.modules.work import service as work
from app.modules.work.jobs import active_job_predicate
from app.schemas.slicing import (
    BrowserOutput,
    SliceComparison,
    SliceHistoryPage,
    SliceInput,
    SlicePlan,
    SliceStatus,
    SubmitSlice,
)

from . import access, downloads, repository, staging


def _previous(session: Session, user: User, key: str) -> SliceStatus | None:
    previous = session.exec(
        select(SliceRequest.id).where(
            SliceRequest.owner_user_id == stored_id(user),
            SliceRequest.idempotency_key == key,
        )
    ).first()
    return get(session, user, previous) if previous is not None else None


def replay(
    session: Session,
    user: User,
    request: SubmitSlice,
    *,
    client_output: BrowserOutput | None = None,
) -> SliceStatus | None:
    previous = _previous(session, user, request.idempotency_key)
    if previous is not None:
        original = previous.plan.model_dump(include=set(SliceInput.model_fields))
        if (
            original != request.input.model_dump()
            or previous.plan.client_output != client_output
        ):
            raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    return previous


def create(
    session: Session,
    user: User,
    plan: SlicePlan,
    idempotency_key: str,
    *,
    client_output: staging.Incoming | None = None,
) -> SliceStatus:
    if (plan.engine.execution == "browser") != (client_output is not None) or (
        client_output is not None
        and (
            plan.client_output is None
            or plan.client_output.sha256 != client_output.sha256
        )
    ):
        raise OperationError("slicing_browser_output", kind=ErrorKind.UNPROCESSABLE)
    if not 1 <= len(idempotency_key) <= 36:
        raise OperationError("slicing_stale", kind=ErrorKind.INVALID)
    with rollback_on_failure(session):
        CapacityManager.serialize_admission(session)
        actor = access.account(session, user.id, user.auth_version, lock=True)
        owner_id = stored_id(actor)
        existing = _previous(session, actor, idempotency_key)
        if existing is not None:
            if existing.plan.selection() != plan.selection():
                raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
            session.commit()
            return existing
        access.authorize(session, actor, plan)
        staging.retain_sources(session, actor, plan.extras)
        pending, owned = session.exec(
            select(
                func.count(), func.count().filter(col(Job.owner_user_id) == owner_id)
            )
            .select_from(Job)
            .where(Job.kind == JobKind.SLICING_SLICE, active_job_predicate())
        ).one()
        if (
            pending >= settings.staging_max_pending
            or owned >= settings.staging_max_active_per_user
        ):
            raise OperationError("slicing_busy", kind=ErrorKind.BUSY)
        row = SliceRequest(
            owner_user_id=owner_id,
            owner_auth_version=actor.auth_version,
            idempotency_key=idempotency_key,
            model_id=plan.model_id,
            design_version_id=plan.design_version_id,
            source_file_id=plan.source_file_id,
            plan_json=plan.model_dump_json(),
        )
        job_id = work.request(
            session,
            definition=JobKind.SLICING_SLICE,
            subject_key=row.id,
            owner_user_id=owner_id,
        )
        row.job_id = job_id
        session.add(row)
        response = repository.status(row)
        if client_output is not None:
            staging.attach(session, job_id, owner_id, client_output)
            client_output.retained = True
        session.commit()
    work.dispatch(job_id, JobKind.SLICING_SLICE)
    return response


def get(session: Session, user: User, slice_id: str) -> SliceStatus:
    return repository.status(repository.owned(session, user, slice_id))


def list_for_model(
    session: Session,
    user: User,
    model_id: int,
    limit: int = 50,
    *,
    before: str | None = None,
) -> SliceHistoryPage:
    if not 1 <= limit <= 100:
        raise OperationError("slicing_invalid_limit")
    return repository.history(session, user, model_id, limit, before=before)


def cancel(session: Session, user: User, slice_id: str) -> SliceStatus:
    status = get(session, user, slice_id)
    if status.stage == SliceStage.CANCELLED:
        return status
    if status.stage not in repository.ACTIVE or status.job_id is None:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    session.commit()
    try:
        work.cancel(status.job_id, actor=user)
    except OperationError as exc:
        if exc.code != "job_not_active":
            raise
        current = get(session, user, slice_id)
        if current.stage != SliceStage.CANCELLED:
            raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT) from exc
        return current
    return get(session, user, slice_id)


def compare(session: Session, user: User, left: str, right: str) -> SliceComparison:
    from . import comparison

    return comparison.compare(get(session, user, left), get(session, user, right))


def open_download(session: Session, user: User, slice_id: str) -> downloads.Download:
    current = get(session, user, slice_id)
    if current.stage == SliceStage.SAVED:
        return downloads.open_saved(repository.saved_revision(session, current))
    lease = staging.draft(session, user, current)
    return staging.LeaseChunks(lease), lease.size_bytes
