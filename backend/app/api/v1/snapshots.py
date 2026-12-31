"""Administrator access to encrypted recovery points and leased exports."""

from collections.abc import Generator
from contextlib import contextmanager
from secrets import token_urlsafe
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import FileResponse
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from app.api.restore import restore_request
from app.core.security import require_superuser
from app.db.models import JobKind, User
from app.db.models.rustic import SnapshotAction
from app.db.session import get_session
from app.modules.backups.rustic import commands, queries, recovery
from app.modules.backups.rustic.cli import RusticError
from app.modules.work import ActiveJobExists, nudge
from app.modules.work import service as work_service
from app.schemas.jobs import JobAccepted
from app.schemas.snapshots import (
    Enrollment,
    Overview,
    PreparedExport,
    RepositoryUpdate,
    RepositoryView,
    RestoreConfirmation,
    RetentionRequest,
    SnapshotPage,
    SnapshotRequest,
    Unlock,
)

router = APIRouter(
    prefix="/snapshots", tags=["snapshots"], dependencies=[Depends(require_superuser)]
)


@contextmanager
def _errors() -> Generator[None]:
    try:
        yield
    except RusticError as exc:
        status = {"rustic_export_not_found": 404, "rustic_export_expired": 410}.get(
            exc.code, 409
        )
        raise HTTPException(status, detail=exc.code) from exc
    except ActiveJobExists as exc:
        raise HTTPException(409, detail="rustic_busy") from exc
    except IntegrityError as exc:
        raise HTTPException(409, detail="rustic_repository_conflict") from exc


def _accept(session: Session, key: str) -> JobAccepted:
    session.commit()
    work_service.dispatch(key, JobKind.BACKUPS_SNAPSHOT)
    return JobAccepted(job_id=key)


@router.get("")
def overview(session: Session = Depends(get_session)) -> Overview:
    return queries.overview(session)


@router.post("/password")
def generate_password(response: Response) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    return {"password": token_urlsafe(32)}


@router.post("/repositories", status_code=202)
def enroll(
    body: Enrollment,
    session: Session = Depends(get_session),
    actor: User = Depends(require_superuser),
) -> JobAccepted:
    with _errors():
        return _accept(session, commands.enroll(session, body, actor.id))


@router.patch("/repositories/{key}")
def update(
    key: str, body: RepositoryUpdate, session: Session = Depends(get_session)
) -> RepositoryView:
    with _errors():
        row = commands.update(session, key, body)
        result = queries.view(session, row)
        session.commit()
        nudge(JobKind.BACKUPS_SNAPSHOT_SCHEDULE)
        return result


@router.delete("/repositories/{key}", status_code=204)
def disconnect(
    key: str, revision: int = Query(ge=1), session: Session = Depends(get_session)
) -> Response:
    with _errors():
        commands.disconnect(session, key, revision)
        session.commit()
        return Response(status_code=204)


@router.post("/repositories/{key}/unlock", status_code=202)
def unlock(
    key: str,
    body: Unlock,
    session: Session = Depends(get_session),
    actor: User = Depends(require_superuser),
) -> JobAccepted:
    with _errors():
        return _accept(session, commands.unlock(session, key, body, actor.id))


@router.get("/repositories/{key}/entries")
def entries(
    key: str,
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=100),
    session: Session = Depends(get_session),
) -> SnapshotPage:
    return queries.page(session, key, offset, limit)


@router.post("/repositories/{key}/retention", status_code=202)
def retention(
    key: str,
    body: RetentionRequest,
    session: Session = Depends(get_session),
    actor: User = Depends(require_superuser),
) -> JobAccepted:
    with _errors():
        row = commands.claim(session, key, body.revision)
        return _accept(
            session,
            commands.queue(
                session,
                row,
                SnapshotAction(body.action),
                actor.id,
                retention_json=body.model_dump_json(exclude_none=True),
            ),
        )


@router.post("/repositories/{key}/{action}", status_code=202)
def run(
    key: str,
    action: Literal["create", "refresh", "check", "verify", "export", "retry"],
    body: SnapshotRequest,
    session: Session = Depends(get_session),
    actor: User = Depends(require_superuser),
) -> JobAccepted:
    kind = SnapshotAction.COPY if action == "retry" else SnapshotAction(action)
    with _errors():
        row = commands.claim(session, key, body.revision)
        return _accept(
            session,
            commands.queue(session, row, kind, actor.id, snapshot_id=body.snapshot_id),
        )


@router.get("/exports")
def prepared_exports(session: Session = Depends(get_session)) -> list[PreparedExport]:
    return queries.prepared(session)


@router.get("/exports/{export_id}/download")
def download(export_id: str) -> FileResponse:
    with _errors():
        path, name = recovery.open_export(export_id)
        return FileResponse(
            path,
            filename=name,
            media_type="application/gzip",
            headers={"Cache-Control": "no-store"},
        )


@router.post("/exports/{export_id}/restore")
def restore(
    export_id: str, body: RestoreConfirmation, session: Session = Depends(get_session)
) -> dict:
    from app.bootstrap.work import after_restore

    session.rollback()
    with _errors(), restore_request(export_id, missing="rustic_export_missing"):
        result = recovery.restore_export(export_id)
    after_restore()
    return result
