"""The declared length of a bounded text column, read from the model.

PostgreSQL rejects a value longer than its ``VARCHAR(n)`` column and SQLite
stores it (#633). Code that accepts text from outside the system checks it
against the column it is headed for, through this module, so the limit lives
in one place: the model that declares it.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import String
from sqlalchemy.types import TypeDecorator


def column_length(attribute: Any) -> int:
    """Return the ``n`` of a mapped ``VARCHAR(n)`` attribute.

    Raises ``TypeError`` for a column with no declared length: asking for the
    limit of an unbounded column is a programming error.
    """
    column_type = attribute.property.columns[0].type
    while isinstance(column_type, TypeDecorator):
        column_type = column_type.impl_instance
    if not isinstance(column_type, String) or column_type.length is None:
        raise TypeError(f"{attribute} has no declared length")
    return column_type.length


def fits(attribute: Any, value: str) -> bool:
    """Whether PostgreSQL accepts *value* in the attribute's column."""
    return len(value) <= column_length(attribute)
