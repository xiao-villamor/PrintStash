"""Calculate reproducible production costs from saved input snapshots."""

from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import overload

from sqlmodel import Session

from app.core.time import ensure_utc
from app.db.models import (
    File,
    Printer,
    PrinterProfile,
    PrintJob,
    PrintJobState,
)
from app.db.models.production_attempts import ProductionAttempt
from app.modules.administration import runtime_config
from app.modules.printing.costing import (
    cost_profiles,
    filament_rate_for_job,
    job_metadata,
)
from app.modules.printing.expenses import budgets
from app.modules.printing.print_durations import elapsed_seconds
from app.schemas.production_costing import (
    BudgetPieceCosts,
    JobCostRates,
    JobProductionCost,
    PieceCosts,
    PrinterExpenses,
    ProductionEstimate,
    ProjectedCost,
    VersionedProductionEstimate,
)


def _machine_rates(
    expenses: PrinterExpenses,
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    lifetime = Decimal(str(expenses.lifetime_hours))
    return (
        Decimal(str(expenses.acquisition_cost)) / lifetime,
        Decimal(str(expenses.lifetime_maintenance)) / lifetime,
        Decimal(str(expenses.power_watts))
        / 1000
        * Decimal(str(expenses.electricity_per_kwh)),
        Decimal(str(expenses.extra_per_hour)),
    )


def _rounded(amount: Decimal) -> float:
    return float(amount.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


@overload
def piece_costs(estimate: VersionedProductionEstimate) -> BudgetPieceCosts: ...


@overload
def piece_costs(estimate: ProductionEstimate) -> PieceCosts: ...


def piece_costs(estimate: ProductionEstimate) -> PieceCosts:
    material = sum(
        (
            Decimal(str(line.grams)) * Decimal(str(line.cost_per_kg)) / 1000
            for line in estimate.materials
        ),
        start=Decimal(0),
    )
    amortization = maintenance = electricity = extra = Decimal(0)
    failure_rate = Decimal(0)
    if estimate.printer is not None:
        hours = Decimal(str(estimate.print_minutes)) / 60
        expenses = estimate.printer.expenses
        failure_rate = Decimal(str(expenses.failure_rate_percent)) / 100
        acquisition_rate, maintenance_rate, electricity_rate, extra_rate = (
            _machine_rates(expenses)
        )
        amortization = acquisition_rate * hours
        maintenance = maintenance_rate * hours
        electricity = electricity_rate * hours
        extra = extra_rate * hours
    run_cost = material + amortization + maintenance + electricity + extra
    breakdown = {
        "material": _rounded(material / estimate.pieces),
        "amortization": _rounded(amortization / estimate.pieces),
        "maintenance": _rounded(maintenance / estimate.pieces),
        "electricity": _rounded(electricity / estimate.pieces),
        "extra": _rounded(extra / estimate.pieces),
    }
    if isinstance(estimate, VersionedProductionEstimate):
        # Apply the failure provision to the entire repeatable run,
        # including attempt expenses, then adds nonrepeatable expenses once.
        quote = budgets.quote(estimate, run_cost, failure_rate)
        return BudgetPieceCosts(
            **breakdown,
            reprints=_rounded(quote.failure_provision / estimate.pieces),
            production=_rounded(quote.cost_per_piece),
            price_before_tax=_rounded(quote.price_before_tax / estimate.pieces),
            profit=_rounded(quote.margin / estimate.pieces),
            tax=_rounded(quote.tax / estimate.pieces),
            final_price=_rounded(quote.final_price / estimate.pieces),
            budget=quote,
        )
    attempt = run_cost / estimate.pieces
    reprints = attempt * failure_rate / (1 - failure_rate)
    production = attempt + reprints
    price = production / (1 - Decimal(str(estimate.pricing.margin_percent)) / 100)
    tax = price * Decimal(str(estimate.pricing.tax_percent)) / 100
    return PieceCosts(
        **breakdown,
        reprints=_rounded(reprints),
        production=_rounded(production),
        price_before_tax=_rounded(price),
        profit=_rounded(price - production),
        tax=_rounded(tax),
        final_price=_rounded(price + tax),
    )


def projected_cost(
    *,
    currency: str,
    expenses: PrinterExpenses | None,
    seconds: float,
    grams: float,
    cost_per_kg: float | None,
    extra_materials: tuple[tuple[float, float | None], ...] = (),
) -> ProjectedCost:
    material: Decimal | None = Decimal(0)
    for weight, rate in ((grams, cost_per_kg), *extra_materials):
        if not weight:
            continue
        if rate is None:
            material = None
            break
        material += Decimal(str(weight)) * Decimal(str(rate)) / 1000
    electricity = energy = total = machine = allowance = None
    if expenses is not None:
        hours = Decimal(str(seconds)) / 3600
        purchase, maintenance, power, extra = _machine_rates(expenses)
        machine_expense = hours * (purchase + maintenance + extra)
        machine = _rounded(machine_expense)
        electricity = _rounded(hours * power)
        energy = float(hours * Decimal(str(expenses.power_watts)) / 1000)
        if material is not None:
            yield_fraction = 1 - Decimal(str(expenses.failure_rate_percent)) / 100
            subtotal = material + machine_expense + hours * power
            allowance = _rounded(subtotal / yield_fraction - subtotal)
            total = _rounded(subtotal / yield_fraction)
    return ProjectedCost(
        currency=currency,
        material=_rounded(material) if material is not None else None,
        electricity=electricity,
        energy_kwh=energy,
        machine=machine,
        failure_allowance=allowance,
        total=total,
    )


def launch_job_cost(
    session: Session, printer: Printer, job: PrintJob, file: File | None
) -> None:
    job.production_rates, job.production_cost = job_cost_snapshot(
        session, printer, job, file
    )


def _printer_expenses(session: Session, printer: Printer) -> PrinterExpenses | None:
    if printer.cost_profile_id is None:
        return None
    profile = session.get(PrinterProfile, printer.cost_profile_id)
    if profile is None or profile.expenses is None:
        return None
    return PrinterExpenses.model_validate(profile.expenses)


def printer_power_watts(session: Session, printer: Printer) -> float | None:
    """The average draw saved in the printer's cost profile, if it has one."""
    expenses = _printer_expenses(session, printer)
    return expenses.power_watts if expenses is not None else None


def printer_hourly_cost(session: Session, printer: Printer) -> Decimal | None:
    expenses = _printer_expenses(session, printer)
    return (
        sum(_machine_rates(expenses), start=Decimal(0))
        if expenses is not None
        else None
    )


def job_cost_snapshot(
    session: Session, printer: Printer, job: PrintJob, file: File | None
) -> tuple[dict | None, dict | None]:
    expenses = _printer_expenses(session, printer)
    if expenses is None:
        return None, None
    machine_rates = _machine_rates(expenses)
    hourly = sum(machine_rates)
    metadata = job_metadata(session, job, file)
    rate = filament_rate_for_job(
        cost_profiles(session), metadata, job.spool_filament_id
    )
    weight = metadata.filament_weight_g if metadata is not None else None
    if (
        rate is None
        and metadata is not None
        and metadata.filament_cost is not None
        and weight
    ):
        rate = metadata.filament_cost * 1000 / weight
    rates = JobCostRates(
        currency=runtime_config.currency(session),
        machine_per_hour=float(hourly),
        material_per_kg=rate,
        slicer_seconds=metadata.estimated_time_s if metadata is not None else None,
        slicer_grams=weight,
        electricity_per_hour=float(machine_rates[2]),
        electricity_per_kwh=float(expenses.electricity_per_kwh),
        power_watts=expenses.power_watts,
    )
    return (
        rates.model_dump(),
        _job_receipt(rates, rates.slicer_seconds, rates.slicer_grams, estimated=True),
    )


def _machine_cost(
    rates: JobCostRates, seconds: int, energy_kwh: float | None
) -> Decimal:
    """Machine time at the frozen hourly rate.

    With measured energy and a snapshot that separates electricity, the
    estimated electricity share (power rating times hours) is replaced by
    the measured kWh at the frozen price.
    """
    hours = Decimal(seconds) / 3600
    hourly = Decimal(str(rates.machine_per_hour))
    if (
        energy_kwh is None
        or rates.electricity_per_hour is None
        or rates.electricity_per_kwh is None
    ):
        return hours * hourly
    return hours * (hourly - Decimal(str(rates.electricity_per_hour))) + Decimal(
        str(energy_kwh)
    ) * Decimal(str(rates.electricity_per_kwh))


def _job_receipt(
    rates: JobCostRates,
    seconds: int | None,
    grams: float | None,
    *,
    estimated: bool,
    energy_kwh: float | None = None,
) -> dict | None:
    machine = _machine_cost(rates, seconds, energy_kwh) if seconds is not None else None
    material = (
        Decimal(str(grams)) * Decimal(str(rates.material_per_kg)) / 1000
        if grams is not None and rates.material_per_kg is not None
        else None
    )
    if machine is None and material is None:
        return None
    return JobProductionCost(
        currency=rates.currency,
        machine=_rounded(machine) if machine is not None else None,
        material=_rounded(material) if material is not None else None,
        total=_rounded((machine or Decimal(0)) + (material or Decimal(0))),
        estimated=estimated,
    ).model_dump()


def restore_launch_cost(job: PrintJob) -> None:
    """Rebuild the provisional receipt from the original frozen rates."""
    if job.production_rates is None:
        return
    rates = JobCostRates.model_validate(job.production_rates)
    job.production_cost = _job_receipt(
        rates, rates.slicer_seconds, rates.slicer_grams, estimated=True
    )


def remember_last_seen(job: PrintJob) -> None:
    """Keep when a print was last seen, before its row says when it vanished."""
    if job.production_rates is not None:
        job.production_rates = {
            **job.production_rates,
            "last_seen_printing": ensure_utc(job.updated_at).isoformat(),
        }


def last_seen(job: PrintJob) -> datetime:
    rates = (
        JobCostRates.model_validate(job.production_rates)
        if job.production_rates is not None
        else None
    )
    if rates is not None and rates.last_seen_printing is not None:
        return rates.last_seen_printing
    return job.finished_at or job.updated_at


def leave_out(job: PrintJob, stopped: timedelta) -> None:
    """Do not charge the machine for a time in which the print stood still."""
    if job.production_rates is None or not stopped:
        return
    rates = JobCostRates.model_validate(job.production_rates)
    job.production_rates = {
        **job.production_rates,
        "stopped_seconds": rates.stopped_seconds + round(stopped.total_seconds()),
        "last_seen_printing": None,
    }


def forget_last_seen(job: PrintJob) -> None:
    """Drop when a print was last seen, once its end itself is known."""
    if job.production_rates is not None and "last_seen_printing" in (
        job.production_rates
    ):
        job.production_rates = {**job.production_rates, "last_seen_printing": None}


def _unseen_since(job: PrintJob, rates: JobCostRates) -> datetime | None:
    """When PrintStash last saw a print whose end it did not see."""
    return None if job.finish_time_known else rates.last_seen_printing


def _elapsed(job: PrintJob, rates: JobCostRates) -> int | None:
    """The time a print is known to have taken, without the time it stood still.

    A print that stopped early took no slicer estimate either. Without a known end
    it counts until it was last seen.
    """
    if job.started_at is None or job.finished_at is None:
        return None
    if job.state is PrintJobState.COMPLETED:
        seconds = (
            elapsed_seconds(job.started_at, job.finished_at)
            if job.elapsed_known
            else None
        )
    else:
        end = ensure_utc(job.finished_at)
        if (seen := _unseen_since(job, rates)) is not None:
            end = min(end, ensure_utc(seen))
        seconds = max(0, int((end - ensure_utc(job.started_at)).total_seconds()))
    return None if seconds is None else max(0, seconds - rates.stopped_seconds)


def finish_job_cost(job: PrintJob) -> None:
    if job.production_rates is None:
        return
    rates = JobCostRates.model_validate(job.production_rates)
    seconds = job.actual_duration_s
    grams = job.filament_used_g
    estimated_time = seconds is None or rates.stopped_seconds > 0
    estimated_material = grams is None
    if seconds is None:
        seconds = _elapsed(job, rates)
        if rates.stopped_seconds and _unseen_since(job, rates) is None:
            job.actual_duration_s = seconds
        if seconds is None and job.state is PrintJobState.COMPLETED:
            seconds = rates.slicer_seconds
    if grams is None and rates.slicer_grams is not None:
        if job.state is PrintJobState.COMPLETED:
            grams = rates.slicer_grams
        elif 0 < job.progress < 1:
            grams = rates.slicer_grams * job.progress
    job.production_cost = _job_receipt(
        rates,
        seconds,
        grams,
        energy_kwh=job.energy_kwh,
        estimated=(estimated_time and seconds is not None)
        or (
            estimated_material
            and grams is not None
            and rates.material_per_kg is not None
        ),
    )


def recost_attempt(attempt: ProductionAttempt) -> None:
    """Replace what was estimated for a past attempt by what was measured since."""
    if attempt.production_rates is None:
        return
    measured = _job_receipt(
        JobCostRates.model_validate(attempt.production_rates),
        attempt.actual_duration_s,
        attempt.filament_used_g,
        energy_kwh=attempt.energy_kwh,
        estimated=False,
    )
    if measured is None:
        return
    cost = JobProductionCost.model_validate(measured)
    if attempt.production_cost is not None and None in (cost.machine, cost.material):
        before = JobProductionCost.model_validate(attempt.production_cost)
        cost.machine = before.machine if cost.machine is None else cost.machine
        cost.material = before.material if cost.material is None else cost.material
        cost.total = round((cost.machine or 0) + (cost.material or 0), 4)
        cost.estimated = before.estimated
    attempt.production_cost = cost.model_dump()
