"""Close over each fact population before relating allocations to their owners."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from app.core.time import ensure_utc
from app.db.models.expense_catalog import ExpenseCategory
from app.db.models.types import PrintJobState
from app.modules.printing.energy.attribution import Source
from app.schemas.attempt_receipts import EnergySummary
from app.schemas.cost_lots import LotReceipt
from app.schemas.cost_reports import (
    AdjustmentReference,
    AttemptReference,
    AttemptTotals,
    CountCoverage,
    DeliveredTotals,
    EnergyTotal,
    LedgerKind,
    LedgerTotal,
    LotReport,
    ManufacturingTotals,
    ReportTotals,
    TimeCoverage,
)

from .facts import Attempt, Energy, Entry, known_sum, micro

OUTCOMES = (PrintJobState.COMPLETED, PrintJobState.FAILED, PrintJobState.CANCELLED)
LOSS_OUTCOMES = (PrintJobState.FAILED, PrintJobState.CANCELLED)


def energy_fact(summary: EnergySummary, possible_seconds: Decimal | None) -> Energy:
    window = summary.evidence.get("window")
    if isinstance(window, dict):
        start, end = window.get("start"), window.get("end")
        if isinstance(start, str) and isinstance(end, str):
            elapsed = ensure_utc(datetime.fromisoformat(end)) - ensure_utc(
                datetime.fromisoformat(start)
            )
            possible_seconds = micro(elapsed // timedelta(microseconds=1))

    def covered(name: str, ratio: float | None) -> Decimal | None:
        evidence = summary.evidence.get(name)
        if isinstance(evidence, dict):
            elapsed = evidence.get("covered_microseconds")
            if isinstance(elapsed, int):
                return micro(elapsed)
        return (
            possible_seconds * Decimal(str(ratio))
            if (possible_seconds is not None and ratio is not None)
            else None
        )

    return Energy(
        kwh=micro(summary.energy_mwh) if summary.energy_mwh is not None else None,
        source=summary.source,
        estimated=summary.estimated,
        requires_review=summary.requires_review,
        possible_seconds=possible_seconds,
        counter_seconds=covered("counter", summary.counter_coverage),
        power_seconds=covered("power", summary.power_coverage),
        tariff_version=summary.tariff_version,
    )


def energy_total(facts: Iterable[Energy]) -> EnergyTotal:
    eligible = valid = pending = 0
    known = measured = estimated = manual = None
    by_source: dict[Source, Decimal] = defaultdict(Decimal)
    for fact in facts:
        eligible += 1
        pending += fact.requires_review
        if fact.kwh is None:
            continue
        known = (known or Decimal(0)) + fact.kwh
        valid += not fact.requires_review
        if fact.source is not None:
            by_source[fact.source] += fact.kwh
        if fact.estimated:
            estimated = (estimated or Decimal(0)) + fact.kwh
        elif fact.source is Source.MANUAL:
            manual = (manual or Decimal(0)) + fact.kwh
        elif fact.source in (Source.MEASURED_COUNTER, Source.PROVIDER):
            measured = (measured or Decimal(0)) + fact.kwh

    return EnergyTotal(
        known_kwh=known,
        complete_kwh=known if valid == eligible else None,
        measured_kwh=measured,
        estimated_kwh=estimated,
        manual_kwh=manual,
        coverage=CountCoverage(n=valid, eligible=eligible),
        pending_review=pending,
        by_source=dict(sorted(by_source.items())),
    )


def _time_coverage(attempts: list[Attempt], *, counter: bool) -> TimeCoverage:
    windows = [
        (
            item.energy.possible_seconds,
            item.energy.counter_seconds if counter else item.energy.power_seconds,
        )
        for item in attempts
        if item.energy.possible_seconds is not None
    ]
    return TimeCoverage(
        observed_seconds=known_sum(observed for _, observed in windows),
        possible_seconds=known_sum(possible for possible, _ in windows),
        # A meter that observed no time saw nothing: only positive time counts
        # the print as covered, so the count agrees with the observed seconds.
        attempts=CountCoverage(
            n=sum(observed is not None and observed > 0 for _, observed in windows),
            eligible=len(windows),
        ),
    )


def attempt_totals(attempts: list[Attempt]) -> AttemptTotals:
    return AttemptTotals(
        energy=energy_total(item.energy for item in attempts),
        counter_coverage=_time_coverage(attempts, counter=True),
        power_coverage=_time_coverage(attempts, counter=False),
        known_cost=known_sum(item.known_cost for item in attempts),
        cost_coverage=CountCoverage(
            n=sum(item.complete_cost is not None for item in attempts),
            eligible=len(attempts),
        ),
        material_cost=known_sum(item.material_cost for item in attempts),
        material_coverage=CountCoverage(
            n=sum(item.material_cost is not None for item in attempts),
            eligible=len(attempts),
        ),
    )


def decimal_amount(value: object) -> Decimal | None:
    # Stored receipt money uses plain decimals. Validate the numeric shape
    # before allowing it to become a public amount or CSV field.
    if value is None:
        return None
    if not isinstance(value, (str, int, Decimal)):
        raise ValueError("Invalid frozen amount")
    amount = Decimal(value)
    if not amount.is_finite():
        raise ValueError("Invalid frozen amount")
    return amount


def attempt_components(
    breakdown: Mapping[str, object],
) -> Iterable[tuple[str, Decimal | None]]:
    if "material" not in breakdown:
        yield "unclassified", decimal_amount(breakdown.get("subtotal"))
        return
    yield "material", decimal_amount(breakdown.get("material"))
    combined = breakdown.get("combined_machine") is True
    yield (
        "combined_machine" if combined else "machine",
        decimal_amount(breakdown.get("machine")),
    )
    if not combined:
        yield "electricity", decimal_amount(breakdown.get("electricity"))
    lines = breakdown.get("lines")
    if isinstance(lines, list):
        for line in lines:
            category = ExpenseCategory(line["category"]).value
            yield category, decimal_amount(line["total"])


def attempt_material(breakdown: Mapping[str, object]) -> Decimal | None:
    """What the ledger's material entries of one attempt add up to."""
    return known_sum(
        amount
        for category, amount in attempt_components(breakdown)
        if category == "material"
    )


def attempt_entries(item: Attempt, breakdown: Mapping[str, object]) -> Iterable[Entry]:
    if item.currency is None:
        return
    for line_id, (category, amount) in enumerate(attempt_components(breakdown), 1):
        yield Entry(
            kind="attempt",
            owner_id=item.ref.attempt_id,
            revision=item.ref.receipt_version,
            line_id=line_id,
            effective_at=item.finished_at,
            currency=item.currency,
            category=category,
            technical_amount=amount,
            state=item.receipt_state.value if item.receipt_state else "pending",
            source="receipt" if item.ref.receipt_id is not None else "pending",
            estimated=item.estimated_cost,
            receipt_id=item.ref.receipt_id,
        )


@dataclass(slots=True)
class Manufacturing:
    lot_count: int = 0
    produced_units: int = 0
    accepted_units: int = 0
    rejected_units: int = 0
    costs: list[Decimal] = field(default_factory=list)
    categories: dict[str, Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    loss_costs: list[Decimal] = field(default_factory=list)
    failed_costs: list[Decimal] = field(default_factory=list)
    failed_count: int = 0
    energies: list[Energy] = field(default_factory=list)

    def add(
        self, lot: LotReceipt, energy: list[Energy], categories: dict[str, Decimal]
    ) -> None:
        assert lot.total is not None
        assert lot.accepted_units is not None and lot.produced_units is not None
        assert lot.rejected_units is not None
        self.lot_count += 1
        self.produced_units += lot.produced_units
        self.accepted_units += lot.accepted_units
        self.rejected_units += lot.rejected_units
        self.costs.append(Decimal(lot.total))
        if lot.loss:
            self.loss_costs.append(Decimal(lot.total))
        states = {
            attempt.attempt_id: attempt.state for attempt in lot.evidence.attempts
        }
        for charge in lot.attempts:
            if states[charge.attempt_id] in LOSS_OUTCOMES:
                self.failed_count += 1
                if charge.total is not None:
                    self.failed_costs.append(Decimal(charge.total))
        self.energies.extend(energy)
        for category, amount in categories.items():
            self.categories[category] += amount

    def totals(self) -> ManufacturingTotals:
        energy = energy_total(self.energies)
        # One ratio is interpretable only across a complete population from
        # one quality class. The source subtotals remain available otherwise.
        comparable = (
            sum(
                amount is not None
                for amount in (
                    energy.measured_kwh,
                    energy.estimated_kwh,
                    energy.manual_kwh,
                )
            )
            == 1
        )
        return ManufacturingTotals(
            lot_count=self.lot_count,
            produced_units=Decimal(self.produced_units),
            accepted_units=Decimal(self.accepted_units),
            rejected_units=Decimal(self.rejected_units),
            technical_cost=known_sum(self.costs),
            by_category=dict(sorted(self.categories.items())),
            loss_lot_count=len(self.loss_costs),
            loss_lot_cost=known_sum(self.loss_costs),
            failed_attempt_cost=known_sum(self.failed_costs),
            failed_attempt_count=self.failed_count,
            energy=energy,
            kwh_per_accepted_unit=(
                energy.complete_kwh / self.accepted_units
                if comparable
                and energy.complete_kwh is not None
                and self.accepted_units
                else None
            ),
        )


def lot_reference(
    lot: LotReceipt, version: int, categories: dict[str, Decimal]
) -> tuple[LotReport, list[Energy]]:
    refs: list[AttemptReference] = []
    energy: list[Energy] = []
    evidence = {attempt.attempt_id: attempt for attempt in lot.evidence.attempts}
    for charge in lot.attempts:
        attempt = evidence[charge.attempt_id]
        receipt_id = charge.breakdown.get("receipt_id")
        refs.append(
            AttemptReference(
                attempt_id=charge.attempt_id,
                job_id=None,
                historical_job_id=attempt.historical_job_id,
                receipt_id=receipt_id if isinstance(receipt_id, int) else None,
                receipt_version=charge.version if charge.version > 0 else None,
            )
        )
        snapshot = charge.breakdown.get("energy")
        energy.append(
            energy_fact(EnergySummary.model_validate(snapshot), None)
            if snapshot is not None
            else Energy()
        )

    subtotal = Manufacturing()
    subtotal.add(lot, energy, categories)
    return LotReport(
        lot_id=lot.id,
        receipt_version=version,
        closed_at=lot.closed_at,
        attempts=refs,
        totals=subtotal.totals(),
    ), energy


def ledger_total(entries: Iterable[Entry]) -> LedgerTotal:
    group = list(entries)
    return LedgerTotal(
        entry_count=len(group),
        technical_amount=known_sum(item.technical_amount for item in group),
        posted_amount=known_sum(item.posted_amount for item in group),
        unknown_entries=sum(
            item.technical_amount is None and item.posted_amount is None
            for item in group
        ),
    )


@dataclass(slots=True)
class Group:
    attempts: list[Attempt] = field(default_factory=list)
    manufacturing: Manufacturing = field(default_factory=Manufacturing)
    deliveries: list[DeliveredTotals] = field(default_factory=list)
    adjustments: list[AdjustmentReference] = field(default_factory=list)
    entries: list[Entry] = field(default_factory=list)

    def totals(self) -> ReportTotals:
        postings: dict[LedgerKind, list[Entry]] = defaultdict(list)
        categories: dict[str, Decimal] = defaultdict(Decimal)
        for entry in self.entries:
            postings[entry.kind].append(entry)
        for delivery in self.deliveries:
            for category, value in delivery.by_category.items():
                categories[category] += value
        return ReportTotals(
            attempts=attempt_totals(self.attempts),
            by_outcome={
                outcome: attempt_totals(
                    [item for item in self.attempts if item.state is outcome]
                )
                for outcome in OUTCOMES
            },
            manufacturing=self.manufacturing.totals(),
            delivered=DeliveredTotals(
                shipments=len(self.deliveries),
                units=sum((item.units for item in self.deliveries), Decimal(0)),
                posted_cost=known_sum(item.posted_cost for item in self.deliveries),
                by_category=dict(sorted(categories.items())),
            ),
            adjustments=ledger_total(postings["credit"]),
            returned_units=sum(
                (item.returned_units for item in self.adjustments), Decimal(0)
            ),
            restocked_units=sum(
                (item.restocked_units for item in self.adjustments), Decimal(0)
            ),
            period_expenses=ledger_total(postings["period"]),
            ledger={
                kind: ledger_total(entries)
                for kind, entries in sorted(postings.items())
                if entries
            },
        )
