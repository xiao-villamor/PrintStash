"""A Model's design history: its Design Versions, newest first, in pages.

Every fact is aggregated per page in a fixed number of queries, whatever the
number of versions, Artifacts or prints. Geometry bytes are never read: the
dimensions and estimates come from the derived Metadata rows.
"""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy import case, func
from sqlalchemy import select as sa_select
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    CollectionRole,
    DesignVersion,
    DesignVersionParent,
    File,
    FileType,
    Metadata,
    Model,
    PrintJob,
    PrintJobState,
    User,
)
from app.db.scopes import live
from app.modules.analytics.print_facts import print_outcome
from app.modules.identity import rbac
from app.modules.library.design_versions import SLICED_TYPES
from app.modules.printing.sent_files import is_print
from app.schemas.design_versions import (
    DesignVersionDimensionsRead,
    DesignVersionPage,
    DesignVersionParentRead,
    DesignVersionPrintsRead,
    DesignVersionRead,
)

from .access import effective_model_role

DEFAULT_PAGE = 100
MAX_PAGE = 200


def visible_model(session: Session, user: User, model_id: int) -> Model:
    """The live Model, when *user* may view it; otherwise not found."""
    model = session.get(Model, model_id)
    if model is None or model.deleted_at is not None:
        raise OperationError("model_not_found", kind=ErrorKind.NOT_FOUND)
    role = effective_model_role(session, user, model)
    if not rbac.role_allows(role, CollectionRole.VIEW):
        raise OperationError("model_not_found", kind=ErrorKind.NOT_FOUND)
    return model


def history(
    session: Session,
    model: Model,
    *,
    limit: int = DEFAULT_PAGE,
    before: int | None = None,
) -> DesignVersionPage:
    """One page of versions with numbers below ``before``, newest first."""
    assert model.id is not None
    query = select(DesignVersion).where(DesignVersion.model_id == model.id)
    if before is not None:
        query = query.where(DesignVersion.number < before)
    versions = list(
        session.exec(
            query.order_by(col(DesignVersion.number).desc()).limit(limit + 1)
        ).all()
    )
    more = len(versions) > limit
    versions = versions[:limit]
    total = session.exec(
        select(func.count())
        .select_from(DesignVersion)
        .where(DesignVersion.model_id == model.id)
    ).one()
    return DesignVersionPage(
        model_id=model.id,
        active_design_version_id=model.active_design_version_id,
        total=total,
        items=reads(session, model, versions),
        next_before=versions[-1].number if more and versions else None,
    )


def version_read(session: Session, model: Model, version_id: int) -> DesignVersionRead:
    version = session.get(DesignVersion, version_id)
    if version is None or version.model_id != model.id:
        raise OperationError("design_version_not_found", kind=ErrorKind.NOT_FOUND)
    return reads(session, model, [version])[0]


def reads(
    session: Session, model: Model, versions: list[DesignVersion]
) -> list[DesignVersionRead]:
    ids = [version.id for version in versions if version.id is not None]
    if not ids:
        return []
    parents = _parents(session, ids)
    files = _file_facts(session, ids)
    prints = _print_facts(session, ids)
    authors = _authors(session, versions)
    out: list[DesignVersionRead] = []
    for version in versions:
        assert version.id is not None
        facts = files.get(version.id, _FileFacts())
        out.append(
            DesignVersionRead(
                id=version.id,
                model_id=version.model_id,
                number=version.number,
                label=version.label,
                notes=version.notes,
                origin=version.origin,
                created_at=version.created_at,
                created_by=version.created_by,
                created_by_name=authors.get(version.created_by or 0),
                archived_at=version.archived_at,
                is_active=version.id == model.active_design_version_id,
                parents=parents.get(version.id, []),
                file_count=facts.file_count,
                gcode_count=facts.gcode_count,
                primary_file_id=facts.primary_file_id,
                recommended_file_id=facts.recommended_file_id,
                prints=prints.get(version.id, DesignVersionPrintsRead()),
                estimated_filament_g=facts.filament_g,
                estimated_time_s=facts.time_s,
                dimensions=facts.dimensions,
            )
        )
    return out


def _parents(
    session: Session, ids: list[int]
) -> dict[int, list[DesignVersionParentRead]]:
    rows = session.exec(
        select(
            DesignVersionParent.version_id,
            DesignVersionParent.parent_version_id,
            DesignVersion.number,
        )
        .join(
            DesignVersion,
            col(DesignVersion.id) == DesignVersionParent.parent_version_id,
        )
        .where(col(DesignVersionParent.version_id).in_(ids))
        .order_by(
            col(DesignVersionParent.version_id), col(DesignVersionParent.position)
        )
    ).all()
    parents: dict[int, list[DesignVersionParentRead]] = defaultdict(list)
    for version_id, parent_id, number in rows:
        parents[version_id].append(DesignVersionParentRead(id=parent_id, number=number))
    return parents


class _FileFacts:
    def __init__(self) -> None:
        self.file_count = 0
        self.gcode_count = 0
        self.primary_file_id: int | None = None
        self.recommended_file_id: int | None = None
        self.filament_g: float | None = None
        self.time_s: int | None = None
        self.dimensions: DesignVersionDimensionsRead | None = None


def _file_facts(session: Session, ids: list[int]) -> dict[int, _FileFacts]:
    rows = session.execute(
        sa_select(
            col(File.design_version_id),
            col(File.id),
            col(File.file_type),
            col(File.is_recommended),
            col(Metadata.bbox_x_mm),
            col(Metadata.bbox_y_mm),
            col(Metadata.bbox_z_mm),
            col(Metadata.filament_weight_g),
            col(Metadata.estimated_time_s),
        )
        .outerjoin(Metadata, col(Metadata.file_id) == col(File.id))
        .where(col(File.design_version_id).in_(ids), live(File))
        .order_by(col(File.design_version_id), col(File.version))
    ).all()
    facts: dict[int, _FileFacts] = defaultdict(_FileFacts)
    for version_id, file_id, file_type, recommended, x, y, z, grams, seconds in rows:
        fact = facts[version_id]
        fact.file_count += 1
        if file_type == FileType.GCODE:
            fact.gcode_count += 1
        if recommended:
            fact.recommended_file_id = file_id
            fact.filament_g = grams
            fact.time_s = seconds
        if fact.primary_file_id is None and file_type not in SLICED_TYPES:
            fact.primary_file_id = file_id
            if x is not None and y is not None and z is not None:
                fact.dimensions = DesignVersionDimensionsRead(x_mm=x, y_mm=y, z_mm=z)
    return facts


def _print_facts(
    session: Session, ids: list[int]
) -> dict[int, DesignVersionPrintsRead]:
    """Outcomes of prints that used one of the version's exact Artifacts.

    Two bounded reads: the page's Artifacts by version, then their prints by
    file. Joining the two lets SQLite start from ``print_jobs`` and walk the
    whole print history once statistics exist.
    """
    version_of = dict(
        session.exec(
            select(File.id, File.design_version_id).where(
                col(File.design_version_id).in_(ids)
            )
        ).all()
    )
    if not version_of:
        return {}
    state = print_outcome()
    totals: dict[int, DesignVersionPrintsRead] = {}
    for file_id, completed, failed, last in session.exec(
        select(
            col(PrintJob.file_id),
            func.sum(case((state == PrintJobState.COMPLETED, 1), else_=0)),
            func.sum(case((state == PrintJobState.FAILED, 1), else_=0)),
            func.max(col(PrintJob.finished_at)),
        )
        .where(col(PrintJob.file_id).in_(list(version_of)), live(PrintJob), is_print())
        .group_by(col(PrintJob.file_id))
    ).all():
        entry = totals.setdefault(version_of[file_id], DesignVersionPrintsRead())
        entry.completed += int(completed or 0)
        entry.failed += int(failed or 0)
        if last is not None and (
            entry.last_printed_at is None or last > entry.last_printed_at
        ):
            entry.last_printed_at = last
    return totals


def _authors(session: Session, versions: list[DesignVersion]) -> dict[int, str]:
    ids = {version.created_by for version in versions if version.created_by}
    if not ids:
        return {}
    return {
        user_id: username
        for user_id, username in session.exec(
            select(User.id, User.username).where(col(User.id).in_(ids))
        ).all()
        if user_id is not None
    }
