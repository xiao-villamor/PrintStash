"""Serialize the choice of a live G-code Revision across writers."""

from collections.abc import Sequence

from sqlalchemy import update
from sqlmodel import Session, col, select

from app.db.models import File, FileType, Model, User
from app.db.scopes import live
from app.db.transactions import begin_write


def lock_live_model(session: Session, model_id: int) -> Model | None:
    connection = session.connection()
    if connection.dialect.name == "sqlite":
        connection.execute(
            update(Model)
            .where(col(Model.id) == model_id, live(Model))
            .values(id=col(Model.id))
        )
    return session.exec(
        select(Model)
        .where(Model.id == model_id, live(Model))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()


def current_actor(session: Session, actor: User) -> User | None:
    """Recheck the account and its credentials after waiting for the Model."""
    if actor.id is None:
        return None
    version = actor.auth_version
    current = session.get(User, actor.id, populate_existing=True)
    if current is None or not current.is_active or current.auth_version != version:
        return None
    return current


def _choice_ids(session: Session, model_id: int) -> Sequence[int | None]:
    return session.exec(
        select(col(File.id))
        .where(
            File.model_id == model_id,
            File.file_type == FileType.GCODE,
            live(File),
            col(File.is_recommended).is_(True),
        )
        .limit(2)
    ).all()


def recommend(session: Session, revision: File) -> None:
    """Replace the choice on the locked Model without overlapping live flags."""
    previous = session.exec(
        select(File)
        .where(
            File.model_id == revision.model_id,
            File.id != revision.id,
            File.file_type == FileType.GCODE,
            live(File),
            col(File.is_recommended).is_(True),
        )
        .execution_options(populate_existing=True)
    ).all()
    if previous:
        for row in previous:
            row.is_recommended = False
        session.flush()
    revision.is_recommended = True


def repair_recommendation(session: Session, model_id: int) -> bool:
    """Keep a single live choice or restore the newest Revision on the locked Model."""
    if len(_choice_ids(session, model_id)) == 1:
        return True
    newest = session.exec(
        select(File)
        .where(File.model_id == model_id, File.file_type == FileType.GCODE, live(File))
        .order_by(col(File.version).desc(), col(File.id).desc())
        .limit(1)
        .execution_options(populate_existing=True)
    ).first()
    if newest is None:
        return False
    recommend(session, newest)
    return True


def lock_model(session: Session, model_id: int, *, skip_locked: bool) -> bool:
    begin_write(session, immediate=True)
    return (
        session.exec(
            select(Model.id)
            .where(Model.id == model_id)
            .with_for_update(skip_locked=skip_locked)
        ).one_or_none()
        is not None
    )


def lock_for_restore(session: Session, revision: File) -> File | None:
    model_id = revision.model_id
    if not lock_model(session, model_id, skip_locked=False):
        return None
    current = session.get(
        File, revision.id, populate_existing=True, with_for_update=True
    )
    return current if current is not None and current.model_id == model_id else None


def has_recommendation(session: Session, model_id: int) -> bool:
    return bool(_choice_ids(session, model_id))


def promote_after_purge(session: Session, file_row: File) -> None:
    session.refresh(file_row, attribute_names=["is_recommended"])
    if file_row.is_recommended:
        file_row.is_recommended = False
        session.flush()
    replacement = session.exec(
        select(File)
        .where(
            File.model_id == file_row.model_id,
            File.id != file_row.id,
            File.file_type == FileType.GCODE,
            live(File),
        )
        .order_by(col(File.is_recommended).desc(), col(File.version).desc())
        .limit(1)
        .execution_options(populate_existing=True)
    ).first()
    if replacement is not None and not replacement.is_recommended:
        replacement.is_recommended = True
        session.add(replacement)
