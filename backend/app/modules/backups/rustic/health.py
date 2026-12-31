"""What still needs attention in a repository, read from its whole task history.

Each kind of failure stands until the same kind of work succeeds, so a later refresh or
another harmless task cannot hide a failed snapshot, a missing copy or damaged data.
"""

from collections.abc import Collection, Sequence
from datetime import datetime

from sqlalchemy import ColumnElement, and_, or_
from sqlmodel import Session, col, func, select

from app.db.models.rustic import (
    RusticRepository,
    RusticSnapshot,
    RusticTask,
    SnapshotAction,
    SnapshotState,
)
from app.schemas.snapshots import ProblemKind, RepositoryProblem

DAMAGED_DATA = ("rustic_check_failed", "rustic_repository_damaged")
INVALID_CONTENTS = (
    "rustic_manifest_invalid",
    "rustic_manifest_mismatch",
    "rustic_export_invalid",
)

_FAILED = col(RusticTask.state) == SnapshotState.FAILED
_FAILURES: dict[ProblemKind, tuple[ColumnElement[bool], SnapshotAction]] = {
    ProblemKind.SNAPSHOT: (
        and_(_FAILED, col(RusticTask.action) == SnapshotAction.CREATE),
        SnapshotAction.CREATE,
    ),
    ProblemKind.COPY: (
        and_(
            col(RusticTask.state).in_((SnapshotState.FAILED, SnapshotState.CANCELLED)),
            col(RusticTask.action) == SnapshotAction.COPY,
            col(RusticTask.source_snapshot_id).is_not(None),
        ),
        SnapshotAction.COPY,
    ),
    ProblemKind.CHECK: (
        and_(
            _FAILED,
            col(RusticTask.action) == SnapshotAction.CHECK,
            col(RusticTask.error_code).not_in(DAMAGED_DATA),
        ),
        SnapshotAction.CHECK,
    ),
    ProblemKind.DAMAGE: (
        and_(_FAILED, col(RusticTask.error_code).in_(DAMAGED_DATA)),
        SnapshotAction.CHECK,
    ),
}


def problems(
    session: Session, keys: Collection[str]
) -> dict[str, list[RepositoryProblem]]:
    """The failures nothing has resolved, for each of these repositories."""
    found: dict[str, list[RepositoryProblem]] = {key: [] for key in keys}
    for kind, (failure, resolving) in _FAILURES.items():
        for key, code, at in _standing(session, keys, failure, resolving):
            found[key].append(
                RepositoryProblem.model_validate({"kind": kind, "code": code, "at": at})
            )
    for key, code, at in _invalid_contents(session, keys):
        found[key].append(
            RepositoryProblem.model_validate(
                {"kind": ProblemKind.CONTENTS, "code": code, "at": at}
            )
        )
    return found


def last_snapshots(session: Session, keys: Collection[str]) -> dict[str, datetime]:
    """When the newest listed snapshot of each repository was made."""
    newest = (
        select(func.max(RusticSnapshot.created_at))
        .where(RusticSnapshot.repository_id == RusticRepository.id)
        .correlate(RusticRepository)
        .scalar_subquery()
    )
    rows = session.exec(
        select(RusticRepository.id, newest).where(col(RusticRepository.id).in_(keys))
    )
    return {key: at for key, at in rows if at is not None}


def failed_checks(
    session: Session, key: str, snapshot_ids: Collection[str]
) -> dict[str, datetime]:
    """When each of these snapshots last proved unusable, unless it passed since."""
    rows = session.exec(
        select(RusticSnapshot.snapshot_id, func.max(RusticTask.created_at))
        .join(RusticTask, _contents_failure())
        .where(
            RusticSnapshot.repository_id == key,
            col(RusticSnapshot.snapshot_id).in_(snapshot_ids),
        )
        .group_by(RusticSnapshot.snapshot_id)
    )
    return dict(rows.all())


def _standing(
    session: Session,
    keys: Collection[str],
    failure: ColumnElement[bool],
    resolving: SnapshotAction,
) -> Sequence[tuple[str, str | None, datetime]]:
    newest = (
        select(RusticTask.id)
        .where(RusticTask.repository_id == RusticRepository.id, failure)
        .order_by(col(RusticTask.created_at).desc(), col(RusticTask.id).desc())
        .limit(1)
        .correlate(RusticRepository)
        .scalar_subquery()
    )
    resolved = (
        select(func.max(RusticTask.created_at))
        .where(
            RusticTask.repository_id == RusticRepository.id,
            RusticTask.state == SnapshotState.COMPLETED,
            RusticTask.action == resolving,
        )
        .correlate(RusticRepository)
        .scalar_subquery()
    )
    return session.exec(
        select(RusticRepository.id, RusticTask.error_code, RusticTask.created_at)
        .join(RusticTask, col(RusticTask.id) == newest)
        .where(
            col(RusticRepository.id).in_(keys),
            or_(resolved.is_(None), resolved < RusticTask.created_at),
        )
    ).all()


def _contents_failure() -> ColumnElement[bool]:
    """One task that found a listed snapshot unusable after it last passed."""
    return and_(
        col(RusticTask.repository_id) == RusticSnapshot.repository_id,
        _FAILED,
        col(RusticTask.snapshot_id) == RusticSnapshot.snapshot_id,
        col(RusticTask.action).in_((SnapshotAction.VERIFY, SnapshotAction.EXPORT)),
        col(RusticTask.error_code).in_(INVALID_CONTENTS),
        or_(
            col(RusticSnapshot.verified_at).is_(None),
            col(RusticSnapshot.verified_at) < RusticTask.created_at,
        ),
    )


def _invalid_contents(
    session: Session, keys: Collection[str]
) -> Sequence[tuple[str, str | None, datetime]]:
    newest = (
        select(RusticTask.id)
        .join(RusticSnapshot, _contents_failure())
        .where(RusticTask.repository_id == RusticRepository.id)
        .order_by(col(RusticTask.created_at).desc(), col(RusticTask.id).desc())
        .limit(1)
        .correlate(RusticRepository)
        .scalar_subquery()
    )
    return session.exec(
        select(RusticRepository.id, RusticTask.error_code, RusticTask.created_at)
        .join(RusticTask, col(RusticTask.id) == newest)
        .where(col(RusticRepository.id).in_(keys))
    ).all()
