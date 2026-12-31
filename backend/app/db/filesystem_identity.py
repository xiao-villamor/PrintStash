"""Store unsigned filesystem identities in signed BIGINT columns."""

from sqlalchemy import BigInteger
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.types import TypeDecorator

_SIGN_BIT = 1 << 63
_UINT64_RANGE = 1 << 64


class FilesystemIdentity(TypeDecorator[int]):
    """Round-trip device and inode numbers without changing existing rows.

    The upper half of the unsigned range uses the equivalent negative signed
    integer. SQL stores the same 64 bits, while application code compares the
    original values from stat.
    """

    impl = BigInteger
    cache_ok = True

    def process_bind_param(self, value: int | None, dialect: Dialect) -> int | None:
        if value is None:
            return None
        if not 0 <= value < _UINT64_RANGE:
            raise ValueError("filesystem identity must be an unsigned 64-bit integer")
        return value - _UINT64_RANGE if value >= _SIGN_BIT else value

    def process_result_value(self, value: int | None, dialect: Dialect) -> int | None:
        if value is None:
            return None
        return value + _UINT64_RANGE if value < 0 else value
