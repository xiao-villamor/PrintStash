"""Removing a Model's whole design history when the Model is purged."""

from sqlalchemy import delete
from sqlmodel import Session, col

from app.db.models import DesignSourceHash, DesignVersion, DesignVersionParent, Model


def purge_history(session: Session, model: Model) -> None:
    """Delete every version, edge and source digest of a Model about to go.

    The active pointer references one of these versions, so it is cleared
    and flushed first.
    """
    model.active_design_version_id = None
    session.add(model)
    session.flush()
    session.exec(
        delete(DesignSourceHash).where(col(DesignSourceHash.model_id) == model.id)
    )
    session.exec(
        delete(DesignVersionParent).where(col(DesignVersionParent.model_id) == model.id)
    )
    session.exec(delete(DesignVersion).where(col(DesignVersion.model_id) == model.id))
