"""Clock and integer bounds shared by the meter, tariff and rollup calculations."""

from datetime import datetime
from fractions import Fraction

MAX_VALUE = 2**63 - 1


def require_naive_utc(at: datetime) -> None:
    if at.tzinfo is not None:
        raise ValueError("expected a naive UTC datetime")


def require_nonnegative_units(value: int) -> None:
    if type(value) is not int or not 0 <= value <= MAX_VALUE:
        raise ValueError("expected a nonnegative signed 64-bit integer")


def round_units(value: Fraction) -> int:
    # All energy and monetary inputs here are nonnegative.
    return (2 * value.numerator + value.denominator) // (2 * value.denominator)
