"""Public repository views omit credentials and expose independent copy outcomes."""

from collections.abc import Sequence

from sqlalchemy import func
from sqlmodel import Session, col, select

from app.core.config import settings
from app.db.models.rustic import (
    RusticRepository,
    RusticSnapshot,
    RusticTask,
    SnapshotState,
)
from app.schemas.snapshots import (
    Entry,
    Overview,
    PreparedExport,
    RepositoryView,
    SnapshotPage,
)

from . import bindings, commands, health, recovery
from .cli import Rustic, RusticError


def _views(session: Session, rows: Sequence[RusticRepository]) -> list[RepositoryView]:
    keys = [row.id for row in rows]
    outcomes = _outcomes(session, rows)
    problems = health.problems(session, keys)
    snapshots = health.last_snapshots(session, keys)
    return [
        RepositoryView(
            id=row.id,
            name=row.name,
            location=row.location,
            connection_id=row.connection_id,
            rustic_id=row.rustic_id,
            state=row.state,
            primary_id=row.primary_id,
            revision=row.revision,
            enabled=row.enabled,
            automatic=row.automatic,
            time_utc=row.time_utc,
            checked_at=row.checked_at,
            last_snapshot_at=snapshots.get(row.id),
            problems=problems[row.id],
            error_code=row.error_code,
            same_disk=bindings.same_disk(row),
            latest_job_id=row.latest_job_id,
            latest_outcome=outcomes.get(row.id),
        )
        for row in rows
    ]


def _outcomes(
    session: Session, rows: Sequence[RusticRepository]
) -> dict[str, SnapshotState]:
    latest = [row.latest_job_id for row in rows if row.latest_job_id]
    return {
        key: SnapshotState(state)
        for key, state in session.exec(
            select(RusticTask.repository_id, RusticTask.state).where(
                col(RusticTask.id).in_(latest)
            )
        )
    }


def view(session: Session, row: RusticRepository) -> RepositoryView:
    return _views(session, [row])[0]


def overview(session: Session) -> Overview:
    reason = None
    try:
        Rustic().version()
    except RusticError as exc:
        reason = exc.code
    rows = session.exec(
        select(RusticRepository).order_by(col(RusticRepository.created_at))
    ).all()
    return Overview(
        available=reason is None,
        reason=reason,
        root=str(settings.rustic_root),
        retention_enabled=reason is None,
        repositories=_views(session, rows),
    )


def page(session: Session, key: str, offset: int, limit: int) -> SnapshotPage:
    commands.repository(session, key)
    match = col(RusticSnapshot.repository_id) == key
    count = session.exec(
        select(func.count()).select_from(RusticSnapshot).where(match)
    ).one()
    entries = session.exec(
        select(RusticSnapshot)
        .where(match)
        .order_by(
            col(RusticSnapshot.created_at).desc(),
            col(RusticSnapshot.snapshot_id).desc(),
        )
        .offset(offset)
        .limit(limit)
    ).all()
    failed = health.failed_checks(session, key, [row.snapshot_id for row in entries])
    return SnapshotPage(
        total=count,
        items=[
            Entry.model_validate(row).model_copy(
                update={"failed_check_at": failed.get(row.snapshot_id)}
            )
            for row in entries
        ],
    )


def prepared(session: Session) -> list[PreparedExport]:
    """The receipts outlive a restored database, which may not know their source."""
    offered = recovery.offered_exports()
    names = (
        dict(
            session.exec(
                select(RusticTask.export_id, RusticRepository.name)
                .join(
                    RusticRepository,
                    col(RusticRepository.id) == RusticTask.repository_id,
                )
                .where(
                    col(RusticTask.export_id).in_(
                        [offer.export.id for offer in offered]
                    )
                )
            ).all()
        )
        if offered
        else {}
    )
    return [
        PreparedExport(
            export_id=offer.export.id,
            snapshot_id=offer.export.snapshot_id,
            repository_name=names.get(offer.export.id),
            created_at=offer.export.captured_at,
            size_bytes=offer.export.size_bytes,
            expires_at=offer.export.expires_at,
            interrupted=offer.interrupted,
        )
        for offer in offered
    ]
