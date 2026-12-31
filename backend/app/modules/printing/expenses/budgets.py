"""Prepare and quote Artifact budgets from frozen, scoped expense evidence."""

from collections import defaultdict
from decimal import Decimal

from pydantic import TypeAdapter, ValidationError
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import File, User
from app.db.models.expense_catalog import ExpenseScope
from app.db.scopes import live
from app.modules.printing.expenses.calculation import calculate_budget
from app.modules.printing.expenses.currencies import currency_for
from app.modules.printing.expenses.money import Currency, Money
from app.schemas.editing import EditingBase
from app.schemas.expenses import BudgetPricing, ExpenseLine
from app.schemas.production_costing import (
    ArtifactBudgetInputs,
    ArtifactBudgetSnapshot,
    BudgetAmounts,
    ProductionEstimate,
    ProductionInputs,
    VersionedProductionEstimate,
)

_ESTIMATE = TypeAdapter(VersionedProductionEstimate | ProductionEstimate)


def saved_estimate(data: dict | None) -> ProductionEstimate | None:
    return _ESTIMATE.validate_python(data) if data is not None else None


def other_estimates(session: Session, artifact: File) -> list[int]:
    """The rest of the Model's files that carry their own saved estimate."""
    ids = session.exec(
        select(File.id)
        .where(
            File.model_id == artifact.model_id,
            File.id != artifact.id,
            live(File),
            col(File.production_estimate).is_not(None),
        )
        .order_by(col(File.id))
    ).all()
    return [file_id for file_id in ids if file_id is not None]


def prepare(
    session: Session,
    actor: User,
    artifact_id: int,
    inputs: ProductionInputs,
    budget: ArtifactBudgetInputs,
    previous: ProductionEstimate | None,
    vault_currency: str,
    *,
    lock: bool,
    edit_base: EditingBase,
) -> tuple[VersionedProductionEstimate, str]:
    from app.modules.printing.expenses.catalog import copy_expenses, fingerprint

    old_budget = (
        previous.budget if isinstance(previous, VersionedProductionEstimate) else None
    )
    currency_code = previous.currency if previous is not None else vault_currency
    currency = (
        Currency(currency_code, old_budget.currency_exponent)
        if old_budget is not None
        else currency_for(currency_code)
    )
    copies = copy_expenses(
        session,
        actor,
        currency,
        budget.lines,
        lock=lock,
        previous=old_budget.lines if old_budget is not None else (),
    )
    estimate = VersionedProductionEstimate(
        **inputs.model_dump(),
        currency=currency.code,
        budget_version=2,
        budget=ArtifactBudgetSnapshot(
            commission_rate=budget.commission_rate,
            currency_exponent=currency.exponent,
            lines=copies,
        ),
    )
    payload = estimate.model_dump(mode="json")
    # New copies acquire their author and effective instant on save. The hash
    # binds the ordered values, note and provenance that the operator previewed.
    for line in payload["budget"]["lines"]:
        del line["effective_at"]
        del line["actor_id"]
    return estimate, fingerprint(
        {
            "artifact_id": artifact_id,
            "actor_id": actor.id,
            "edit_base": edit_base.model_dump(mode="json"),
            "estimate": payload,
        }
    )


def quote(
    estimate: VersionedProductionEstimate, production: Decimal, failure_rate: Decimal
) -> BudgetAmounts:
    lines: dict[ExpenseScope, list[ExpenseLine]] = defaultdict(list)
    for copy in estimate.budget.lines:
        if copy.currency != estimate.currency:
            raise OperationError(
                "expense_currency_mismatch", kind=ErrorKind.UNPROCESSABLE
            )
        if copy.scope not in (
            ExpenseScope.ATTEMPT,
            ExpenseScope.LOT,
            ExpenseScope.PIECE,
        ):
            raise OperationError("expense_scope_mismatch", kind=ErrorKind.UNPROCESSABLE)
        lines[copy.scope].append(copy.line)
    try:
        pricing = BudgetPricing(
            failure_rate=failure_rate,
            margin_rate=Decimal(str(estimate.pricing.margin_percent)) / 100,
            commission_rate=estimate.budget.commission_rate,
            tax_rate=Decimal(str(estimate.pricing.tax_percent)) / 100,
        )
    except ValidationError as error:
        raise OperationError(
            "artifact_budget_pricing_invalid", kind=ErrorKind.UNPROCESSABLE
        ) from error
    try:
        result = calculate_budget(
            Money.from_decimal(estimate.currency, production),
            estimate.pieces,
            pricing,
            attempt_lines=lines[ExpenseScope.ATTEMPT],
            lot_lines=lines[ExpenseScope.LOT],
            piece_lines=lines[ExpenseScope.PIECE],
        )
    except ValueError as error:
        raise OperationError(
            "artifact_budget_amount_invalid", kind=ErrorKind.UNPROCESSABLE
        ) from error
    amounts = {
        ExpenseScope.ATTEMPT: iter(result.attempt_expenses.lines),
        ExpenseScope.LOT: iter(result.lot_expenses.lines),
        ExpenseScope.PIECE: iter(result.piece_expenses.lines),
    }
    return BudgetAmounts(
        repeatable=result.repeatable.decimal,
        attempt_expenses=result.attempt_expenses.amount.decimal,
        lot_expenses=result.lot_expenses.amount.decimal,
        piece_expenses=result.piece_expenses.amount.decimal,
        failure_provision=result.failure_provision.decimal,
        base_cost=result.base_cost.decimal,
        cost_per_piece=result.cost_per_piece.decimal,
        price_before_tax=result.price_before_tax.decimal,
        commission=result.commission.decimal,
        margin=result.margin.decimal,
        tax=result.tax.decimal,
        final_price=result.final_price.decimal,
        line_amounts=tuple(
            next(amounts[copy.scope]).amount.decimal for copy in estimate.budget.lines
        ),
    )
