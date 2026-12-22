"""Compose lightweight outliner leaves without loading their ORM aggregates."""

from app.schemas.outliner import (
    OutlinerCollectionMatch,
    OutlinerKind,
    OutlinerModel,
    OutlinerMultipart,
)


def _fields(row, labels: dict[str, str]) -> dict:
    return dict(
        id=row.id,
        name=row.name,
        collection_id=row.collection_id,
        collection=row.collection,
        collection_label=labels[row.collection] if row.collection is not None else None,
    )


def entry_response(row, labels: dict[str, str]) -> OutlinerModel | OutlinerMultipart:
    """A Model or multipart set inside a collection; a collection is not an entry."""
    fields = {
        **_fields(row, labels),
        "edit_version": row.edit_version,
        "edit_epoch": row.edit_epoch,
    }
    match OutlinerKind(row.kind):
        case OutlinerKind.MODEL:
            return OutlinerModel.model_validate(fields)
        case OutlinerKind.MULTIPART:
            return OutlinerMultipart.model_validate(fields)
        case OutlinerKind.COLLECTION:
            raise ValueError("outliner_entry_is_a_collection")


def match_response(
    row, labels: dict[str, str]
) -> OutlinerModel | OutlinerMultipart | OutlinerCollectionMatch:
    """Anything a search can find, collections included."""
    if OutlinerKind(row.kind) is OutlinerKind.COLLECTION:
        return OutlinerCollectionMatch.model_validate(_fields(row, labels))
    return entry_response(row, labels)
