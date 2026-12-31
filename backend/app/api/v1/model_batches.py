"""Edits that act on several selected Models in one request.

`models.py` includes this router, which gives it the prefix, tags and dependencies.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header
from sqlmodel import Session

from app.core.security import (
    ApiKeyOperation,
    allow_scoped_api_key,
    require_auth,
    require_user,
)
from app.db.models import User
from app.db.session import get_session
from app.modules.library import commands as model_commands
from app.modules.library.trash_impact import dependent_sets
from app.schemas.models import (
    DependentMultipartModelRead,
    ModelBatchDelete,
    ModelBatchMove,
    ModelBatchRestore,
    ModelBatchResult,
    ModelBatchTags,
    ModelEditBatchResult,
    RevisionBatchLabels,
    RevisionBatchResult,
    TrashImpactRead,
    TrashImpactRequest,
)

router = APIRouter()


@router.post(
    "/batch/move",
    response_model=ModelEditBatchResult,
    dependencies=[Depends(require_auth)],
    summary="Move several models to a collection",
    description=(
        "Moves the given models into one destination collection. The destination "
        "is resolved once: an empty path means root (superuser only) and a missing "
        "path is created (superuser only). Every model is preflighted for existence "
        "and edit access; preflight failure rejects the whole request without writes. "
        "Conditional version conflicts skip only stale Models; succeeded_versions "
        "records the exact versions acknowledged by this transaction."
    ),
)
@allow_scoped_api_key(ApiKeyOperation.EDIT)
def batch_move_models(
    payload: ModelBatchMove,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
    edit_contract: str | None = Header(
        default=None, alias="X-PrintStash-Edit-Contract"
    ),
) -> ModelEditBatchResult:
    return model_commands.batch_move_models(
        payload=payload,
        current_user=current_user,
        session=session,
        edit_contract=edit_contract,
    )


@router.post(
    "/batch/tags",
    response_model=ModelEditBatchResult,
    dependencies=[Depends(require_auth)],
    summary="Add and/or remove tags on several models",
    description=(
        "Additive tag editing across a selection: tags in `add` are created if "
        "missing and appended (idempotent); tags in `remove` are detached if "
        "present. Each model keeps its other tags. Every model is preflighted; any "
        "missing or non-editable model rejects the whole request without writes. "
        "Conditional version conflicts skip only stale Models; succeeded_versions "
        "records the exact versions acknowledged by this transaction."
    ),
)
@allow_scoped_api_key(ApiKeyOperation.EDIT)
def batch_tag_models(
    payload: ModelBatchTags,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
    edit_contract: str | None = Header(
        default=None, alias="X-PrintStash-Edit-Contract"
    ),
) -> ModelEditBatchResult:
    return model_commands.batch_tag_models(
        payload=payload,
        current_user=current_user,
        session=session,
        edit_contract=edit_contract,
    )


@router.patch(
    "/batch/revision-labels",
    response_model=RevisionBatchResult,
    dependencies=[Depends(require_auth)],
    summary="Set the label on several G-code revisions",
)
def batch_set_revision_labels(
    payload: RevisionBatchLabels,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> RevisionBatchResult:
    return model_commands.batch_set_revision_labels(
        payload=payload, current_user=current_user, session=session
    )


@router.post(
    "/batch/trash-impact",
    response_model=TrashImpactRead,
    dependencies=[Depends(require_auth)],
    summary="Name the Multipart Models that trashing Models or files affects",
    description=(
        "Reads which Multipart Models would lose a choice, and how many of their "
        "parts stay usable. Only what the caller can see is named. Nothing changes."
    ),
)
def read_trash_impact(
    payload: TrashImpactRequest,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> TrashImpactRead:
    return TrashImpactRead(
        multipart_models=[
            DependentMultipartModelRead.model_validate(dependent)
            for dependent in dependent_sets(
                session,
                current_user,
                model_ids=payload.model_ids,
                source_file_ids=payload.source_file_ids,
            )
        ]
    )


@router.post(
    "/batch/delete",
    response_model=ModelBatchResult,
    dependencies=[Depends(require_auth)],
    summary="Soft-delete several models",
    description=(
        "Moves the given models to the trash. Every model is preflighted; any missing "
        "or non-editable model rejects the whole request without writes."
    ),
)
def batch_delete_models(
    payload: ModelBatchDelete,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> ModelBatchResult:
    return model_commands.batch_delete_models(
        payload=payload, current_user=current_user, session=session
    )


@router.post(
    "/batch/restore",
    response_model=ModelBatchResult,
    dependencies=[Depends(require_auth)],
    summary="Restore several models from the trash",
    description=(
        "Restores each given model under the rules of a single restore. A model that "
        "is missing, held by a purge or bound for a collection the caller may not edit "
        "is reported in `failed`, and the others are still restored. A model that is "
        "already live counts as restored and is left unchanged, so the request can be "
        "repeated."
    ),
)
def batch_restore_models(
    payload: ModelBatchRestore,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> ModelBatchResult:
    return model_commands.batch_restore_models(
        payload=payload, current_user=current_user, session=session
    )
