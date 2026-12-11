"""Identity and access for editable projects saved under an original 3MF."""

from hashlib import sha256
from uuid import UUID

from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import CollectionRole, File, FileType, Model, ProjectVersion, User
from app.db.scopes import live
from app.modules.identity import rbac


def require_source(
    session: Session, source_id: int, actor: User, minimum: CollectionRole
) -> Model:
    row = session.exec(
        select(File, Model)
        .join(Model, col(Model.id) == col(File.model_id))
        .where(File.id == source_id, live(File), live(Model))
    ).one_or_none()
    if row is None:
        raise OperationError("project_source_not_found", kind=ErrorKind.NOT_FOUND)
    artifact, model = row
    rbac.require_model_collection_role(session, actor, model.collection_id, minimum)
    # External libraries supply read-only source bytes; saved versions are
    # always published into the Vault by the project ingestion path.
    if (
        artifact.file_type != FileType.THREE_MF
        or session.get(ProjectVersion, source_id) is not None
    ):
        raise OperationError("project_source_not_found", kind=ErrorKind.NOT_FOUND)
    return model


def operation_key(actor_id: int, source_id: int, operation_id: UUID) -> str:
    identity = f"orca-project:{actor_id}:{source_id}:{operation_id.hex}"
    return sha256(identity.encode("ascii")).hexdigest()


def verify_replay(
    session: Session, committed: File, source_id: int, sha256: str
) -> None:
    assert committed.id is not None
    lineage = session.get(ProjectVersion, committed.id)
    if lineage is None or lineage.source_id != source_id or committed.sha256 != sha256:
        raise OperationError("project_save_operation_conflict", kind=ErrorKind.CONFLICT)
