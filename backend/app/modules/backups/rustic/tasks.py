"""Snapshot task state shared by scheduling, execution and database restore."""

from typing import Literal

from sqlmodel import Session, col, select

from app.db.models.rustic import (
    RepositoryState,
    RusticRepository,
    RusticTask,
    SnapshotAction,
    SnapshotState,
)

ACTIVE = (SnapshotState.QUEUED, SnapshotState.PUBLISHING)


def abort(
    session: Session,
    task: RusticTask,
    state: Literal[SnapshotState.CANCELLED, SnapshotState.FAILED],
    reason: str,
) -> None:
    if task.state not in ACTIVE:
        return
    task.state = state
    task.error_code = reason
    row = session.get(RusticRepository, task.repository_id)
    if row and row.latest_job_id == task.id:
        row.error_code = reason
        if row.state == RepositoryState.PENDING:
            _close(row)
    if task.action == SnapshotAction.CREATE:
        for copy in queued_copies(session, task):
            copy.state = SnapshotState.CANCELLED
            copy.error_code = "rustic_primary_failed"


def _close(row: RusticRepository) -> None:
    if row.rustic_id is None:
        row.state = RepositoryState.FAILED
    else:
        row.state = RepositoryState.LOCKED
        row.password_secret = None


def queued_copies(session: Session, task: RusticTask) -> list[RusticTask]:
    return list(
        session.exec(
            select(RusticTask).where(
                RusticTask.run_id == task.run_id,
                RusticTask.action == SnapshotAction.COPY,
                RusticTask.state == SnapshotState.QUEUED,
            )
        )
    )


def pause_restored_jobs(session: Session) -> None:
    for task in session.exec(
        select(RusticTask).where(col(RusticTask.state).in_(ACTIVE))
    ).all():
        abort(session, task, SnapshotState.CANCELLED, "rustic_restored")
