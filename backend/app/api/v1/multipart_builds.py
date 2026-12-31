"""Manufacturing history and explicit physical results for multipart compositions."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlmodel import Session, col, select

from app.core.security import (
    get_token_payload,
    is_library_credential,
    require_auth,
    require_user,
)
from app.db.models import CollectionRole, MultipartBuild, User
from app.db.session import get_session
from app.modules.identity import rbac
from app.modules.printing import fleet
from app.modules.printing import multipart_builds as builds
from app.modules.printing.dispatch_wake import wake_dispatch
from app.schemas.multipart_builds import (
    BuildArchive,
    BuildConfirm,
    BuildCreate,
    BuildDuplicate,
    BuildPlanWrite,
    BuildQueue,
    BuildRead,
    BuildSelection,
)

router = APIRouter(prefix="/multipart-builds", tags=["multipart-builds"])


@router.get("", response_model=list[BuildRead])
def list_builds(
    archived: bool = False,
    include_archived: Annotated[
        bool, Query(description="List archived builds together with the active ones.")
    ] = False,
    multipart_model_id: int | None = None,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    query = select(MultipartBuild)
    if not include_archived:
        query = query.where(
            col(MultipartBuild.archived_at).is_not(None)
            if archived
            else col(MultipartBuild.archived_at).is_(None)
        )
    if multipart_model_id is not None:
        query = query.where(MultipartBuild.multipart_model_id == multipart_model_id)
    if not user.is_superuser:
        query = query.where(
            col(MultipartBuild.collection_id).in_(
                rbac.accessible_collection_ids_stmt(session, user)
            )
        )
    rows = session.exec(
        query.order_by(
            col(MultipartBuild.created_at).desc(), col(MultipartBuild.id).desc()
        )
        .offset(offset)
        .limit(limit)
    ).all()
    return builds.read_all(session, user, rows)


@router.post(
    "", response_model=BuildRead, status_code=201, dependencies=[Depends(require_auth)]
)
def create_build(
    payload: BuildCreate,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    return builds.read(session, user, builds.create(session, user, payload))


@router.get("/{build_id}", response_model=BuildRead)
def get_build(
    build_id: int,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    return builds.read(session, user, builds.require(session, user, build_id))


@router.patch(
    "/{build_id}/parts/{part_id}",
    response_model=BuildRead,
    dependencies=[Depends(require_auth)],
)
def select_revision(
    build_id: int,
    part_id: int,
    payload: BuildSelection,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    build = builds.require(session, user, build_id, CollectionRole.EDIT)
    return builds.read(
        session, user, builds.select_revision(session, user, build, part_id, payload)
    )


@router.put(
    "/{build_id}/parts/{part_id}/plan",
    response_model=BuildRead,
    dependencies=[Depends(require_auth)],
    summary="Save how a part's missing pieces will be printed",
)
def save_part_plan(
    build_id: int,
    part_id: int,
    payload: BuildPlanWrite,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    build = builds.require(session, user, build_id, CollectionRole.EDIT)
    return builds.read(
        session, user, builds.save_plan(session, user, build, part_id, payload)
    )


@router.post(
    "/{build_id}/parts/{part_id}/queue",
    response_model=BuildRead,
    status_code=201,
    dependencies=[Depends(require_auth)],
)
async def enqueue_part(
    request: Request,
    build_id: int,
    part_id: int,
    payload: BuildQueue,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
    authorization: dict | None = Depends(get_token_payload),
):
    build = builds.require(session, user, build_id, CollectionRole.EDIT)
    if payload.routing.spool_selection_target is not None and is_library_credential(
        authorization
    ):
        payload = payload.model_copy(
            update={
                "routing": payload.routing.model_copy(
                    update={"spool_selection_target": None}
                )
            }
        )
    try:
        stock = await builds.observe_enqueue_stock(
            session, user, build, part_id, payload
        )
        plate = (
            await builds.read_enqueue_plate(session, user, build, part_id, payload)
            if stock is None
            else None
        )
        jobs = builds.enqueue(
            session,
            user,
            build,
            part_id,
            payload,
            stock=stock,
            capabilities=request.app.state.printer_provider_registry.capabilities,
            plate=plate,
        )
    except fleet.FleetError as exc:
        raise HTTPException(
            409 if exc.code == "material_mismatch_confirmation_required" else 400,
            exc.code,
        ) from exc
    if jobs:
        wake_dispatch()
    return builds.read(session, user, build)


@router.post(
    "/{build_id}/attempts/{attempt_id}/confirm",
    response_model=BuildRead,
    dependencies=[Depends(require_auth)],
)
def confirm_result(
    build_id: int,
    attempt_id: int,
    payload: BuildConfirm,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    build = builds.require(session, user, build_id, CollectionRole.EDIT)
    return builds.read(
        session, user, builds.confirm(session, user, build, attempt_id, payload)
    )


@router.post(
    "/{build_id}/duplicate",
    response_model=BuildRead,
    status_code=201,
    dependencies=[Depends(require_auth)],
)
def duplicate_build(
    build_id: int,
    payload: BuildDuplicate,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    build = builds.require(session, user, build_id, CollectionRole.EDIT)
    return builds.read(
        session, user, builds.duplicate(session, user, build, payload.name)
    )


@router.patch(
    "/{build_id}/archive",
    response_model=BuildRead,
    dependencies=[Depends(require_auth)],
)
def archive_build(
    build_id: int,
    payload: BuildArchive,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    build = builds.require(session, user, build_id, CollectionRole.EDIT)
    return builds.read(
        session, user, builds.archive(session, build, payload.version, payload.archived)
    )
