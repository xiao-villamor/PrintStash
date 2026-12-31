"""The JSON a Pending Import row stores, read strictly.

Owns how the stored manifest, page, tags and selection are read: damaged data
raises and is never mistaken for an empty value.
"""

from __future__ import annotations

import json
from typing import Any

from app.core.errors import ErrorKind, OperationError
from app.db.models import InboxItem

DATA_UNREADABLE = "pending_import_data_unreadable"


def _stored_json(value: str, default: str, kind: type) -> Any:
    """Stored Pending Import JSON of ``kind``; damaged data raises, never reads empty.

    Reading damaged JSON as empty would import the wrong files, rewrite the
    manifest from nothing, or drop the requested tags, so actions refuse it.
    """
    try:
        result = json.loads(value or default)
    except ValueError:
        result = None
    if not isinstance(result, kind):
        raise OperationError(DATA_UNREADABLE, kind=ErrorKind.UNPROCESSABLE)
    return result


def stored_manifest(value: str) -> dict:
    return _stored_json(value, "{}", dict)


def captured_url(row: InboxItem) -> str:
    """The page an import came from; every way to capture one stores it."""
    if not row.source_url:
        raise OperationError(DATA_UNREADABLE, kind=ErrorKind.UNPROCESSABLE)
    return row.source_url


def requested_tags(value: str) -> list[str]:
    return [str(item) for item in _stored_json(value, "[]", list)]


def selected_ids(value: str) -> list[str]:
    selected = stored_manifest(value).get("selected_ids", [])
    return [str(item) for item in selected] if isinstance(selected, list) else []


def validate_import_selection(row: InboxItem, requested: list[str]) -> list[str]:
    """Resolve and validate an Inbox import selection without permissive fallback.

    Legacy manifests retain their historical selection behavior.  V2 manifests
    are different: once a caller supplies a non-empty selection, every ID must
    identify a file in that manifest.  A bad or mixed selection is rejected as
    one request so downstream staging cannot silently fall back to all files.
    Empty requests continue to use the manifest's documented default.
    """
    manifest = stored_manifest(row.manifest_json)
    selected_value: Any = requested or manifest.get("selected_ids") or []
    if manifest.get("schema_version") in (2, 3) and not selected_value:
        files = manifest.get("files")
        selected_value = (
            [
                item["id"]
                for item in files
                if isinstance(item, dict) and isinstance(item.get("id"), str)
            ]
            if isinstance(files, list)
            else []
        )
    if not isinstance(selected_value, list):
        selected_value = []
    selected = list(selected_value)
    if manifest.get("schema_version") not in (2, 3) or not selected:
        return selected

    files = manifest.get("files")
    valid_ids = (
        {
            item.get("id")
            for item in files
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        }
        if isinstance(files, list)
        else set()
    )
    string_selection = [item for item in selected if isinstance(item, str)]
    if (
        not valid_ids
        or len(string_selection) != len(selected)
        or len(string_selection) != len(set(string_selection))
        or any(not item or item not in valid_ids for item in string_selection)
    ):
        raise OperationError("file_selection_invalid", kind=ErrorKind.UNPROCESSABLE)
    return selected
