"""What the catalog recorded of a mounted source's files, read as columns.

A rescan compares every indexed file with the listing and usually changes none.
It decides from these records, and loads a ``File`` only to change it.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from sqlmodel import Session, col, select

from app.db.models import File, FileType
from app.db.scopes import live

from .. import archived_models


class IndexedFile(NamedTuple):
    """One live indexed file as the catalog held it when the scan compared."""

    id: int
    model_id: int
    path: str
    file_type: FileType
    source_key: str | None
    size_bytes: int
    sha256: str
    manual_promotion_only: bool
    ingestion_key: str | None
    source_mtime: float | None
    source_etag: str | None
    source_version_id: str | None
    source_verified_at: datetime | None


def read_indexed_files(
    session: Session, library_id: int, root: Path, scope: tuple[str, ...]
) -> dict[str, IndexedFile]:
    """The live files indexed in scope, by path.

    Models inside archives are left out: they are reconciled per archive.
    """
    prefix = str(root.joinpath(*scope)) + os.sep if scope else ""
    rows = session.execute(
        select(
            *(col(getattr(File, name)) for name in IndexedFile._fields),
        )
        .where(
            File.external_library_id == library_id,
            live(File),
            ~archived_models.is_archived(),
        )
        .order_by(col(File.id))
    )
    records = map(IndexedFile._make, rows)
    return {record.path: record for record in records if record.path.startswith(prefix)}


def rows_of(session: Session, records: Iterable[IndexedFile]) -> Iterator[File]:
    """Each record's row as it is now; one purged since the scan began has none."""
    for record in records:
        row = session.get(File, record.id)
        if row is not None:
            yield row
