"""Administrative expense templates, selections, and frozen expense evidence."""

from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app.core.time import ensure_utc
from app.db.models.expense_catalog import ExpenseScope
from app.schemas.expenses import (
    Amount,
    CurrencyCode,
    DecimalText,
    ExpenseLine,
    Label,
    PositiveQuantity,
    RowId,
)


class _ExpenseTemplateFields(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    currency: CurrencyCode
    scopes: Annotated[tuple[ExpenseScope, ...], Field(min_length=1, max_length=5)]
    line: ExpenseLine

    @model_validator(mode="after")
    def unique_scopes(self) -> Self:
        if len(set(self.scopes)) != len(self.scopes):
            raise ValueError("An expense scope can occur only once")
        return self


class ExpenseTemplate(_ExpenseTemplateFields):
    effective_from: AwareDatetime | None = None


class ReviseExpenseItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["revise"]
    version: RowId
    template: ExpenseTemplate


class ArchiveExpenseItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["archive"]
    version: RowId


ExpenseItemUpdate = Annotated[
    ReviseExpenseItem | ArchiveExpenseItem, Field(discriminator="action")
]


class ExpenseVersionRead(_ExpenseTemplateFields):
    id: RowId
    item_id: RowId
    version: RowId
    currency_exponent: int
    effective_from: AwareDatetime
    created_at: AwareDatetime
    actor_id: RowId


class ExpenseItemRead(BaseModel):
    id: RowId
    version: RowId
    archived_at: AwareDatetime | None
    archived_by: RowId | None
    revision: ExpenseVersionRead


class Page[T](BaseModel):
    items: list[T]
    next_cursor: RowId | None


class ExpenseSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scope: ExpenseScope
    note: Label | None = None
    external_reference: Label | None = None


class ManualExpenseSelection(ExpenseSelection):
    source: Literal["manual"]
    line: ExpenseLine


class _CatalogExpenseReference(ExpenseSelection):
    source: Literal["catalog"]
    item_id: RowId
    version: RowId


class _ExpenseUsage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class UnitUsage(_ExpenseUsage):
    kind: Literal["unit"]
    quantity: PositiveQuantity


class DurationUsage(_ExpenseUsage):
    kind: Literal["duration"]
    minutes: PositiveQuantity


class PercentageUsage(_ExpenseUsage):
    kind: Literal["percentage"]
    base_amount: Amount


ExpenseUsage = Annotated[
    UnitUsage | DurationUsage | PercentageUsage, Field(discriminator="kind")
]


class CatalogExpenseSelection(_CatalogExpenseReference):
    usage: ExpenseUsage | None = None


SelectedExpense = Annotated[
    ManualExpenseSelection | CatalogExpenseSelection, Field(discriminator="source")
]
SelectedExpenses = Annotated[tuple[SelectedExpense, ...], Field(max_length=64)]


class ExpenseEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    line: ExpenseLine
    currency: CurrencyCode
    effective_at: AwareDatetime
    actor_id: RowId


class ManualExpenseCopy(ExpenseEvidence, ExpenseSelection):
    source: Literal["manual"]


class CatalogExpenseCopy(ExpenseEvidence, _CatalogExpenseReference):
    pass


ExpenseCopy = Annotated[
    ManualExpenseCopy | CatalogExpenseCopy, Field(discriminator="source")
]


class ExpensePeriodCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    reference: Label
    currency: CurrencyCode
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    effective_at: AwareDatetime
    lines: Annotated[SelectedExpenses, Field(min_length=1)]

    @model_validator(mode="after")
    def validate_period(self) -> Self:
        start, end, effective = map(
            ensure_utc, (self.starts_at, self.ends_at, self.effective_at)
        )
        if not start <= effective < end:
            raise ValueError("Expense date must fall inside the half-open period")
        if any(line.scope != ExpenseScope.PERIOD for line in self.lines):
            raise ValueError("Period expenses must use the period scope")
        return self


class PeriodExpenseRead(BaseModel):
    position: RowId
    expense: ExpenseCopy
    amount: DecimalText


class ExpensePeriodRead(BaseModel):
    id: RowId
    version: Literal[1] = 1
    reference: str
    currency: CurrencyCode
    currency_exponent: int
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    effective_at: AwareDatetime
    created_at: AwareDatetime
    actor_id: RowId
    calculation_version: int
    lines: list[PeriodExpenseRead]
    total: DecimalText
