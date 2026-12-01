"""External library (NAS folder mirroring) management — superuser only.

Source operations are gated by the ``external_libraries_enabled`` opt-in switch; when
it is off source operations respond 404 ``feature_disabled``. Mount discovery
is an authenticated read available before opting in.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

from croniter import croniter
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func
from sqlmodel import Session, col, select

import app.modules.sources.root_binding as source_root_binding
from app.api.edit_preconditions import edit_precondition
from app.core.config import settings
from app.core.http import get_or_404
from app.core.security import allow_mcp_administration, require_superuser
from app.core.time import utcnow
from app.db.models import (
    Collection,
    ExternalLibrary,
    ExternalLibraryCheckpoint,
    ExternalLibraryCollectionMode,
    ExternalLibraryTombstone,
    ExternalLibraryWatchMode,
    File,
    JobKind,
    LibrarySourceKind,
    StorageConnection,
    StorageConnectionPurpose,
    User,
)
from app.db.scopes import live
from app.db.session import get_session
from app.modules.administration import runtime_config
from app.modules.sources import edits as source_edits
from app.modules.sources import external_library
from app.modules.storage.filesystem import detect_fs_kind
from app.modules.storage.storage_paths import (
    StoragePathOverlapError,
    sqlite_database_path,
    validate_file_outside_roots,
    validate_path_outside_roots,
)
from app.modules.work import ActiveJobExists, nudge
from app.modules.work import service as work_service
from app.schemas.editing import EditingBase, EditPrecondition
from app.schemas.jobs import JobAccepted

router = APIRouter(prefix="/libraries", tags=["external-libraries"])


def require_feature(session: Session = Depends(get_session)) -> None:
    """Block access unless NAS mirroring is enabled."""
    if not runtime_config.external_libraries_enabled(session):
        raise HTTPException(status_code=404, detail="feature_disabled")


class LibraryRead(EditingBase):
    id: int
    name: str
    root_path: str
    source_kind: LibrarySourceKind
    connection_id: Optional[int]
    source_prefix: str
    writeback_enabled: bool
    enabled: bool
    scan_interval_minutes: int
    scan_schedule: str
    watch_mode: ExternalLibraryWatchMode
    fs_kind: Optional[str]
    watch_active: bool
    binding_state: str
    binding_reason: Optional[str]
    root_enrollable: bool
    collection_mode: ExternalLibraryCollectionMode
    target_collection_id: Optional[int]
    last_scanned_at: Optional[str]
    last_scan_status: Optional[str]
    last_scan_summary: Optional[dict]


class LibraryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    root_path: str = Field(default="", max_length=1024)
    source_kind: LibrarySourceKind = LibrarySourceKind.MOUNTED
    connection_id: Optional[int] = None
    source_prefix: str = Field(default="", max_length=1024)
    enabled: bool = True
    # Empty string = manual only. Otherwise a cron expression.
    scan_schedule: str = Field(default="0 * * * *", max_length=128)
    watch_mode: ExternalLibraryWatchMode = ExternalLibraryWatchMode.AUTO
    collection_mode: ExternalLibraryCollectionMode = (
        ExternalLibraryCollectionMode.MIRROR
    )
    target_collection_id: Optional[int] = None


class LibraryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(default=None, min_length=1, max_length=128)
    root_path: Optional[str] = Field(default=None, min_length=1, max_length=1024)
    source_prefix: Optional[str] = Field(
        default=None,
        max_length=1024,
        description="Folder inside a remote source's connection; empty reads the whole root.",
    )
    enabled: Optional[bool] = None
    scan_schedule: Optional[str] = Field(default=None, max_length=128)
    watch_mode: Optional[ExternalLibraryWatchMode] = None
    collection_mode: Optional[ExternalLibraryCollectionMode] = None
    target_collection_id: Optional[int] = None


class LibraryPathScan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(default="", max_length=1024)


class LibraryRootEnrollment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_root_path: str = Field(min_length=1, max_length=1024)


class LibraryRediscover(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_key: str = Field(min_length=1, max_length=2048)


def _change_source_prefix(session: Session, lib: ExternalLibrary, value: str) -> None:
    """Point a remote source at another folder of its connection.

    Only a source that has indexed nothing may move: its catalog rows and their
    keys belong to the old folder, so moving would read as a mass removal. Such a
    source is removed (the catalog only, never the files) and added again.
    """
    if lib.source_kind == LibrarySourceKind.MOUNTED:
        raise HTTPException(status_code=400, detail="library_source_prefix_remote_only")
    prefix = value.strip().strip("/")
    if prefix and any(part in {"", ".", ".."} for part in prefix.split("/")):
        raise HTTPException(status_code=400, detail="library_source_prefix_invalid")
    if prefix == lib.source_prefix:
        return
    indexed = session.exec(
        select(func.count())
        .select_from(File)
        .where(
            File.external_library_id == lib.id,
            live(File),
            File.source_key != None,  # noqa: E711
        )
    ).one()
    if indexed:
        raise HTTPException(status_code=409, detail="library_source_prefix_has_files")
    # A cursor belongs to the folder it was issued for.
    session.execute(
        delete(ExternalLibraryCheckpoint).where(
            col(ExternalLibraryCheckpoint.library_id) == lib.id
        )
    )
    lib.source_prefix = prefix
    lib.root_path = f"source://{lib.connection_id}/{prefix}"
    lib.last_scan_status = None
    lib.last_scan_summary = None


def _validate_root_path(
    root_path: str, session: Session, *, exclude_library_id: int | None = None
) -> None:
    root = Path(root_path).expanduser().resolve(strict=False)
    if not root.exists() or not root.is_dir():
        raise HTTPException(status_code=400, detail="root_path_not_a_directory")
    if not os.access(root, os.R_OK):
        raise HTTPException(status_code=400, detail="root_path_unreadable")
    protected: dict[str, str | Path] = {
        "data_dir": settings.data_dir,
        "thumb_dir": settings.thumb_dir,
        "staging_dir": settings.staging_dir,
        "backup_dir": settings.backup_dir,
    }
    for library in session.exec(select(ExternalLibrary)).all():
        if library.id != exclude_library_id:
            protected[f"external_library_{library.id}"] = library.root_path
    try:
        validate_path_outside_roots(root, protected)
        database_path = sqlite_database_path(str(settings.db_url))
        if database_path is not None:
            validate_file_outside_roots(database_path, {"external_library": root})
        validate_file_outside_roots(
            settings.secrets_key_file, {"external_library": root}
        )
    except (OSError, RuntimeError, StoragePathOverlapError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="root_path_overlaps_managed_storage",
        ) from exc


def _validate_schedule(schedule: str) -> None:
    # Empty string is allowed and means "manual only".
    if schedule and not croniter.is_valid(schedule):
        raise HTTPException(status_code=400, detail="invalid_cron_schedule")


def _schedule_watcher_refresh(request: Request) -> None:
    """Ask the folder watcher to reconcile after a config change (best-effort).

    The watcher only exists once the app lifespan has started; guard for setups
    (e.g. tests) where it isn't attached.
    """
    watcher = getattr(request.app.state, "library_watcher", None)
    if watcher is not None:
        watcher.request_refresh()


def _to_read(lib: ExternalLibrary) -> LibraryRead:
    summary = None
    if lib.last_scan_summary:
        try:
            summary = json.loads(lib.last_scan_summary)
        except ValueError, TypeError:
            summary = None
    if lib.source_kind == LibrarySourceKind.MOUNTED:
        binding_state, binding_reason = source_root_binding.root_binding_state(lib)
    else:
        binding_state = "bound" if lib.connection_id is not None else "missing"
        binding_reason = None if lib.connection_id is not None else "connection_missing"
    watch_active = (
        binding_state == "bound"
        and lib.fs_kind is not None
        and external_library.should_watch(
            lib,
            lib.fs_kind,  # type: ignore[arg-type]
        )
    )
    return LibraryRead(
        **source_edits.source_base(lib).model_dump(),
        id=lib.id,  # type: ignore[arg-type]
        name=lib.name,
        root_path=lib.root_path,
        source_kind=lib.source_kind,
        connection_id=lib.connection_id,
        source_prefix=lib.source_prefix,
        writeback_enabled=lib.writeback_enabled,
        enabled=lib.enabled,
        scan_interval_minutes=lib.scan_interval_minutes,
        scan_schedule=lib.scan_schedule,
        watch_mode=lib.watch_mode,
        fs_kind=lib.fs_kind,
        watch_active=watch_active,
        binding_state=binding_state,
        binding_reason=binding_reason,
        root_enrollable=lib.source_kind == LibrarySourceKind.MOUNTED
        and binding_state in {"unbound", "missing"}
        and Path(lib.root_path).expanduser().resolve(strict=False).is_dir(),
        collection_mode=lib.collection_mode,
        target_collection_id=lib.target_collection_id,
        last_scanned_at=lib.last_scanned_at.isoformat()
        if lib.last_scanned_at
        else None,
        last_scan_status=lib.last_scan_status.value if lib.last_scan_status else None,
        last_scan_summary=summary,
    )


@router.get(
    "/locations", response_model=list[str], dependencies=[Depends(require_superuser)]
)
@allow_mcp_administration
def discover_locations(session: Session = Depends(get_session)) -> list[str]:
    """Show usable mounted folders before the explicit Library sources opt-in."""
    from app.modules.sources.library_locations import mounted_directories

    locations = []
    for path in mounted_directories():
        try:
            _validate_root_path(str(path), session)
        except HTTPException:
            continue
        locations.append(str(path))
    return locations


@router.get(
    "",
    dependencies=[Depends(require_superuser), Depends(require_feature)],
    summary="List external (NAS) libraries",
)
@allow_mcp_administration
def list_libraries(session: Session = Depends(get_session)) -> list[LibraryRead]:
    libs = session.exec(select(ExternalLibrary).order_by(col(ExternalLibrary.id))).all()
    return [_to_read(lib) for lib in libs]


def _require_target_collection(session: Session, collection_id: int | None) -> None:
    """Refuse a target collection that does not exist, before writing the row.

    `external_libraries.target_collection_id` is a foreign key, so an unknown id is a
    500 on a fresh installation and a dangling reference on one upgraded from an
    older release, which is missing the constraint. Neither is an answer to a bad
    request: 404 is.
    """
    if collection_id is None:
        return
    if session.get(Collection, collection_id) is None:
        raise HTTPException(status_code=404, detail="collection_not_found")


def _require_source_connection(
    session: Session, kind: LibrarySourceKind, connection_id: int | None
) -> StorageConnection:
    if connection_id is None:
        raise HTTPException(status_code=400, detail="storage_connection_required")
    connection = session.get(StorageConnection, connection_id)
    if connection is None:
        raise HTTPException(status_code=404, detail="storage_connection_not_found")
    if connection.kind != kind or not connection.enabled:
        raise HTTPException(status_code=409, detail="storage_connection_incompatible")
    if not connection.purpose.allows(StorageConnectionPurpose.LIBRARY):
        raise HTTPException(status_code=409, detail="storage_connection_incompatible")
    return connection


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_superuser), Depends(require_feature)],
    summary="Create an external library",
)
@allow_mcp_administration
def create_library(
    body: LibraryCreate,
    request: Request,
    session: Session = Depends(get_session),
) -> LibraryRead:
    _validate_schedule(body.scan_schedule)
    _require_target_collection(session, body.target_collection_id)
    if body.source_kind == LibrarySourceKind.MOUNTED:
        if not body.root_path:
            raise HTTPException(status_code=400, detail="root_path_required")
        canonical_root = str(Path(body.root_path).expanduser().resolve(strict=False))
        _validate_root_path(canonical_root, session)
        connection_id = None
        source_prefix = ""
        watch_mode = body.watch_mode
    else:
        _require_source_connection(session, body.source_kind, body.connection_id)
        canonical_root = (
            f"source://{body.connection_id}/{body.source_prefix.strip('/')}"
        )
        connection_id = body.connection_id
        source_prefix = body.source_prefix.strip("/")
        watch_mode = ExternalLibraryWatchMode.OFF
    lib = ExternalLibrary(
        name=body.name.strip(),
        root_path=canonical_root,
        source_kind=body.source_kind,
        connection_id=connection_id,
        source_prefix=source_prefix,
        writeback_enabled=False,
        enabled=body.enabled,
        scan_schedule=body.scan_schedule,
        watch_mode=watch_mode,
        # Detect up front so watch_active is meaningful before the first scan.
        fs_kind=(
            detect_fs_kind(canonical_root)
            if body.source_kind == LibrarySourceKind.MOUNTED
            else "network"
        ),
        collection_mode=body.collection_mode,
        target_collection_id=body.target_collection_id,
    )
    if body.source_kind == LibrarySourceKind.MOUNTED:
        try:
            # Creation is itself an explicit enrollment: the authenticated caller
            # supplied the exact existing directory, so bind it before returning.
            source_root_binding.enroll_external_root(session, lib)
        except source_root_binding.ExternalRootBindingError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    else:
        session.add(lib)
        session.commit()
        session.refresh(lib)
    _schedule_watcher_refresh(request)
    return _to_read(lib)


@router.patch(
    "/{library_id}",
    dependencies=[Depends(require_superuser), Depends(require_feature)],
    summary="Update an external library",
)
@allow_mcp_administration
def update_library(
    library_id: int,
    body: LibraryUpdate,
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
    actor: User = Depends(require_superuser),
    precondition: EditPrecondition = Depends(edit_precondition),
) -> LibraryRead:
    lib = get_or_404(session, ExternalLibrary, library_id, "library_not_found")
    source_edits.claim_source(session, actor, lib, precondition)
    if body.root_path is not None:
        canonical_root = str(Path(body.root_path).expanduser().resolve(strict=False))
        if canonical_root != lib.root_path:
            _validate_root_path(canonical_root, session, exclude_library_id=lib.id)
            lib.root_path = canonical_root
            # A root-path change must require a fresh, explicit enrollment.
            lib.root_identity = None
            lib.fs_kind = detect_fs_kind(canonical_root)
    if body.source_prefix is not None:
        _change_source_prefix(session, lib, body.source_prefix)
    if body.name is not None:
        lib.name = body.name.strip()
    if body.enabled is not None:
        lib.enabled = body.enabled
    if body.scan_schedule is not None:
        _validate_schedule(body.scan_schedule)
        lib.scan_schedule = body.scan_schedule
    if body.watch_mode is not None:
        lib.watch_mode = body.watch_mode
    if body.collection_mode is not None:
        lib.collection_mode = body.collection_mode
    if body.target_collection_id is not None:
        _require_target_collection(session, body.target_collection_id)
        lib.target_collection_id = body.target_collection_id
    lib.updated_at = utcnow()
    session.add(lib)
    session.flush()
    session.refresh(lib)
    receipt = _to_read(lib)
    session.commit()
    response.headers["ETag"] = (
        f'"library-source-{library_id}-e{receipt.edit_epoch}-v{receipt.edit_version}"'
    )
    _schedule_watcher_refresh(request)
    return receipt


@router.post(
    "/{library_id}/root/enroll",
    dependencies=[Depends(require_superuser), Depends(require_feature)],
    summary="Explicitly enroll or re-enroll an external root",
)
def enroll_root(
    library_id: int,
    body: LibraryRootEnrollment,
    request: Request,
    session: Session = Depends(get_session),
) -> LibraryRead:
    lib = get_or_404(session, ExternalLibrary, library_id, "library_not_found")
    if lib.source_kind != LibrarySourceKind.MOUNTED:
        raise HTTPException(
            status_code=409, detail="remote_library_has_no_mounted_root"
        )
    canonical = str(Path(body.confirm_root_path).expanduser().resolve(strict=False))
    if canonical != lib.root_path:
        raise HTTPException(status_code=400, detail="root_path_confirmation_mismatch")
    try:
        source_root_binding.enroll_external_root(session, lib)
    except source_root_binding.ExternalRootBindingError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _schedule_watcher_refresh(request)
    return _to_read(lib)


@router.delete(
    "/{library_id}",
    dependencies=[Depends(require_superuser), Depends(require_feature)],
    summary="Remove an external library",
    description=(
        "Deletes the library and moves its indexed models/files to trash. The "
        "files on the NAS folder are never touched."
    ),
)
def delete_library(
    library_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> dict:
    lib = get_or_404(session, ExternalLibrary, library_id, "library_not_found")
    trashed = external_library.purge_library_index(session, library_id)
    session.delete(lib)
    session.commit()
    _schedule_watcher_refresh(request)
    return {"deleted": True, "files_trashed": trashed}


def _queue_scan(
    session: Session, library_id: int, *, user: User, relative_path: str | None
) -> JobAccepted:
    """Record the scan request and its queued Job; coalesce onto a live one.

    A scan already queued or running for this library is the one the caller
    gets back: a request recorded now is taken by the next scan, so nothing
    the user asked for is dropped.
    """
    external_library.request_scan(session, library_id, relative_path=relative_path)
    subject = f"library/{library_id}"
    try:
        job_id = work_service.request(
            session,
            definition=JobKind.SOURCES_SCAN,
            subject_key=subject,
            owner_user_id=user.id,
        )
        session.commit()
    except ActiveJobExists as exc:
        session.rollback()
        return JobAccepted(job_id=exc.job_id, message="library scan already queued")
    nudge(JobKind.SOURCES_SCAN)
    return JobAccepted(job_id=job_id, message="library scan queued")


@router.post(
    "/{library_id}/scan",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_feature)],
    summary="Trigger a sync scan of the library now",
    description="Runs as a background Job; poll GET /api/v1/jobs/{job_id}.",
)
@allow_mcp_administration
def scan_now(
    library_id: int,
    current_user: User = Depends(require_superuser),
    session: Session = Depends(get_session),
) -> JobAccepted:
    library = get_or_404(session, ExternalLibrary, library_id, "library_not_found")
    if library.source_kind == LibrarySourceKind.MOUNTED:
        try:
            source_root_binding.assert_root_binding(library)
        except source_root_binding.ExternalRootBindingError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _queue_scan(session, library_id, user=current_user, relative_path=None)


@router.post(
    "/{library_id}/scan-path",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_feature)],
    summary="Import one folder under a configured library root",
)
def scan_path(
    library_id: int,
    body: LibraryPathScan,
    current_user: User = Depends(require_superuser),
    session: Session = Depends(get_session),
) -> JobAccepted:
    lib = get_or_404(session, ExternalLibrary, library_id, "library_not_found")
    if lib.source_kind != LibrarySourceKind.MOUNTED:
        raise HTTPException(status_code=400, detail="remote_path_scan_unsupported")
    try:
        source_root_binding.assert_root_binding(lib)
    except source_root_binding.ExternalRootBindingError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    root = Path(lib.root_path).resolve()
    candidate = (root / body.path).resolve()
    if candidate != root and root not in candidate.parents:
        raise HTTPException(status_code=400, detail="path_outside_library_root")
    if not candidate.is_dir() or not os.access(candidate, os.R_OK):
        raise HTTPException(status_code=400, detail="path_missing_or_unreadable")
    return _queue_scan(session, library_id, user=current_user, relative_path=body.path)


@router.post(
    "/{library_id}/rediscover",
    dependencies=[Depends(require_superuser), Depends(require_feature)],
    summary="Allow one intentionally removed source key to be indexed again",
)
def rediscover_source(
    library_id: int,
    body: LibraryRediscover,
    session: Session = Depends(get_session),
) -> dict[str, bool]:
    get_or_404(session, ExternalLibrary, library_id, "library_not_found")
    row = session.exec(
        select(ExternalLibraryTombstone).where(
            ExternalLibraryTombstone.library_id == library_id,
            ExternalLibraryTombstone.source_key == body.source_key.strip("/"),
            ExternalLibraryTombstone.cleared_at == None,  # noqa: E711
        )
    ).first()
    if row is None:
        return {"cleared": False}
    row.cleared_at = utcnow()
    session.add(row)
    session.commit()
    return {"cleared": True}
