from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from printstash_core.library import RevisionError
from pydantic import BaseModel, Field
from sqlalchemy.orm import undefer
from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.security import require_superuser
from app.core.time import utcnow
from app.db.models import (
    AuditLog,
    Collection,
    Document,
    File,
    FileType,
    GcItem,
    GcRun,
    Model,
    Printer,
    PrinterProfile,
    PrintJob,
    Tag,
    User,
)
from app.db.scopes import live
from app.db.session import get_session
from app.db.stored_ids import stored_id
from app.modules.backups import gc_planner
from app.modules.identity import rbac, user_access
from app.modules.identity.admission import serialize_account_changes
from app.modules.identity.auth import (
    get_user_by_username,
    hash_password,
    invalidate_user_sessions,
)
from app.modules.library import collection_tree, revisions
from app.modules.library.print_purge import hard_delete_print_job
from app.modules.library.trash import (
    PurgeConflictError,
    StockPurgeConflictError,
    StorageRiskConfirmationRequired,
    guard_print_history_removal,
    hard_delete_collection,
    hard_delete_document,
    hard_delete_file,
    hard_delete_model,
    restore_collection,
)
from app.modules.library.trash import restore_resource as trash_restore_resource
from app.modules.printing import dispatch_leases
from app.modules.storage.storage_deletion import process_storage_delete_intents
from app.modules.storage.storage_ownership import UnsafeStorageDeleteError
from app.schemas.auth import (
    UserAccessOverview,
    UserCreate,
    UserPasswordUpdate,
    UserPrinterAccess,
    UserRead,
    UserUpdate,
)
from app.schemas.models import CollectionGrantCreate, CollectionGrantPage

router = APIRouter(
    prefix="/admin", tags=["admin"], dependencies=[Depends(require_superuser)]
)


class GcApprovalRequest(BaseModel):
    digest: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")


_RESOURCE_MODEL = {
    "models": Model,
    "files": File,
    "printers": Printer,
    "printer_profiles": PrinterProfile,
    "print_jobs": PrintJob,
    "users": User,
    "tags": Tag,
    "collections": Collection,
    "documents": Document,
}


@router.get("/users", response_model=list[UserRead])
def list_users(session: Session = Depends(get_session)) -> list[UserRead]:
    rows = session.exec(
        select(User)
        .options(undefer(User.avatar_version))
        .where(live(User))
        .order_by(User.username)
    ).all()
    return [UserRead.model_validate(row) for row in rows]


def _live_user(session: Session, user_id: int) -> User:
    user = session.get(User, user_id)
    if user is None or user.deleted_at is not None:
        raise HTTPException(status_code=404, detail="user_not_found")
    return user


@router.get("/user-access", summary="Count what each account was given")
def read_user_access(session: Session = Depends(get_session)) -> UserAccessOverview:
    return user_access.overview(session)


@router.get(
    "/users/{user_id}/collections",
    summary="List the collections shared with one account",
)
def list_user_collections(
    user_id: int,
    cursor: str | None = Query(default=None, max_length=2048),
    limit: int = Query(default=100, ge=1, le=collection_tree.CHILDREN_LIMIT_MAX),
    current_user: User = Depends(require_superuser),
    session: Session = Depends(get_session),
) -> CollectionGrantPage:
    _live_user(session, user_id)
    return collection_tree.granted(
        session, current_user, user_id=user_id, cursor=cursor, limit=limit
    )


@router.post(
    "/users/{user_id}/collections",
    status_code=204,
    response_class=Response,
    summary="Share several collections with one account",
)
def grant_user_collections(
    user_id: int,
    payload: CollectionGrantCreate,
    session: Session = Depends(get_session),
) -> Response:
    _live_user(session, user_id)
    rbac.grant_collections(
        session,
        user_id,
        payload.collection_ids,
        payload.role,
        include_descendants=payload.include_descendants,
    )
    return Response(status_code=204)


@router.get(
    "/users/{user_id}/printers",
    summary="List every printer with one account's access to it",
)
def list_user_printers(
    user_id: int, session: Session = Depends(get_session)
) -> list[UserPrinterAccess]:
    _live_user(session, user_id)
    return user_access.printers(session, user_id)


def _active_superuser_count(session: Session) -> int:
    return len(
        session.exec(
            select(User).where(
                live(User),
                User.is_active == True,  # noqa: E712
                User.is_superuser == True,  # noqa: E712
            )
        ).all()
    )


def _prevent_last_superuser_lockout(
    session: Session,
    user: User,
    *,
    next_is_superuser: bool | None = None,
    next_is_active: bool | None = None,
) -> None:
    if not user.is_superuser or not user.is_active:
        return
    will_be_superuser = (
        user.is_superuser if next_is_superuser is None else next_is_superuser
    )
    will_be_active = user.is_active if next_is_active is None else next_is_active
    if will_be_superuser and will_be_active:
        return
    if _active_superuser_count(session) <= 1:
        raise HTTPException(status_code=400, detail="last_superuser_required")


@router.post("/users", response_model=UserRead, status_code=201)
def create_user(
    payload: UserCreate, session: Session = Depends(get_session)
) -> UserRead:
    username = payload.username.strip()
    if get_user_by_username(session, username) is not None:
        raise HTTPException(status_code=409, detail="user_already_exists")
    user = User(
        username=username,
        email=payload.email,
        hashed_password=hash_password(payload.password),
        is_superuser=False,
        is_active=True,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return UserRead.model_validate(user)


@router.patch("/users/{user_id}", response_model=UserRead)
def update_user(
    user_id: int,
    payload: UserUpdate,
    session: Session = Depends(get_session),
) -> UserRead:
    serialize_account_changes(session)
    user = session.get(User, user_id)
    if user is None or user.deleted_at is not None:
        raise HTTPException(status_code=404, detail="user_not_found")
    _prevent_last_superuser_lockout(
        session,
        user,
        next_is_superuser=payload.is_superuser,
        next_is_active=payload.is_active,
    )
    changes_security_context = (
        payload.is_active is not None and payload.is_active != user.is_active
    ) or (
        payload.is_superuser is not None and payload.is_superuser != user.is_superuser
    )
    if changes_security_context:
        invalidate_user_sessions(session, user)
    if "email" in payload.model_fields_set:
        user.email = payload.email
    if payload.is_superuser is not None:
        user.is_superuser = payload.is_superuser
    if payload.is_active is not None:
        user.is_active = payload.is_active
    user.updated_at = utcnow()
    session.add(user)
    session.commit()
    session.refresh(user)
    return UserRead.model_validate(user)


@router.post("/users/{user_id}/password", response_model=UserRead)
def reset_user_password(
    user_id: int,
    payload: UserPasswordUpdate,
    session: Session = Depends(get_session),
) -> UserRead:
    user = session.get(User, user_id)
    if user is None or user.deleted_at is not None:
        raise HTTPException(status_code=404, detail="user_not_found")
    invalidate_user_sessions(session, user)
    user.hashed_password = hash_password(payload.password)
    user.updated_at = utcnow()
    session.add(user)
    session.commit()
    session.refresh(user)
    return UserRead.model_validate(user)


@router.delete("/users/{user_id}", status_code=204)
def deactivate_user(
    user_id: int,
    remove: bool = Query(default=False),
    current_user: User = Depends(require_superuser),
    session: Session = Depends(get_session),
) -> Response:
    serialize_account_changes(session)
    actor_id = current_user.id
    user = session.get(User, user_id)
    if user is None or user.deleted_at is not None:
        raise HTTPException(status_code=404, detail="user_not_found")
    _prevent_last_superuser_lockout(session, user, next_is_active=False)
    if remove:
        if user_id == actor_id:
            raise HTTPException(status_code=400, detail="cannot_delete_current_user")
        user.deleted_at = utcnow()
        user.deleted_by = actor_id
    invalidate_user_sessions(session, user)
    user.is_active = False
    user.updated_at = utcnow()
    session.add(user)
    session.commit()
    return Response(status_code=204)


@router.delete(
    "/{resource}/{resource_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def admin_delete_resource(
    resource: str,
    resource_id: int,
    hard: bool = Query(default=False),
    confirm_storage_risk: bool = Query(default=False),
    current_user: User = Depends(require_superuser),
    session: Session = Depends(get_session),
) -> Response:
    model = _RESOURCE_MODEL.get(resource)
    if model is None:
        raise HTTPException(status_code=404, detail="resource_not_found")
    row = session.get(model, resource_id)
    if row is None:
        raise HTTPException(status_code=404, detail="resource_id_not_found")
    if isinstance(row, PrintJob) or (hard and isinstance(row, Printer)):
        try:
            guard_print_history_removal(session, row)
        except StockPurgeConflictError as exc:
            session.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(row, PrintJob) and not dispatch_leases.release_for_purge(
        session, col(PrintJob.id) == row.id
    ):
        session.rollback()
        raise HTTPException(status_code=409, detail="storage_cleanup_blocked")
    if hard:
        try:
            if isinstance(row, File):
                hard_delete_file(
                    session, row, confirm_storage_risk=confirm_storage_risk
                )
            elif isinstance(row, Document):
                hard_delete_document(
                    session, row, confirm_storage_risk=confirm_storage_risk
                )
            elif isinstance(row, Model):
                hard_delete_model(
                    session, row, confirm_storage_risk=confirm_storage_risk
                )
            elif isinstance(row, Collection):
                hard_delete_collection(
                    session, row, confirm_storage_risk=confirm_storage_risk
                )
            elif isinstance(row, PrintJob):
                hard_delete_print_job(
                    session, row, confirm_storage_risk=confirm_storage_risk
                )
            else:
                session.delete(row)
        except StockPurgeConflictError as exc:
            session.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except StorageRiskConfirmationRequired as exc:
            session.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=exc.detail
            ) from exc
        except PurgeConflictError as exc:
            session.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=str(exc)
            ) from exc
        except UnsafeStorageDeleteError as exc:
            session.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="storage_ownership_unverified",
            ) from exc
    elif isinstance(row, File) and row.file_type == FileType.GCODE:
        try:
            revisions.trash_revision_from_admin(
                session, current_user, row.model_id, resource_id
            )
        except RevisionError as exc:
            code = 403 if exc.code == "collection_permission_denied" else 404
            raise HTTPException(status_code=code, detail=exc.code) from exc
        return Response(status_code=204)
    else:
        row.deleted_at = utcnow()
        session.add(row)
    session.commit()
    if hard:
        process_storage_delete_intents()
    return Response(status_code=204)


@router.post("/{resource}/{resource_id}/restore")
def restore_resource(
    resource: str,
    resource_id: int,
    session: Session = Depends(get_session),
) -> dict[str, bool]:
    model = _RESOURCE_MODEL.get(resource)
    if model is None:
        raise HTTPException(status_code=404, detail="resource_not_found")
    row = session.get(model, resource_id)
    if row is None:
        raise HTTPException(status_code=404, detail="resource_id_not_found")
    try:
        if isinstance(row, Collection):
            if row.deleted_at is not None:
                restore_collection(session, row)
                session.commit()
        else:
            trash_restore_resource(session, row)
    except PurgeConflictError as exc:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    return {"restored": True}


@router.get("/audit")
def list_audit(
    resource: str | None = None,
    resource_id: int | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
) -> list[dict]:
    stmt = (
        select(AuditLog)
        .order_by(col(AuditLog.created_at).desc(), col(AuditLog.id).desc())
        .offset(offset)
        .limit(limit)
    )
    if resource:
        stmt = stmt.where(AuditLog.resource_type == resource)
    if resource_id is not None:
        stmt = stmt.where(AuditLog.resource_id == resource_id)
    rows = session.exec(stmt).all()
    return [r.model_dump() for r in rows]


def _gc_read(session: Session, run: GcRun) -> dict:
    items = session.exec(
        select(GcItem).where(GcItem.run_id == run.id).order_by(col(GcItem.id).asc())
    ).all()
    body = run.model_dump(mode="json")
    body["items"] = [item.model_dump(mode="json") for item in items]
    return body


def _gc_error(exc: gc_planner.GcSafetyError) -> HTTPException:
    code = str(exc)
    return HTTPException(
        status_code=404 if code == "gc_plan_not_found" else status.HTTP_409_CONFLICT,
        detail=code,
    )


@router.post("/gc")
def run_gc(
    session: Session = Depends(get_session),
    admin: User = Depends(require_superuser),
) -> dict:
    """Create a non-destructive GC preview; approval is a separate request."""
    try:
        run = gc_planner.create_plan(
            session,
            retention_days=int(settings.trash_retention_days),
            requested_by=admin.id,
        )
    except gc_planner.GcSafetyError as exc:
        raise _gc_error(exc) from exc
    body = _gc_read(session, run)
    # Preserve the old observability fields while making their zero value
    # explicit: this endpoint no longer crosses the destructive boundary.
    body.update({"rows": 0, "orphan_blobs": 0})
    return body


@router.get("/gc")
def read_active_gc_plan(session: Session = Depends(get_session)) -> dict | None:
    """Return the durable active plan so UI reloads cannot lose the interlock."""
    run = session.exec(
        select(GcRun).where(GcRun.active_slot == 1).order_by(col(GcRun.id).desc())
    ).first()
    return None if run is None else _gc_read(session, run)


@router.get("/gc/{run_id}")
def read_gc_plan(run_id: int, session: Session = Depends(get_session)) -> dict:
    run = session.get(GcRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="gc_plan_not_found")
    return _gc_read(session, run)


@router.post("/gc/{run_id}/approve")
def approve_gc_plan(
    run_id: int,
    request: GcApprovalRequest,
    session: Session = Depends(get_session),
    admin: User = Depends(require_superuser),
) -> dict:
    try:
        run = gc_planner.approve_plan(session, run_id, request.digest, stored_id(admin))
    except gc_planner.GcSafetyError as exc:
        raise _gc_error(exc) from exc
    return _gc_read(session, run)


@router.post("/gc/{run_id}/abort")
def abort_gc_plan(run_id: int, session: Session = Depends(get_session)) -> dict:
    try:
        run = gc_planner.abort_plan(session, run_id)
    except gc_planner.GcSafetyError as exc:
        raise _gc_error(exc) from exc
    return _gc_read(session, run)


@router.post("/gc/{run_id}/finalize")
def finalize_gc_plan(run_id: int, session: Session = Depends(get_session)) -> dict:
    try:
        run = gc_planner.finalize_plan(session, run_id)
    except gc_planner.GcSafetyError as exc:
        raise _gc_error(exc) from exc
    return _gc_read(session, run)
