"""Stored collection image references survive trash until permanent deletion."""

from app.db.models import Collection
from app.schemas.collection_covers import ImageCover, custom_cover_adapter


def cover_filename(collection: Collection) -> str | None:
    if collection.cover_selection is None:
        return None
    selection = custom_cover_adapter.validate_python(collection.cover_selection)
    return selection.filename if isinstance(selection, ImageCover) else None
