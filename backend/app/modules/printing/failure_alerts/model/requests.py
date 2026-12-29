"""Ask for the model, and say how its installation is going."""

from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import ACTIVE_JOB_STATES, Job, JobKind, JobState
from app.modules.printing.failure_alerts.model import release
from app.modules.work import service as work_service
from app.modules.work.jobs import ActiveJobExists, status_of
from app.modules.work.submission import nudge_after_commit
from app.schemas.failure_alerts import (
    FailureModelRead,
    ModelInstallFailed,
    ModelInstalling,
    ModelInstallProblem,
)

SUBJECT = "failure-model"


def require_available() -> None:
    if not release.available():
        raise OperationError("failure_model_unavailable", kind=ErrorKind.CONFLICT)


def request(session: Session, user_id: int) -> None:
    """Queue the installation; asking twice is the same request. The caller commits."""
    require_available()
    try:
        work_service.request(
            session,
            definition=JobKind.PRINTING_FAILURE_MODEL,
            subject_key=SUBJECT,
            owner_user_id=user_id,
        )
    except ActiveJobExists:
        return
    nudge_after_commit(session, JobKind.PRINTING_FAILURE_MODEL)


def _problem(error: str | None) -> ModelInstallProblem:
    known = {problem.value: problem for problem in ModelInstallProblem}
    return known.get(error or "", ModelInstallProblem.INTERRUPTED)


def _installation(session: Session) -> ModelInstalling | ModelInstallFailed | None:
    row = session.exec(
        select(Job)
        .where(Job.kind == JobKind.PRINTING_FAILURE_MODEL)
        .order_by(col(Job.created_at).desc(), col(Job.id).desc())
        .limit(1)
    ).first()
    if row is None:
        return None
    status = status_of(row)
    if row.state in ACTIVE_JOB_STATES:
        return ModelInstalling(job_id=row.id, progress=(status.progress or 0) / 100)
    if row.state is JobState.FAILED:
        return ModelInstallFailed(problem=_problem(status.error))
    return None


def read(session: Session, *, in_use: bool) -> FailureModelRead | None:
    """A model in use is installed, even while its Job is still closing."""
    if not release.available():
        return None
    model = release.current()
    return FailureModelRead(
        size_bytes=model.size,
        source_url=model.page,
        installation=None if in_use else _installation(session),
    )
