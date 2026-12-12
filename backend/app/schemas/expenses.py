"""Decimal-text expense inputs shared by calculation and future commands."""

import re
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    StringConstraints,
    model_validator,
)

from app.modules.printing.expenses.money import (
    CURRENCY_PATTERN,
    INT64_MAX,
    MAX_TECHNICAL_AMOUNT,
)

_DECIMAL_PATTERN = r"[0-9]{1,19}(?:\.[0-9]{1,6})?"
DecimalString = Annotated[str, StringConstraints(pattern=f"^{_DECIMAL_PATTERN}$")]


def _parse_decimal(value: object) -> Decimal:
    if isinstance(value, str) and re.fullmatch(_DECIMAL_PATTERN, value):
        return Decimal(value)
    if isinstance(value, Decimal) and value.is_finite():
        # Decimal values are also accepted from typed Python callers.
        exponent = value.as_tuple().exponent
        if isinstance(exponent, int) and exponent >= -6:
            return value.copy_abs() if value.is_zero() else value
    raise ValueError("Expected decimal text with up to six fractional digits")


DecimalText = Annotated[
    Decimal,
    BeforeValidator(_parse_decimal, json_schema_input_type=DecimalString),
    PlainSerializer(
        lambda value: format(value, "f"), return_type=str, when_used="json"
    ),
]
Amount = Annotated[DecimalText, Field(ge=0, le=MAX_TECHNICAL_AMOUNT)]
PositiveQuantity = Annotated[DecimalText, Field(gt=0, le=INT64_MAX)]
Rate = Annotated[DecimalText, Field(ge=0, le=1)]
FailureRate = Annotated[DecimalText, Field(ge=0, lt=1)]
CurrencyCode = Annotated[str, StringConstraints(pattern=CURRENCY_PATTERN)]
Label = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
]
RowId = Annotated[int, Field(strict=True, gt=0, le=INT64_MAX)]
PieceQuantity = Annotated[int, Field(strict=True, gt=0, lt=INT64_MAX)]


class ExpenseCategory(StrEnum):
    CONSUMABLE = "consumable"
    HARDWARE = "hardware"
    LABOR = "labor"
    LICENSING = "licensing"
    PACKAGING = "packaging"
    SHIPPING = "shipping"
    OVERHEAD = "overhead"
    COMMISSION = "commission"
    CUSTOM = "custom"


class ExpenseScope(StrEnum):
    ATTEMPT = "attempt"
    PIECE = "piece"
    LOT = "lot"
    SHIPMENT = "shipment"
    PERIOD = "period"


class _ExpenseLine(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    category: ExpenseCategory
    label: Label


class FixedExpense(_ExpenseLine):
    kind: Literal["fixed"]
    amount: Amount


class UnitExpense(_ExpenseLine):
    kind: Literal["unit"]
    quantity: PositiveQuantity
    unit: Label
    indivisible: bool = Field(strict=True)
    unit_price: Amount

    @model_validator(mode="after")
    def validate_quantity(self) -> Self:
        if self.indivisible and self.quantity != self.quantity.to_integral_value():
            raise ValueError("An indivisible unit requires an integer quantity")
        return self


class DurationExpense(_ExpenseLine):
    kind: Literal["duration"]
    minutes: PositiveQuantity
    hourly_rate: Amount


class PercentageExpense(_ExpenseLine):
    kind: Literal["percentage"]
    rate: Rate
    base_amount: Amount


ExpenseLine = Annotated[
    FixedExpense | UnitExpense | DurationExpense | PercentageExpense,
    Field(discriminator="kind"),
]


class BudgetPricing(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    failure_rate: FailureRate = Decimal(0)
    margin_rate: Rate = Decimal(0)
    commission_rate: Rate = Decimal(0)
    tax_rate: Rate = Decimal(0)

    @model_validator(mode="after")
    def validate_price_denominator(self) -> Self:
        if Fraction(self.margin_rate) + Fraction(self.commission_rate) >= 1:
            raise ValueError("Margin and commission must sum to less than one")
        return self


class ShipmentItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    lot_id: RowId
    quantity: PieceQuantity


class ShipmentDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    currency: CurrencyCode
    reference: Label | None = None
    items: Annotated[tuple[ShipmentItem, ...], Field(min_length=1)]
    lines: tuple[ExpenseLine, ...] = ()

    @model_validator(mode="after")
    def validate_unique_lots(self) -> Self:
        if len({item.lot_id for item in self.items}) != len(self.items):
            raise ValueError("A shipment draft can select each lot only once")
        return self
