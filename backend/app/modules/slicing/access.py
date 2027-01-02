from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    SENTINEL_MODEL_HASH,
    CollectionRole,
    File,
    FileType,
    Model,
    User,
)
from app.db.scopes import live
from app.modules.identity import rbac
from app.modules.library import design_versions
from app.schemas.slicing import MAX_SOURCE_BYTES, ProjectFormat, SlicePlan

SLICING_FORMATS = (FileType.STL, FileType.THREE_MF, FileType.STEP)


def account(
    session: Session, user_id: int | None, auth_version: int, *, lock: bool = False
) -> User:
    if user_id is not None:
        user = session.get(User, user_id, populate_existing=True, with_for_update=lock)
        if user is not None and user.is_active and user.auth_version == auth_version:
            return user
    raise OperationError("slicing_stale", kind=ErrorKind.FORBIDDEN)


def model(session: Session, user: User, model_id: int) -> Model:
    current = account(session, user.id, user.auth_version)
    row = session.exec(
        select(Model)
        .where(Model.id == model_id, Model.hash != SENTINEL_MODEL_HASH, live(Model))
        .execution_options(populate_existing=True)
    ).first()
    if row is None:
        raise OperationError("model_not_found", kind=ErrorKind.NOT_FOUND)
    rbac.require_model_collection_role(
        session, current, row.collection_id, CollectionRole.EDIT
    )
    return row


def source(
    session: Session,
    user: User,
    *,
    model_id: int,
    design_version_id: int,
    source_file_id: int,
    source_sha256: str,
    project_format: ProjectFormat | None = None,
) -> File:
    model(session, user, model_id)
    row = session.exec(
        select(File)
        .where(
            File.id == source_file_id,
            File.model_id == model_id,
            File.design_version_id == design_version_id,
            File.sha256 == source_sha256,
            col(File.purge_token).is_(None),
            live(File),
        )
        .execution_options(populate_existing=True)
    ).first()
    if row is None:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    expected = FileType(project_format) if project_format else FileType.STL
    if row.file_type != expected or not 84 <= row.size_bytes <= MAX_SOURCE_BYTES:
        raise OperationError("slicing_invalid_source", kind=ErrorKind.UNPROCESSABLE)
    design_versions.revision_target(session, model_id, design_version_id)
    return row


def authorize(session: Session, user: User, plan: SlicePlan) -> File:
    from . import configuration

    artifact = source(
        session,
        user,
        model_id=plan.model_id,
        design_version_id=plan.design_version_id,
        source_file_id=plan.source_file_id,
        source_sha256=plan.source_sha256,
        project_format=plan.project.format if plan.project else None,
    )
    configuration.authorize(session, user, plan)
    return artifact
