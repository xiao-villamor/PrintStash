"""How an ingestion Job's result appears in the Jobs list.

A review manifest (an archive's entries, a page's files, a collection's
members) is the document a person reviews before choosing what to import. It
can hold thousands of items, and an open Tasks panel re-reads the Jobs list
every few seconds for as long as the Job is tracked. The list therefore
carries a manifest without its item lists; the review reads the whole result
from ``GET /api/v1/jobs/{job_id}``. Every other result is listed whole.
"""

from __future__ import annotations

from typing import Any, get_origin

from pydantic import BaseModel

from app.schemas.ingest import ArchiveManifest, CollectionManifest, ModelFilesManifest

_REVIEW_MANIFESTS: dict[str, type[BaseModel]] = {
    "archive_manifest": ArchiveManifest,
    "model_files_manifest": ModelFilesManifest,
    "collection_manifest": CollectionManifest,
}


def _item_fields(model: type[BaseModel]) -> frozenset[str]:
    return frozenset(
        name
        for name, field in model.model_fields.items()
        if get_origin(field.annotation) is list
    )


_ITEMS = {kind: _item_fields(model) for kind, model in _REVIEW_MANIFESTS.items()}


def listed_result(result: dict[str, Any] | None) -> dict[str, Any] | None:
    """``result`` as the Jobs list shows it: a review manifest without its items."""
    if result is None:
        return None
    items = _ITEMS.get(str(result.get("kind")))
    if not items:
        return result
    return {key: value for key, value in result.items() if key not in items}
