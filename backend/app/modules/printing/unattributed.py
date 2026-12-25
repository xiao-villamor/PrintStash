"""The internal Model and file that stand in for a print the Library does not know."""

from __future__ import annotations

from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.db.models import (
    SENTINEL_FILE_HASH,
    SENTINEL_MODEL_HASH,
    File,
    FileType,
    Model,
    PrintJob,
)
from app.db.session import ensure_sentinel_version
from app.db.transactions import begin_write


def exists(session: Session) -> bool:
    return (
        session.exec(select(File.id).where(File.sha256 == SENTINEL_FILE_HASH)).first()
        is not None
    )


def ensure_unattributed_artifact(session: Session) -> tuple[int, int]:
    """Return (file_id, model_id) of lazily-created external job sentinel rows.

    They join the caller's transaction, and stay until it ends: the writer lock
    on SQLite and a key lock on PostgreSQL hold off
    ``forget_unused_unattributed_artifact``.
    """
    begin_write(session, immediate=True)
    found = _held(session)
    if found is not None:
        return found
    try:
        with session.begin_nested():
            return _create(session)
    except IntegrityError:
        found = _held(session)
        if found is None:
            raise
        return found


def _held(session: Session) -> tuple[int, int] | None:
    model_id = session.exec(
        select(col(Model.id))
        .where(Model.hash == SENTINEL_MODEL_HASH)
        .with_for_update(read=True, key_share=True)
    ).first()
    file_id = session.exec(
        select(col(File.id)).where(File.sha256 == SENTINEL_FILE_HASH)
    ).first()
    if model_id is None or file_id is None:
        return None
    return file_id, model_id


def _create(session: Session) -> tuple[int, int]:
    model = session.exec(select(Model).where(Model.hash == SENTINEL_MODEL_HASH)).first()
    if model is None:
        model = Model(
            name="__external__",
            slug="__external__",
            hash=SENTINEL_MODEL_HASH,
        )
        session.add(model)
        session.flush()
    assert model.id is not None
    file = File(
        model_id=model.id,
        design_version_id=ensure_sentinel_version(session, model),
        path="/dev/null",
        original_filename="__external__",
        file_type=FileType.GCODE,
        version=1,
        size_bytes=0,
        sha256=SENTINEL_FILE_HASH,
    )
    session.add(file)
    session.flush()
    assert file.id is not None
    return file.id, model.id


def forget_unused_unattributed_artifact(session: Session) -> None:
    """Remove the placeholder a refused start created, unless a job came to use it.

    Runs in a transaction of its own, so it waits for another start that is
    about to use the placeholder while holding no lock that start needs.
    """
    begin_write(session, immediate=True)
    model_id = session.exec(
        select(col(Model.id)).where(Model.hash == SENTINEL_MODEL_HASH).with_for_update()
    ).first()
    used = session.exec(
        select(PrintJob.id).where(PrintJob.model_id == model_id).limit(1)
    ).first()
    if model_id is None or used is not None:
        session.rollback()
        return
    try:
        session.exec(delete(File).where(col(File.model_id) == model_id))
        session.exec(delete(Model).where(col(Model.id) == model_id))
        session.commit()
    except IntegrityError:
        session.rollback()
