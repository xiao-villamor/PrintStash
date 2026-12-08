"""Device and inode numbers are unsigned 64-bit values on every column.

FUSE, NFS and union filesystems can report identities with the high bit set,
which SQLite's signed INTEGER cannot hold. A column that records ``st_dev`` or
``st_ino`` in a plain ``BigInteger`` works on most test volumes and fails on
those installations with ``OverflowError`` (issue #681).
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy.dialects import sqlite
from sqlmodel import SQLModel

import app.db.models  # noqa: F401 - registers every table on SQLModel.metadata
from app.db.filesystem_identity import FilesystemIdentity

IDENTITY_COLUMN = re.compile(r"(?:\w+_)?(?:device|inode)")
DIALECT = sqlite.dialect()


def _identity_columns() -> list[tuple[str, str, object]]:
    return [
        (table.name, column.name, column.type)
        for table in SQLModel.metadata.tables.values()
        for column in table.columns
        if IDENTITY_COLUMN.fullmatch(column.name)
    ]


class TestIdentityColumns:
    def test_every_device_and_inode_column_holds_unsigned_values(self) -> None:
        columns = _identity_columns()

        assert columns, "the identity column pattern no longer matches any column"
        assert [
            f"{table}.{column}"
            for table, column, kind in columns
            if not isinstance(kind, FilesystemIdentity)
        ] == []


class TestFilesystemIdentity:
    @pytest.mark.parametrize(
        ("value", "stored"),
        [
            pytest.param(0, 0, id="zero"),
            pytest.param((1 << 63) - 1, (1 << 63) - 1, id="signed-max"),
            pytest.param(1 << 63, -(1 << 63), id="high-bit"),
            pytest.param((1 << 64) - 1, -1, id="unsigned-max"),
            pytest.param(None, None, id="absent"),
        ],
    )
    def test_round_trips_the_unsigned_range(
        self, value: int | None, stored: int | None
    ) -> None:
        identity = FilesystemIdentity()

        bound = identity.process_bind_param(value, DIALECT)

        assert bound == stored
        assert identity.process_result_value(bound, DIALECT) == value

    @pytest.mark.parametrize("value", [-1, 1 << 64], ids=["negative", "too-wide"])
    def test_rejects_values_outside_the_unsigned_range(self, value: int) -> None:
        with pytest.raises(ValueError, match="unsigned 64-bit"):
            FilesystemIdentity().process_bind_param(value, DIALECT)
