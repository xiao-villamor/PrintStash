"""Design Versions of a Model: history, activation, edits and removal.

New versions are created by a resumable upload with purpose
``design_version``; the preflight here answers whether the geometry would be
accepted before any byte is sent.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlmodel import Session

from app.core.security import (
    ApiKeyOperation,
    allow_scoped_api_key,
    require_auth,
    require_user,
)
from app.db.models import CollectionRole, User
from app.db.session import get_session
from app.modules.identity import rbac
from app.modules.library import design_versions
from app.modules.library.model_views import design_history
from app.modules.library.trash import (
    PurgeConflictError,
    StorageRiskConfirmationRequired,
)
from app.modules.storage.storage_deletion import finish_scoped_storage_deletions
from app.modules.storage.storage_ownership import UnsafeStorageDeleteError
from app.schemas.design_versions import (
    DesignVersionActivate,
    DesignVersionPage,
    DesignVersionPreflight,
    DesignVersionPreflightRead,
    DesignVersionRead,
    DesignVersionUpdate,
)

router = APIRouter(prefix="/models/{model_id}/design-versions", tags=["models"])


@router.get(
    "",
    response_model=DesignVersionPage,
    summary="List a model's Design Versions, newest first",
)
@allow_scoped_api_key(ApiKeyOperation.READ)
def list_design_versions(
    model_id: int,
    limit: int = Query(design_history.DEFAULT_PAGE, ge=1, le=design_history.MAX_PAGE),
    before: int | None = Query(
        None, ge=2, description="Continue with version numbers below this one"
    ),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> DesignVersionPage:
    model = design_history.visible_model(session, current_user, model_id)
    return design_history.history(session, model, limit=limit, before=before)


@router.get(
    "/{version_id}",
    response_model=DesignVersionRead,
    summary="Read one Design Version",
)
@allow_scoped_api_key(ApiKeyOperation.READ)
def get_design_version(
    model_id: int,
    version_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> DesignVersionRead:
    model = design_history.visible_model(session, current_user, model_id)
    return design_history.version_read(session, model, version_id)


@router.post(
    "/{version_id}/activate",
    response_model=DesignVersionPage,
    dependencies=[Depends(require_auth)],
    summary="Make a Design Version the one the library shows",
    description=(
        "Only this request changes the active version. Uploading a version or "
        "printing one never does. Fails with 409 when the active version is no "
        "longer the expected one."
    ),
)
def activate_design_version(
    model_id: int,
    version_id: int,
    payload: DesignVersionActivate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> DesignVersionPage:
    model = design_versions.activate(
        session,
        current_user,
        model_id,
        version_id,
        expected_active_version_id=payload.expected_active_version_id,
    )
    return design_history.history(session, model)


@router.patch(
    "/{version_id}",
    response_model=DesignVersionRead,
    dependencies=[Depends(require_auth)],
    summary="Edit a Design Version's label or notes, or archive it",
)
def update_design_version(
    model_id: int,
    version_id: int,
    payload: DesignVersionUpdate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> DesignVersionRead:
    design_versions.update_version(
        session,
        current_user,
        model_id,
        version_id,
        fields=set(payload.model_fields_set),
        label=payload.label,
        notes=payload.notes,
        archived=payload.archived,
    )
    model = design_history.visible_model(session, current_user, model_id)
    return design_history.version_read(session, model, version_id)


@router.delete(
    "/{version_id}",
    status_code=204,
    response_class=Response,
    dependencies=[Depends(require_auth)],
    summary="Remove a Design Version nothing depends on",
    description=(
        "Takes back a mistaken version and releases its geometry, so the same "
        "file can become a version of another Model. Refused with 409 for the "
        "active version, a version others are based on, and a version with "
        "Revisions, prints or a share link. Its number is never reused."
    ),
)
def remove_design_version(
    model_id: int,
    version_id: int,
    confirm_storage_risk: bool = Query(False),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> Response:
    try:
        intent_ids = design_versions.remove_version(
            session,
            current_user,
            model_id,
            version_id,
            confirm_storage_risk=confirm_storage_risk,
        )
    except StorageRiskConfirmationRequired as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=exc.detail) from exc
    except PurgeConflictError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except UnsafeStorageDeleteError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="storage_ownership_unverified"
        ) from exc
    finish_scoped_storage_deletions(intent_ids)
    return Response(status_code=204)


@router.post(
    "/preflight",
    response_model=DesignVersionPreflightRead,
    dependencies=[Depends(require_auth)],
    summary="Check geometry and parents before uploading a new Design Version",
)
def preflight_design_version(
    model_id: int,
    payload: DesignVersionPreflight,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> DesignVersionPreflightRead:
    return design_versions.preflight(
        session,
        current_user,
        model_id,
        sha256=payload.sha256.lower(),
        parent_ids=tuple(payload.parent_version_ids),
        can_view=lambda collection_id: rbac.role_allows(
            rbac.effective_collection_role(session, current_user, collection_id),
            CollectionRole.VIEW,
        ),
    )
