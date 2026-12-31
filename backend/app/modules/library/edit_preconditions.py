"""Atomic metadata edit claims with an explicit additive compatibility contract.

Version comparison and advancement are one database UPDATE. The caller owns
commit/rollback so validation errors cannot leave a consumed version behind.
Database triggers additionally advance metadata versions for legacy/bulk paths.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import Enum

from sqlalchemy import tuple_, update
from sqlalchemy.orm.attributes import set_committed_value
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    Collection,
    CollectionRole,
    Document,
    LibraryRevision,
    Model,
    MultipartModel,
    User,
)
from app.db.scopes import live
from app.modules.identity import rbac
from app.modules.library import document_access
from app.schemas.editing import EditContract as EditContract
from app.schemas.editing import EditingBase
from app.schemas.editing import EditPrecondition as EditPrecondition


class EditKind(str, Enum):
    MODEL = "model"
    MULTIPART = "multipart"
    DOCUMENT = "document"
    COLLECTION = "collection"


def etag(kind: EditKind, id: int, version: int, epoch: str) -> str:
    return f'"{kind.value}-{id}-e{epoch}-v{version}"'


def expected_base(
    kind: EditKind, id: int, precondition: EditPrecondition
) -> EditingBase | None:
    """Validate headers without claiming a write, before preparing stored bytes."""
    if (
        precondition.contract is not None
        and precondition.contract != EditContract.CONDITIONAL_V1.value
    ):
        raise OperationError("edit_contract_invalid")
    if precondition.contract is not None and precondition.if_match is None:
        raise OperationError(
            "edit_precondition_required", kind=ErrorKind.PRECONDITION_REQUIRED
        )
    expected: EditingBase | None = None
    if precondition.if_match is not None:
        match = re.fullmatch(
            r'"(model|multipart|document|collection)-([1-9][0-9]*)-e([0-9a-f]{32})-v([1-9][0-9]*)"',
            precondition.if_match,
        )
        if match is None or match[1] != kind.value or int(match[2]) != id:
            raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)
        expected = EditingBase(edit_version=int(match[4]), edit_epoch=match[3])
    return expected


def claim(
    session: Session,
    actor: User,
    row: Model | MultipartModel | Document | Collection,
    precondition: EditPrecondition,
    *,
    role: CollectionRole = CollectionRole.EDIT,
) -> None:
    """Advance *row*'s version from the one the caller started from.

    *role* is what the write needs on the Collection that governs *row*, which
    for a Collection is itself.
    """
    entity = type(row)
    kind = {
        Model: EditKind.MODEL,
        MultipartModel: EditKind.MULTIPART,
        Document: EditKind.DOCUMENT,
        Collection: EditKind.COLLECTION,
    }[entity]
    if row.id is None:
        raise ValueError("edit_claim_requires_persisted_aggregate")
    expected = expected_base(kind, row.id, precondition)
    statement = update(entity).where(col(entity.id) == row.id)
    statement = statement.where(live(entity))
    if expected is not None:
        statement = statement.where(
            col(entity.edit_version) == expected.edit_version,
            select(col(LibraryRevision.epoch))
            .where(col(LibraryRevision.id) == 1)
            .scalar_subquery()
            == expected.edit_epoch,
        )
    claimed = session.execute(
        statement.values(edit_version=col(entity.edit_version) + 1)
        .returning(col(entity.edit_version))
        .execution_options(synchronize_session=False)
    ).scalar_one_or_none()
    if claimed is None:
        raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)
    _refresh_authority(session, actor)
    session.refresh(row)
    set_committed_value(row, "edit_version", claimed)
    # A concurrent move can have changed the collection between initial lookup
    # and the atomic UPDATE; authorize the row we actually locked/refreshed.
    if isinstance(row, Collection):
        collection_id = row.id
    elif isinstance(row, Document):
        collection_id = document_access.collection_id(session, row)
    else:
        collection_id = row.collection_id
    rbac.require_collection_role(session, actor, collection_id, role)


def claim_models(
    session: Session, actor: User, expected: Mapping[int, EditingBase]
) -> set[int]:
    """Advance every Model that is still at the version its editor started from.

    The rules of ``claim`` for a whole selection in one UPDATE. A Model left out
    of the returned ids is a conflict: it changed, went to the Trash or belongs to
    another database history. Losing the right to edit any claimed Model refuses
    the batch.
    """
    epoch = (
        select(col(LibraryRevision.epoch))
        .where(col(LibraryRevision.id) == 1)
        .scalar_subquery()
    )
    claimed = {
        model_id: collection_id
        for model_id, collection_id in session.execute(
            update(Model)
            .where(
                col(Model.id).in_(expected),
                live(Model),
                tuple_(col(Model.id), col(Model.edit_version), epoch).in_(
                    [
                        (model_id, base.edit_version, base.edit_epoch)
                        for model_id, base in expected.items()
                    ]
                ),
            )
            .values(edit_version=col(Model.edit_version) + 1)
            .returning(col(Model.id), col(Model.collection_id))
            .execution_options(synchronize_session=False)
        ).all()
    }
    if not claimed:
        return set()
    _refresh_authority(session, actor)
    collections = set(claimed.values())
    roles = rbac.effective_roles_for_collections(session, actor, collections)
    if not all(
        rbac.role_allows(roles[collection_id], CollectionRole.EDIT)
        for collection_id in collections
    ):
        raise OperationError("collection_permission_denied", kind=ErrorKind.FORBIDDEN)
    return set(claimed)


def _refresh_authority(session: Session, actor: User) -> None:
    """Refuse an actor whose account or session changed since authentication.

    Scalar reads bypass the identity map inside the catalog write window.
    """
    authority = session.execute(
        select(
            col(User.auth_version), col(User.is_active), col(User.is_superuser)
        ).where(col(User.id) == actor.id)
    ).one_or_none()
    if (
        authority is None
        or not authority.is_active
        or authority.auth_version != actor.auth_version
    ):
        raise OperationError("collection_permission_denied", kind=ErrorKind.FORBIDDEN)
    set_committed_value(actor, "is_superuser", authority.is_superuser)


def validate_batch(
    contract: str | None, ids: list[int], versions: dict[int, EditingBase] | None
) -> None:
    """A versioned selection supplies exactly the set of Models it will edit."""
    if contract is not None and contract != EditContract.CONDITIONAL_V1.value:
        raise OperationError("edit_contract_invalid")
    if versions is None:
        if contract is not None:
            raise OperationError(
                "edit_precondition_required", kind=ErrorKind.PRECONDITION_REQUIRED
            )
        return
    if set(versions) - set(ids):
        raise OperationError("edit_precondition_invalid")
    if set(ids) - set(versions):
        raise OperationError(
            "edit_precondition_required", kind=ErrorKind.PRECONDITION_REQUIRED
        )
