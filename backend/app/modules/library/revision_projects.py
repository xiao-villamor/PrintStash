"""Keep the slicer project of a sliced Revision, so its plate can be opened again."""

from __future__ import annotations

import zipfile
from pathlib import Path, PurePosixPath
from uuid import uuid4

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    CollectionRole,
    File,
    FileType,
    Model,
    RevisionProject,
    User,
)
from app.db.projections import content_changed
from app.db.scopes import live
from app.modules.identity import rbac
from app.modules.media.three_mf_package import is_opc
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_ownership import (
    abandon_publication,
    adopt_publication,
    prepare_file,
)

_SLICED_ENDINGS = (".gcode.3mf", ".gcode", ".bgcode", ".gco", ".g")


def revision_for(
    session: Session, user: User, file_id: int, role: CollectionRole
) -> File:
    """The live sliced Revision this person may act on."""
    row = session.exec(
        select(File, Model.collection_id)
        .join(Model, col(Model.id) == col(File.model_id))
        .where(File.id == file_id, live(File), live(Model))
    ).one_or_none()
    if row is None:
        raise OperationError("file_not_found", kind=ErrorKind.NOT_FOUND)
    revision, collection_id = row
    rbac.require_model_collection_role(session, user, collection_id, role)
    if revision.file_type is not FileType.GCODE:
        raise OperationError(
            "revision_project_needs_gcode", kind=ErrorKind.UNPROCESSABLE
        )
    return revision


def _require_project(staged: Path) -> None:
    """Read only the archive's directory; its content is never unpacked here."""
    try:
        with zipfile.ZipFile(staged) as archive:
            names = {info.filename: info for info in archive.infolist()}
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise OperationError(
            "revision_project_invalid", kind=ErrorKind.UNPROCESSABLE
        ) from exc
    if not is_opc(names) or not any(name.lower().endswith(".model") for name in names):
        raise OperationError("revision_project_invalid", kind=ErrorKind.UNPROCESSABLE)


def store(
    session: Session, file_id: int, staged: Path, *, sha256: str
) -> RevisionProject:
    """Keep the first project of a Revision and answer with it afterwards.

    The bytes of a Revision never change, so neither does the plate they came
    from. The caller authorized the Revision and still owns ``staged`` when this
    raises.
    """
    _require_project(staged)
    kept = session.get(RevisionProject, file_id)
    if kept is not None:
        staged.unlink(missing_ok=True)
        return kept
    session.rollback()
    backend = get_backend()
    project = RevisionProject(
        file_id=file_id,
        filename=f"{uuid4().hex}.3mf",
        size_bytes=staged.stat().st_size,
        sha256=sha256,
    )
    candidate = prepare_file(
        session,
        backend,
        backend.revision_project_key(file_id, project.filename),
        staged,
        object_kind="revision_project",
        sha256=sha256,
        move=True,
    )
    try:
        session.add(project)
        session.flush()
        adopt_publication(session, candidate)
        content_changed(
            session,
            "model",
            session.exec(select(File.model_id).where(File.id == file_id)).all(),
        )
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        abandon_publication(session, candidate)
        kept = session.get(RevisionProject, file_id)
        if kept is None:
            raise OperationError("file_not_found", kind=ErrorKind.NOT_FOUND) from exc
        return kept
    except Exception:
        session.rollback()
        abandon_publication(session, candidate)
        raise
    session.refresh(project)
    return project


def get(session: Session, file_id: int) -> RevisionProject:
    project = session.get(RevisionProject, file_id)
    if project is None:
        raise OperationError("revision_project_not_found", kind=ErrorKind.NOT_FOUND)
    return project


def storage_key(project: RevisionProject) -> str:
    return get_backend().revision_project_key(project.file_id, project.filename)


def download_name(revision: File) -> str:
    """Name the project after its G-code, without the sliced ending."""
    name = PurePosixPath(revision.original_filename.replace("\\", "/")).name
    lowered = name.lower()
    for ending in _SLICED_ENDINGS:
        if lowered.endswith(ending):
            name = name[: -len(ending)]
            break
    return f"{name or 'project'}.3mf"


def of_model(session: Session, model_id: int) -> dict[int, RevisionProject]:
    """The kept project of each Revision of one Model that has one."""
    return {
        project.file_id: project
        for project in session.exec(
            select(RevisionProject)
            .join(File, col(File.id) == col(RevisionProject.file_id))
            .where(File.model_id == model_id)
        )
    }


def owned_keys(
    session: Session, file_ids: list[int]
) -> list[tuple[str, bool, str, int]]:
    """The stored projects that leave with these Revisions, as a purge names them."""
    return [
        (storage_key(project), True, "revision_project", project.file_id)
        for project in session.exec(
            select(RevisionProject).where(col(RevisionProject.file_id).in_(file_ids))
        )
    ]
