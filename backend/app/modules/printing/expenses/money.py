"""Exact technical amounts and conversion to a frozen currency exponent."""

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Context, Decimal, InvalidOperation
from fractions import Fraction

MICROS_PER_UNIT = 1_000_000
INT64_MAX = 2**63 - 1
INT64_MIN = -(2**63)
CURRENCY_PATTERN = r"^[A-Z]{3}$"
MAX_TECHNICAL_AMOUNT = Decimal(f"{INT64_MAX}e-6")


def checked_int64(value: int) -> int:
    if type(value) is not int or not INT64_MIN <= value <= INT64_MAX:
        raise ValueError("Expected a signed 64-bit integer")
    return value


def round_half_up(value: Fraction) -> int:
    magnitude = abs(value)
    whole, remainder = divmod(magnitude.numerator, magnitude.denominator)
    rounded = whole + (2 * remainder >= magnitude.denominator)
    return rounded if value >= 0 else -rounded


@dataclass(frozen=True, slots=True)
class Money:
    currency: str
    micros: int

    def __post_init__(self) -> None:
        if not re.fullmatch(CURRENCY_PATTERN, self.currency):
            raise ValueError("Expected a three-letter currency code")
        checked_int64(self.micros)

    @classmethod
    def from_decimal(cls, currency: str, amount: Decimal) -> Money:
        if not amount.is_finite():
            raise ValueError("Amount does not fit in a signed 64-bit integer")
        try:
            rounded = amount.quantize(
                Decimal("0.000001"), context=Context(prec=19, rounding=ROUND_HALF_UP)
            )
        except InvalidOperation as error:
            raise ValueError(
                "Amount does not fit in a signed 64-bit integer"
            ) from error
        return cls(currency, int(Fraction(rounded) * MICROS_PER_UNIT))

    @property
    def decimal(self) -> Decimal:
        return Decimal(f"{self.micros}e-6")

    def require_currency(self, currency: str) -> None:
        if self.currency != currency:
            raise ValueError("Amount currency differs from receipt currency")


@dataclass(frozen=True, slots=True)
class Currency:
    code: str
    exponent: int

    def __post_init__(self) -> None:
        if not re.fullmatch(CURRENCY_PATTERN, self.code):
            raise ValueError("Expected a three-letter currency code")
        if type(self.exponent) is not int or not 0 <= self.exponent <= 6:
            raise ValueError("Currency exponent must be between zero and six")

    @property
    def micros_per_minor_unit(self) -> int:
        return 10 ** (6 - self.exponent)

    def minor_units(self, amount: Money) -> int:
        amount.require_currency(self.code)
        return round_half_up(Fraction(amount.micros, self.micros_per_minor_unit))

    def rounding_adjustment_micros(self, amount: Money) -> int:
        return self.minor_units(amount) * self.micros_per_minor_unit - amount.micros
