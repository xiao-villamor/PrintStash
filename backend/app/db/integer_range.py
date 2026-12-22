"""The widest integer a column can hold, enforced where values reach the database.

SQLite and PostgreSQL store integers in at most 64 signed bits. Python integers,
and so JSON bodies and URL parameters, have no such limit. A wider value cannot
name a stored row or be stored, yet each driver reports it in its own way: SQLite
raises a bare ``OverflowError`` and PostgreSQL compares it as a ``numeric``.

The check belongs to the connection rather than to a request schema because every
route, tool and Job reaches the database through it. A route added tomorrow is
covered without declaring anything, and an ``OverflowError`` raised by any other
calculation keeps its own meaning.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import Connection, Engine

from app.core.errors import ErrorKind, OperationError

MIN_INTEGER = -(2**63)
MAX_INTEGER = 2**63 - 1


class IntegerOutOfRangeError(OperationError):
    """A statement was given an integer no column can hold."""

    def __init__(self) -> None:
        super().__init__("integer_out_of_range", kind=ErrorKind.UNPROCESSABLE)


def fits(value: int) -> bool:
    """Whether an integer column can hold *value*."""
    return MIN_INTEGER <= value <= MAX_INTEGER


def refuse_unstorable_integers(engine: Engine) -> None:
    """Refuse a statement before execution when it binds an integer past 64 bits.

    Repeating the call for one engine changes nothing.
    """
    event.listen(engine, "before_cursor_execute", _check_statement)


def _check_statement(
    connection: Connection,
    cursor: object,
    statement: str,
    parameters: Any,
    context: object,
    executemany: bool,
) -> None:
    for row in parameters if executemany else (parameters,):
        _check_values(row.values() if isinstance(row, Mapping) else row or ())


def _check_values(values: Iterable[object]) -> None:
    for value in values:
        if isinstance(value, int) and not fits(value):
            raise IntegerOutOfRangeError
