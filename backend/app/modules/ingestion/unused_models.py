"""Removal of a Model whose first Artifact never arrived."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.cancellation import OperationCancelled
from app.db.models import (
    File,
    Model,
    ModelProvenanceSource,
    ModelStar,
    PartGroup,
    PartOption,
)
from app.db.projections import content_changed
from app.db.session import SessionFactory
from app.db.transactions import begin_write


def _withdraw(
    session_factory: SessionFactory, model_id: int, *, unchanged_since: datetime
) -> None:
    with session_factory.scoped_session() as session:
        begin_write(session, immediate=True)
        model = session.exec(
            select(Model)
            .where(
                Model.id == model_id,
                Model.updated_at == unchanged_since,
                ~select(col(File.id)).where(File.model_id == model_id).exists(),
                *(
                    ~select(col(used.id)).where(used.model_id == model_id).exists()
                    for used in (
                        ModelStar,
                        ModelProvenanceSource,
                        PartGroup,
                        PartOption,
                    )
                ),
            )
            .with_for_update()
        ).first()
        if model is None:
            return
        try:
            session.delete(model)
            content_changed(session, "model", [model_id])
            session.commit()
        except IntegrityError:
            session.rollback()


@contextmanager
def withdrawn_on_failure(
    session: Session,
    session_factory: SessionFactory,
    model: Model,
    *,
    keep_on: type[Exception],
) -> Iterator[None]:
    """Remove the new, committed ``model`` when the work inside fails.

    A Model is committed before its first File, so a failure in between would leave
    one without files in the library. It stays when anything came to use it: another
    upload of the same bytes and a person's edit move its ``updated_at``. What the
    database would delete along with the Model is asked for; the rest refuses the
    delete. ``keep_on`` is the failure after which the File may still exist.
    """
    assert model.id is not None
    model_id, created_as_of = model.id, model.updated_at
    try:
        yield
    except (Exception, OperationCancelled) as exc:
        session.rollback()
        if not isinstance(exc, keep_on):
            try:
                _withdraw(session_factory, model_id, unchanged_since=created_as_of)
            except Exception as cleanup_exc:  # noqa: BLE001 - report the failure
                exc.add_note(f"unused model cleanup failed: {cleanup_exc}")
        raise
