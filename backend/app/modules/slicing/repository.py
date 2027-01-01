from sqlalchemy import and_, or_, tuple_
from sqlalchemy.orm import aliased, class_mapper, defer
from sqlalchemy.orm.interfaces import LoaderOption
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import DesignVersion, File, FileType, SliceRequest, SliceStage, User
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.modules.identity import printer_rbac
from app.schemas.slicing import (
    SliceHistoryEntry,
    SliceHistoryPage,
    SlicePlan,
    SliceResult,
    SliceStatus,
    SliceSummary,
)

from . import access

ACTIVE = (
    SliceStage.QUEUED,
    SliceStage.PREPARING,
    SliceStage.SLICING,
    SliceStage.CHECKING,
)


def defer_snapshot() -> LoaderOption:
    return defer(
        class_mapper(SliceRequest)
        .get_property("effective_settings_json")
        .class_attribute
    )


def plan_of(row: SliceRequest) -> SlicePlan:
    plan = SlicePlan.model_validate_json(row.plan_json)
    if (
        row.model_id != plan.model_id
        or row.design_version_id != plan.design_version_id
        or row.source_file_id != plan.source_file_id
    ):
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    return plan


def stage_of(row: SliceRequest) -> SliceStage:
    if row.expires_at is not None and ensure_utc(row.expires_at) <= utcnow():
        return SliceStage.EXPIRED
    return row.stage


def summary(row: SliceRequest) -> SliceSummary:
    if row.source_file_id is None:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    return SliceSummary(
        id=row.id,
        model_id=row.model_id,
        design_version_id=row.design_version_id,
        source_file_id=row.source_file_id,
        stage=stage_of(row),
        created_at=ensure_utc(row.created_at),
        revision_file_id=row.revision_file_id,
        error=row.error,
        result=SliceResult.model_validate_json(row.result_json)
        if row.result_json is not None
        else None,
    )


def status(row: SliceRequest) -> SliceStatus:
    return SliceStatus(
        **summary(row).model_dump(), plan=plan_of(row), job_id=row.job_id
    )


def _revision_matches(item: SliceSummary, digest: str | None) -> bool:
    return item.revision_file_id is None or (
        item.result is not None and item.result.sha256 == digest
    )


def request(
    session: Session, slice_id: str, *, lock: bool = False
) -> SliceRequest | None:
    query = (
        select(SliceRequest)
        .options(defer_snapshot())
        .where(SliceRequest.id == slice_id)
        .execution_options(populate_existing=True)
    )
    return session.exec(query.with_for_update() if lock else query).first()


def _revision_scope(item: SliceSummary):
    return and_(
        col(File.id) == item.revision_file_id,
        col(File.model_id) == item.model_id,
        col(File.design_version_id) == item.design_version_id,
        col(File.file_type) == FileType.GCODE,
        col(File.purge_token).is_(None),
        live(File),
    )


def saved_revision(session: Session, item: SliceStatus) -> File:
    if (
        item.stage != SliceStage.SAVED
        or item.result is None
        or item.revision_file_id is None
    ):
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    file = session.exec(
        select(File)
        .where(_revision_scope(item), File.sha256 == item.result.sha256)
        .execution_options(populate_existing=True)
    ).one_or_none()
    if file is None:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    return file


def owned(
    session: Session, user: User, slice_id: str, *, lock: bool = False
) -> SliceRequest:
    row = request(session, slice_id, lock=lock)
    if row is None or row.owner_user_id != stored_id(user):
        raise OperationError("slicing_not_found", kind=ErrorKind.NOT_FOUND)
    access.authorize(session, user, plan_of(row))
    if row.revision_file_id is not None:
        item = summary(row)
        digest = session.exec(
            select(File.sha256).where(_revision_scope(item))
        ).one_or_none()
        if not _revision_matches(item, digest):
            raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    return row


def history(
    session: Session, user: User, model_id: int, limit: int, *, before: str | None
) -> SliceHistoryPage:
    access.model(session, user, model_id)
    scope = (
        SliceRequest.owner_user_id == stored_id(user),
        SliceRequest.model_id == model_id,
    )
    revision = aliased(File)
    query = (
        select(SliceRequest, File.sha256, File.file_type, revision.sha256)
        .options(defer_snapshot())
        .join(File, col(File.id) == col(SliceRequest.source_file_id))
        .join(
            DesignVersion, col(DesignVersion.id) == col(SliceRequest.design_version_id)
        )
        .outerjoin(revision, col(revision.id) == col(SliceRequest.revision_file_id))
        .where(
            *scope,
            File.model_id == model_id,
            col(File.design_version_id) == col(SliceRequest.design_version_id),
            col(File.file_type).in_(access.SLICING_FORMATS),
            col(File.purge_token).is_(None),
            live(File),
            col(DesignVersion.archived_at).is_(None),
            or_(
                col(SliceRequest.revision_file_id).is_(None),
                and_(
                    col(revision.model_id) == model_id,
                    col(revision.design_version_id)
                    == col(SliceRequest.design_version_id),
                    col(revision.file_type) == FileType.GCODE,
                    col(revision.purge_token).is_(None),
                    live(revision),
                ),
            ),
        )
        .order_by(col(SliceRequest.created_at).desc(), col(SliceRequest.id).desc())
        .limit(limit + 1)
        .execution_options(populate_existing=True)
    )
    if before is not None:
        created_at = session.exec(
            select(SliceRequest.created_at).where(*scope, SliceRequest.id == before)
        ).one_or_none()
        if created_at is None:
            raise OperationError("slicing_not_found", kind=ErrorKind.NOT_FOUND)
        query = query.where(
            tuple_(col(SliceRequest.created_at), col(SliceRequest.id))
            < (created_at, before)
        )
    rows = session.exec(query).all()
    next_cursor = rows[limit - 1][0].id if len(rows) > limit else None
    candidates = [
        (summary(row), plan_of(row), source_sha, source_type, revision_sha)
        for row, source_sha, source_type, revision_sha in rows[:limit]
    ]
    printers = (
        printer_rbac.accessible_printer_ids(session, user)
        if any(
            plan.configuration.printer_id is not None for _, plan, _, _, _ in candidates
        )
        else set()
    )
    items = tuple(
        SliceHistoryEntry(
            **item.model_dump(),
            material=plan.profile.material,
            settings=plan.configuration.settings,
            plate_number=plan.configuration.plate_number,
            plate_count=1 + len(plan.configuration.other_plates),
        )
        for item, plan, source_sha, source_type, revision_sha in candidates
        if plan.source_sha256 == source_sha
        and source_type
        == (FileType(plan.project.format) if plan.project else FileType.STL)
        and _revision_matches(item, revision_sha)
        and (
            plan.configuration.printer_id is None
            or plan.configuration.printer_id in printers
        )
    )
    return SliceHistoryPage(items=items, next_cursor=next_cursor)
