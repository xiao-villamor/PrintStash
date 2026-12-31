"""Models a listing shows through their multipart set instead of a card of their own."""

from __future__ import annotations

from sqlalchemy import ColumnElement, Select, or_, select
from sqlmodel import col

from app.db.models import File, Model, MultipartModel, MultipartModelChoice
from app.db.scopes import live


def offered_choice() -> ColumnElement[bool]:
    """Whether a choice still stands for its Model: the file it names is not in Trash."""
    source = col(MultipartModelChoice.source_file_id)
    return or_(
        source.is_(None),
        select(col(File.id))
        .where(col(File.id) == source, live(File))
        .correlate(MultipartModelChoice)
        .exists(),
    )


def belongs_to(sets: Select) -> ColumnElement[bool]:
    """Whether a row's Model is a choice of one of ``sets``.

    Each Model looks its own choices up, so a page tests only the rows it meets
    and a Model that no set uses costs one index probe.
    """
    return (
        sets.select_from(MultipartModel)
        .with_only_columns(col(MultipartModelChoice.id))
        .join(
            MultipartModelChoice,
            col(MultipartModelChoice.multipart_model_id) == col(MultipartModel.id),
        )
        .where(col(MultipartModelChoice.model_id) == col(Model.id), offered_choice())
        .correlate(Model)
        .exists()
    )
