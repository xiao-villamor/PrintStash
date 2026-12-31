"""Compose a single physical run from its frozen terms, independent of today's profiles."""

from collections.abc import Sequence
from decimal import Decimal

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc
from app.db.models.expense_catalog import ExpenseScope
from app.db.models.production_attempts import ProductionAttempt
from app.db.models.types import PrintJobState
from app.modules.printing.expenses.calculation import compose_expenses
from app.modules.printing.expenses.charges import AttemptCharge
from app.modules.printing.expenses.money import Money
from app.schemas.attempt_receipts import ManualAmounts
from app.schemas.expenses import ExpenseLine
from app.schemas.production_costing import JobCostRates, JobProductionCost


def _duration(
    attempt: ProductionAttempt, rates: JobCostRates | None
) -> tuple[Decimal | None, bool]:
    """How long it printed, and whether that is only an estimate."""
    if attempt.actual_duration_s is not None:
        return Decimal(attempt.actual_duration_s), False
    if attempt.elapsed_known is False and attempt.state is PrintJobState.COMPLETED:
        planned = rates.slicer_seconds if rates is not None else None
        return (None, False) if planned is None else (Decimal(planned), True)
    if attempt.started_at is None or attempt.finished_at is None:
        return None, False
    start, end = ensure_utc(attempt.started_at), ensure_utc(attempt.finished_at)
    last_seen = rates.last_seen_printing if rates is not None else None
    unseen_end = attempt.elapsed_known is False and last_seen is not None
    if unseen_end:
        end = max(start, min(end, ensure_utc(last_seen)))
    return Decimal(str((end - start).total_seconds())), unseen_end


def _material(
    attempt: ProductionAttempt,
    rates: JobCostRates | None,
    receipt: JobProductionCost | None,
) -> tuple[Decimal | None, bool]:
    if receipt and receipt.material is not None:
        return Decimal(str(receipt.material)), receipt.estimated
    if attempt.cost is not None and rates:
        return Decimal(str(attempt.cost)), False
    if rates is None or rates.material_per_kg is None:
        return None, False
    grams = attempt.filament_used_g
    estimated = grams is None
    if estimated and attempt.state == PrintJobState.COMPLETED:
        grams = rates.slicer_grams
    if grams is None:
        return None, False
    return Decimal(str(grams)) * Decimal(str(rates.material_per_kg)) / 1000, estimated


def compose_attempt(
    attempt: ProductionAttempt,
    energy_mwh: int | None,
    *,
    energy_estimated: bool,
    lines: Sequence[ExpenseLine] = (),
    manual: ManualAmounts | None = None,
    scheduled: bool = False,
    scheduled_amount: Decimal | None = None,
) -> AttemptCharge:
    assert attempt.id is not None
    rates = (
        JobCostRates.model_validate(attempt.production_rates)
        if attempt.production_rates
        else None
    )
    receipt = (
        JobProductionCost.model_validate(attempt.production_cost)
        if attempt.production_cost
        else None
    )
    manual = manual or ManualAmounts()
    currencies = {
        value
        for value in (
            rates.currency if rates else None,
            receipt.currency if receipt else None,
            manual.currency,
        )
        if value
    }
    if len(currencies) > 1:
        raise OperationError("currency_mismatch", kind=ErrorKind.CONFLICT)
    currency = next(iter(currencies), None)
    if not currency:
        return AttemptCharge(
            attempt.id,
            0,
            None,
            None,
            False,
            ("currency",),
            {"energy_mwh": energy_mwh, "subtotal": None},
        )
    material, estimated = _material(attempt, rates, receipt)
    if manual.material is not None:
        material, estimated = manual.material, False
    seconds, estimated_time = _duration(attempt, rates)
    machine = manual.machine
    electricity = manual.electricity
    combined = False
    if rates and rates.electricity_per_hour is not None:
        if machine is None and seconds is not None:
            hourly = Decimal(str(rates.machine_per_hour)) - Decimal(
                str(rates.electricity_per_hour)
            )
            machine = seconds * hourly / 3600
            estimated |= estimated_time
        if scheduled and electricity is None:
            electricity = scheduled_amount
            estimated |= energy_estimated
        elif (
            electricity is None
            and energy_mwh is not None
            and rates.electricity_per_kwh is not None
        ):
            electricity = (
                Decimal(energy_mwh)
                * Decimal(str(rates.electricity_per_kwh))
                / 1_000_000
            )
            estimated |= energy_estimated
    elif machine is None:
        # Legacy receipts have one indivisible machine charge. An operator must
        # explicitly replace that component before adding a separate energy cost.
        if receipt and receipt.machine is not None:
            machine = Decimal(str(receipt.machine))
            estimated |= receipt.estimated
        elif rates and seconds is not None:
            machine = seconds * Decimal(str(rates.machine_per_hour)) / 3600
            estimated = True
        combined = machine is not None
        if combined and electricity is not None:
            raise OperationError(
                "combined_machine_requires_replacement", kind=ErrorKind.CONFLICT
            )
    components = {"material": material, "machine": machine}
    if not combined:
        components["electricity"] = electricity
    missing = tuple(key for key, value in components.items() if value is None)
    if any(value is not None and value < 0 for value in components.values()):
        raise OperationError("invalid_attempt_component", kind=ErrorKind.UNPROCESSABLE)
    try:
        extra = compose_expenses(currency, ExpenseScope.ATTEMPT, lines)
        amounts = {
            key: Money.from_decimal(currency, value)
            for key, value in components.items()
            if value is not None
        }
        subtotal = Money(
            currency,
            sum(value.micros for value in amounts.values()) + extra.amount.micros,
        )
    except ValueError as exc:
        raise OperationError(
            "invalid_attempt_cost", kind=ErrorKind.UNPROCESSABLE
        ) from exc
    breakdown: dict[str, object] = {
        key: format(amounts[key].decimal, "f") if key in amounts else None
        for key in ("material", "machine", "electricity")
    }
    breakdown.update(
        combined_machine=combined,
        energy_mwh=energy_mwh,
        expenses=format(extra.amount.decimal, "f"),
        subtotal=format(subtotal.decimal, "f") if amounts or extra.lines else None,
        lines=[
            line.line.model_dump(mode="json")
            | {"total": format(line.amount.decimal, "f")}
            for line in extra.lines
        ],
    )
    return AttemptCharge(
        attempt.id,
        0,
        currency,
        subtotal.micros if not missing else None,
        estimated,
        missing,
        breakdown,
    )
