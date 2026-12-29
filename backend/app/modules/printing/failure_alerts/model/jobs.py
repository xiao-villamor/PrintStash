"""The Job that installs the model and then lets it watch."""

import time

from app.db.models import Job, JobKind, LaneName
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.printing.failure_alerts import configuration
from app.modules.printing.failure_alerts.detector import (
    DetectorError,
    UnreadablePhoto,
    blank_photo,
)
from app.modules.printing.failure_alerts.model import installation, release
from app.modules.printing.failure_alerts.model.installation import (
    InstallCancelled,
    InstallError,
)
from app.modules.printing.failure_alerts.model.process import model_process
from app.modules.work.contracts import JobContext, JobDefinition, JobOutcome, Step
from app.schemas.failure_alerts import ModelInstallProblem

REPORT_EVERY_S = 0.5


def _install_file(ctx: JobContext) -> None:
    size = release.current().size
    received = 0
    reported = time.monotonic()

    def progress(count: int) -> None:
        nonlocal received, reported
        received += count
        if time.monotonic() - reported >= REPORT_EVERY_S:
            reported = time.monotonic()
            ctx.update(
                processed=received, total=size, progress=min(99, 100 * received / size)
            )

    installation.install(
        get_session_factory(), cancelled=ctx.cancelled, progress=progress
    )


def _prove_it_runs() -> None:
    try:
        model_process.confidences(blank_photo().data)
    except DetectorError, UnreadablePhoto:
        raise InstallError(ModelInstallProblem.DOES_NOT_RUN) from None


def _install(ctx: JobContext) -> None:
    try:
        _install_file(ctx)
        _prove_it_runs()
    except InstallCancelled:
        return
    except InstallError as error:
        ctx.finish(JobOutcome.FAILED, error=error.problem.value, retryable=False)
        return
    with get_session_factory().scoped_session() as session:
        begin_write(session, immediate=True)
        if ctx.cancelled():
            session.rollback()
            return
        configuration.use_model(session, session.get_one(Job, ctx.job_id).owner_user_id)
        session.commit()


def definition() -> JobDefinition:
    return JobDefinition(
        name=JobKind.PRINTING_FAILURE_MODEL,
        lane=LaneName.NETWORK,
        label="Failure detection model",
        steps=(Step("printing.failure_model.install", _install),),
        mutating=False,
        survives_restore=False,
    )
