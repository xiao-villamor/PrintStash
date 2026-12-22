"""Primary keys of rows the database already holds."""

from __future__ import annotations

from typing import Protocol


class StoredRow(Protocol):
    @property
    def id(self) -> int | None: ...


def stored_id(row: StoredRow) -> int:
    """The id of a row that was read or flushed; a row never stored raises."""
    if row.id is None:
        raise RuntimeError(f"{type(row).__name__} has no stored id")
    return row.id
