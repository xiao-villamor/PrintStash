"""The widest integer a column can hold, named when the database refuses it.

SQLite and PostgreSQL store integers in at most 64 signed bits. Python integers,
and so JSON bodies and URL parameters, have no such limit. A wider value cannot
name a stored row or be stored, and each driver says so in its own way: SQLite's
raises a bare ``OverflowError`` and PostgreSQL answers ``numeric_value_out_of_range``.

The drivers already check every value they bind, so this module only gives their
refusal a type. It listens to failed statements, which costs a successful one
nothing. A request schema would have to repeat the limit on every route; here a
route added tomorrow is covered without declaring anything. An overflow in any
other calculation, or in a statement that binds no such integer, is left alone.
"""

from collections.abc import Mapping

from sqlalchemy import event
from sqlalchemy.engine import Engine, ExceptionContext

from app.core.errors import ErrorKind, OperationError
from app.core.logging import get_logger

logger = get_logger(__name__)

MIN_INTEGER = -(2**63)
MAX_INTEGER = 2**63 - 1

_NUMERIC_VALUE_OUT_OF_RANGE = "22003"


class IntegerOutOfRangeError(OperationError):
    """A statement was given an integer no column can hold."""

    def __init__(self) -> None:
        super().__init__("integer_out_of_range", kind=ErrorKind.UNPROCESSABLE)


def fits(value: int) -> bool:
    """Whether an integer column can hold *value*."""
    return MIN_INTEGER <= value <= MAX_INTEGER


def refuse_unstorable_integers(engine: Engine) -> None:
    """Raise ``IntegerOutOfRangeError`` for a statement refused for its integer.

    Repeating the call for one engine changes nothing.
    """
    event.listen(engine, "handle_error", _name_refusal, retval=True)


def _name_refusal(context: ExceptionContext) -> IntegerOutOfRangeError | None:
    if _is_out_of_range(context.original_exception) and _binds_unstorable(
        context.parameters
    ):
        logger.warning("integer past 64 bits refused in: %s", context.statement)
        return IntegerOutOfRangeError()
    return None


def _is_out_of_range(error: BaseException) -> bool:
    return (
        isinstance(error, OverflowError)
        or getattr(error, "sqlstate", None) == _NUMERIC_VALUE_OUT_OF_RANGE
    )


def _binds_unstorable(parameters: object) -> bool:
    """Search bound values in any shape a driver takes them.

    One row is a sequence or a mapping, a batch is a sequence of rows, and a
    multi-row ``INSERT`` is one flat sequence even though it counts as a batch.
    """
    if isinstance(parameters, int):
        return not fits(parameters)
    if isinstance(parameters, Mapping):
        return any(_binds_unstorable(value) for value in parameters.values())
    if isinstance(parameters, (list, tuple)):
        return any(_binds_unstorable(value) for value in parameters)
    return False
