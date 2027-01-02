"""Bounded SQL snapshot of durable report sources, independent of analytics."""

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import TypeAdapter
from sqlalchemy import func, or_
from sqlalchemy import select as sql_select
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import User
from app.db.models.attempt_receipts import AttemptReceipt, ReceiptState
from app.db.models.cost_lots import CostLot, LotState
from app.db.models.energy import (
    EnergyBinding,
    EnergyConnection,
    EnergyReading,
    Quantity,
)
from app.db.models.expense_catalog import ExpensePeriod, ExpensePeriodLine
from app.db.models.production_attempts import TERMINAL, ProductionAttempt
from app.db.models.shipments import Shipment, ShipmentAction, ShipmentRevision
from app.db.scopes import live
from app.db.transactions import read_snapshot
from app.modules.printing.production_attempts import attempt_outcome
from app.schemas.attempt_receipts import ReceiptRead
from app.schemas.cost_lots import LotExpenseRead, LotReceipt
from app.schemas.cost_reports import (
    MAX_DETAIL_ROWS,
    MAX_READINGS,
    MAX_SOURCE_ROWS,
    AdjustmentReference,
    AttemptReference,
    AttemptReport,
    CostReport,
    CostReportQuery,
    LotReport,
    PeriodReference,
    ReportCut,
    ReportDay,
    ReportLimits,
    ShipmentReport,
)
from app.schemas.expense_catalog import ExpenseCopy
from app.schemas.shipments import ShipmentRead

from .delivery import Delivery
from .facts import Attempt, Energy, Entry, Position, Reading, micro
from .projection import (
    Group,
    attempt_components,
    attempt_entries,
    attempt_material,
    decimal_amount,
    energy_fact,
    lot_reference,
)

_EXPENSE_COPY = TypeAdapter(ExpenseCopy)


def too_large(code: str, limit: int) -> OperationError:
    return OperationError(code, kind=ErrorKind.TOO_LARGE, capacity={"limit": limit})


@dataclass(frozen=True, slots=True)
class Snapshot:
    report: CostReport
    entries: list[Entry]
    positions: list[Position]
    readings: list[Reading]


@dataclass(slots=True)
class _Report:
    cut: ReportCut
    zone: ZoneInfo
    overall: Group = field(default_factory=Group)
    days: dict[date, Group] = field(default_factory=lambda: defaultdict(Group))
    lots: list[LotReport] = field(default_factory=list)
    shipments: list[ShipmentReport] = field(default_factory=list)
    periods: dict[int, PeriodReference] = field(default_factory=dict)
    positions: list[Position] = field(default_factory=list)
    source_rows: int = 0
    detail_rows: int = 0

    @property
    def source_limit(self) -> int:
        return MAX_SOURCE_ROWS - self.source_rows + 1

    def source_row(self) -> None:
        self.source_rows += 1
        if self.source_rows > MAX_SOURCE_ROWS:
            raise too_large("cost_report_source_limit", MAX_SOURCE_ROWS)

    def detail_row(self) -> None:
        self.detail_rows += 1
        if self.detail_rows > MAX_DETAIL_ROWS:
            raise too_large("cost_report_detail_limit", MAX_DETAIL_ROWS)

    def groups(self, at: datetime) -> tuple[Group, Group]:
        return self.overall, self.days[at.astimezone(self.zone).date()]

    def entry(self, entry: Entry) -> None:
        self.detail_row()
        for group in self.groups(entry.effective_at):
            group.entries.append(entry)

    def position(self, position: Position) -> None:
        self.detail_row()
        self.positions.append(position)

    def result(self, readings: list[Reading]) -> Snapshot:
        report = CostReport(
            cut=self.cut,
            limits=ReportLimits(),
            totals=self.overall.totals(),
            days=[
                ReportDay(day=day, **group.totals().model_dump())
                for day, group in sorted(self.days.items())
            ],
            attempts=[_attempt_report(row) for row in self.overall.attempts],
            lots=self.lots,
            shipments=self.shipments,
            adjustments=self.overall.adjustments,
            periods=list(self.periods.values()),
        )
        return Snapshot(
            report,
            self.overall.entries,
            self.positions,
            readings,
        )


def _attempt_report(item: Attempt) -> AttemptReport:
    return AttemptReport(
        **item.ref.model_dump(),
        printer_id=item.printer_id,
        state=item.state,
        started_at=item.started_at,
        finished_at=item.finished_at,
        receipt_state=item.receipt_state,
        currency=item.currency,
        known_cost=item.known_cost,
        complete_cost=item.complete_cost,
        material_cost=item.material_cost,
        estimated_cost=item.estimated_cost,
        missing=item.missing,
        energy_kwh=item.energy.kwh,
        energy_source=item.energy.source,
        energy_estimated=item.energy.estimated,
        energy_requires_review=item.energy.requires_review,
        possible_seconds=item.energy.possible_seconds,
        counter_seconds=item.energy.counter_seconds,
        power_seconds=item.energy.power_seconds,
        tariff_version=item.energy.tariff_version,
    )


def _require_admin(session: Session, actor: User) -> None:
    exists = session.exec(
        select(col(User.id)).where(
            User.id == actor.id,
            User.auth_version == actor.auth_version,
            User.is_superuser,
            User.is_active,
            live(User),
        )
    ).one_or_none()
    if exists is None:
        raise OperationError("admin_required", kind=ErrorKind.FORBIDDEN)


def _naive(at: datetime) -> datetime:
    return ensure_utc(at).replace(tzinfo=None)


def _attempts(session: Session, report: _Report) -> None:
    cut = report.cut
    attempt = ProductionAttempt
    receipt = AttemptReceipt
    # Match the latest revision before checking currency. Filtering inside
    # this lookup could revive a superseded receipt from another currency.
    latest = (
        select(col(receipt.id))
        .where(
            receipt.attempt_id == col(attempt.id),
            receipt.created_at <= _naive(cut.as_of),
        )
        .order_by(col(receipt.version).desc())
        .limit(1)
        .correlate(attempt)
        .scalar_subquery()
    )
    query = (
        sql_select(
            col(attempt.id),
            col(attempt.job_id),
            col(attempt.historical_job_id),
            col(attempt.printer_id),
            col(attempt.started_at),
            col(attempt.finished_at),
            col(attempt.state),
            col(attempt.error),
            receipt,
        )
        .select_from(attempt)
        .outerjoin(receipt, col(receipt.id) == latest)
        .where(
            col(attempt.finished_at) >= _naive(cut.start),
            col(attempt.finished_at) < _naive(cut.end),
            col(attempt.finished_at) <= _naive(cut.as_of),
            col(attempt.created_at) <= _naive(cut.as_of),
            col(attempt.state).in_(TERMINAL),
            or_(col(receipt.currency).is_(None), col(receipt.currency) == cut.currency),
        )
        .order_by(col(attempt.finished_at), col(attempt.id))
        .limit(report.source_limit)
        .execution_options(yield_per=32)
    )
    for (
        attempt_id,
        job_id,
        historical_id,
        printer_id,
        started,
        finished,
        state,
        error,
        saved,
    ) in session.execute(query):
        report.source_row()
        assert attempt_id is not None and finished is not None
        snapshot = (
            ReceiptRead.model_validate(saved.snapshot) if saved is not None else None
        )
        possible = (
            micro((finished - started) // timedelta(microseconds=1))
            if started is not None and finished > started
            else None
        )
        energy = (
            energy_fact(snapshot.energy, possible)
            if snapshot
            else Energy(possible_seconds=possible)
        )
        breakdown = snapshot.breakdown if snapshot else {}
        receipt_state = saved.state if saved is not None else None
        currency = saved.currency if saved is not None else None
        known = decimal_amount(breakdown.get("subtotal"))
        missing = tuple(snapshot.missing) if snapshot else ("receipt",)
        if receipt_state is ReceiptState.INCOMPLETE:
            missing += ("archived",)
        item = Attempt(
            ref=AttemptReference(
                attempt_id=attempt_id,
                job_id=job_id,
                historical_job_id=historical_id,
                receipt_id=saved.id if saved is not None else None,
                receipt_version=saved.version if saved is not None else None,
            ),
            printer_id=printer_id,
            state=attempt_outcome(state, error),
            started_at=ensure_utc(started) if started is not None else None,
            finished_at=ensure_utc(finished),
            currency=currency,
            receipt_state=receipt_state,
            known_cost=known,
            complete_cost=(
                micro(saved.total_micros)
                if saved is not None and saved.total_micros is not None and not missing
                else None
            ),
            material_cost=attempt_material(breakdown),
            estimated_cost=snapshot.estimated if snapshot else False,
            missing=missing,
            energy=energy,
        )
        for group in report.groups(item.finished_at):
            group.attempts.append(item)
        for entry in attempt_entries(item, breakdown):
            report.entry(entry)


def _lots(session: Session, report: _Report) -> None:
    cut = report.cut
    query = (
        select(CostLot.version, CostLot.receipt)
        .where(
            CostLot.currency == cut.currency,
            CostLot.state == LotState.CLOSED,
            col(CostLot.closed_at) >= _naive(cut.start),
            col(CostLot.closed_at) < _naive(cut.end),
            col(CostLot.closed_at) <= _naive(cut.as_of),
        )
        .order_by(col(CostLot.closed_at), col(CostLot.id))
        .limit(report.source_limit)
        .execution_options(yield_per=32)
    )
    for version, data in session.exec(query):
        report.source_row()
        lot = LotReceipt.model_validate(data)
        categories: dict[str, Decimal] = defaultdict(Decimal)
        for attempt in lot.attempts:
            report.detail_row()  # Each frozen attempt becomes a summary reference.
            for category, amount in attempt_components(attempt.breakdown):
                if amount is not None:
                    categories[category] += amount
        extras: tuple[
            tuple[Literal["lot", "piece"], tuple[LotExpenseRead, ...]], ...
        ] = (
            ("lot", lot.lot_lines),
            ("piece", lot.piece_lines),
        )
        for kind, lines in extras:
            for position, line in enumerate(lines, start=1):
                category, amount = line.line.category.value, decimal_amount(line.amount)
                assert amount is not None
                categories[category] += amount
                report.entry(
                    Entry(
                        kind=kind,
                        owner_id=lot.id,
                        revision=version,
                        line_id=position,
                        effective_at=lot.closed_at,
                        currency=lot.currency,
                        category=category,
                        technical_amount=amount,
                        state="closed",
                        calculation_version=lot.calculation_version,
                    )
                )
        assert lot.total is not None
        remainder = Decimal(lot.total) - sum(categories.values())
        if remainder < 0:
            raise ValueError("Frozen manufacturing components exceed receipt total")
        if remainder:
            categories["unclassified"] += remainder
        reference, energy = lot_reference(lot, version, categories)
        report.lots.append(reference)
        for group in report.groups(lot.closed_at):
            group.manufacturing.add(lot, energy, categories)


def _record_dispatch(report: _Report, dispatch: Delivery) -> None:
    positions: list[Position] = []
    for entry, position in dispatch.postings(kind="delivery"):
        report.position(position)
        positions.append(position)
        if entry is not None:
            report.entry(entry)
    shipment = dispatch.reference(positions)
    report.shipments.append(shipment)
    for group in report.groups(dispatch.effective_at):
        group.deliveries.append(shipment.totals)


def _record_adjustment(report: _Report, adjustment: Delivery) -> None:
    positions: list[Position] = []
    if adjustment.row.change.operation is ShipmentAction.CREDIT:
        for entry, position in adjustment.postings(kind="credit"):
            report.position(position)
            positions.append(position)
            if entry is not None:
                report.entry(entry)
    else:
        for position in adjustment.returns():
            report.position(position)
            positions.append(position)
    reference: AdjustmentReference = adjustment.adjustment(positions)
    for group in report.groups(adjustment.effective_at):
        group.adjustments.append(reference)


def _shipments(session: Session, report: _Report) -> None:
    cut = report.cut
    revision = ShipmentRevision
    dispatches = (
        select(revision.receipt)
        .select_from(revision)
        .join(Shipment, col(Shipment.id) == col(revision.shipment_id))
        .where(
            Shipment.currency == cut.currency,
            revision.operation == ShipmentAction.DISPATCH,
            col(Shipment.dispatched_at) >= _naive(cut.start),
            col(Shipment.dispatched_at) < _naive(cut.end),
            col(Shipment.dispatched_at) <= _naive(cut.as_of),
        )
        .order_by(
            col(Shipment.dispatched_at),
            col(revision.shipment_id),
            col(revision.version),
        )
        .limit(report.source_limit)
        .execution_options(yield_per=32)
    )
    for data in session.exec(dispatches):
        report.source_row()
        row = ShipmentRead.model_validate(data)
        assert row.dispatched_at is not None
        _record_dispatch(report, Delivery(row, ensure_utc(row.dispatched_at)))

    # Shipment revisions use UTC JSON ("Z") without a separate effective
    # timestamp on the revision row. Strip Z so fractional seconds sort
    # correctly against whole seconds on both supported SQL engines.
    effective = func.replace(
        col(revision.receipt)["change"]["created_at"].as_string(), "Z", ""
    )
    adjustments = (
        select(revision.receipt)
        .select_from(revision)
        .join(Shipment, col(Shipment.id) == col(revision.shipment_id))
        .where(
            Shipment.currency == cut.currency,
            col(revision.operation).in_((ShipmentAction.RETURN, ShipmentAction.CREDIT)),
            effective >= _naive(cut.start).isoformat(),
            effective < _naive(cut.end).isoformat(),
            effective <= _naive(cut.as_of).isoformat(),
        )
        .order_by(effective, col(revision.shipment_id), col(revision.version))
        .limit(report.source_limit)
        .execution_options(yield_per=32)
    )
    for data in session.exec(adjustments):
        report.source_row()
        row = ShipmentRead.model_validate(data)
        _record_adjustment(report, Delivery(row, ensure_utc(row.change.created_at)))


def _periods(session: Session, report: _Report) -> None:
    cut = report.cut
    query = (
        select(ExpensePeriod, ExpensePeriodLine)
        .join(
            ExpensePeriodLine, col(ExpensePeriodLine.period_id) == col(ExpensePeriod.id)
        )
        .where(
            ExpensePeriod.currency == cut.currency,
            col(ExpensePeriod.effective_at) >= _naive(cut.start),
            col(ExpensePeriod.effective_at) < _naive(cut.end),
            col(ExpensePeriod.created_at) <= _naive(cut.as_of),
            col(ExpensePeriod.effective_at) <= _naive(cut.as_of),
        )
        .order_by(
            col(ExpensePeriod.effective_at),
            col(ExpensePeriod.id),
            col(ExpensePeriodLine.position),
        )
        .limit(report.source_limit)
        .execution_options(yield_per=32)
    )
    for period, line in session.exec(query):
        report.source_row()
        effective_at = ensure_utc(period.effective_at)
        if line.period_id not in report.periods:
            report.periods[line.period_id] = PeriodReference(
                period_id=line.period_id,
                effective_at=effective_at,
                technical_amount=micro(period.total_micros),
            )
        evidence = _EXPENSE_COPY.validate_python(line.evidence)
        report.entry(
            Entry(
                kind="period",
                owner_id=line.period_id,
                revision=1,
                line_id=line.position,
                effective_at=effective_at,
                currency=period.currency,
                category=evidence.line.category.value,
                technical_amount=micro(line.amount_micros),
                currency_exponent=period.currency_exponent,
                state="posted",
                source=evidence.source,
                calculation_version=period.calculation_version,
            )
        )


def _readings(session: Session, cut: ReportCut) -> Iterator[Reading]:
    reading = EnergyReading
    binding = EnergyBinding
    query = (
        sql_select(
            col(reading.id),
            col(reading.binding_id),
            col(binding.printer_id),
            col(EnergyConnection.provider),
            col(reading.quantity),
            col(reading.observed_at),
            col(reading.received_at),
            col(reading.epoch),
            col(reading.value),
            col(reading.unit),
            col(reading.resolution),
            col(reading.verified_time),
        )
        .select_from(reading)
        .join(binding, col(reading.binding_id) == col(binding.id))
        .join(EnergyConnection, col(binding.connection_id) == col(EnergyConnection.id))
        .where(
            col(reading.observed_at) >= _naive(cut.start),
            col(reading.observed_at) < _naive(cut.end),
            col(reading.observed_at) <= _naive(cut.as_of),
            col(reading.received_at) <= _naive(cut.as_of),
        )
        .order_by(col(reading.observed_at), col(reading.id))
        .limit(MAX_READINGS + 1)
    )
    for index, row in enumerate(session.execute(query), start=1):
        if index > MAX_READINGS:
            raise too_large("cost_report_reading_limit", MAX_READINGS)
        (
            identity,
            binding_id,
            printer_id,
            source,
            quantity,
            observed,
            received,
            epoch,
            value,
            origin,
            resolution,
            verified,
        ) = row
        assert identity is not None
        yield Reading(
            reading_id=identity,
            binding_id=binding_id,
            printer_id=printer_id,
            source=source,
            quantity=quantity,
            observed_at=ensure_utc(observed),
            received_at=ensure_utc(received),
            epoch=epoch,
            value=value,
            unit="mWh" if quantity is Quantity.ENERGY else "mW",
            origin_unit=origin,
            resolution=resolution,
            verified_time=verified,
        )


def read(
    session: Session, actor: User, query: CostReportQuery, *, export: bool = False
) -> Snapshot:
    with session.no_autoflush, read_snapshot(session):
        _require_admin(session, actor)
        now = ensure_utc(utcnow())
        as_of = ensure_utc(query.as_of) if query.as_of is not None else now
        if as_of > now:
            raise OperationError("cost_report_future_cut", kind=ErrorKind.UNPROCESSABLE)
        cut = ReportCut(
            start=ensure_utc(query.start),
            end=ensure_utc(query.end),
            currency=query.currency,
            timezone=query.timezone,
            as_of=as_of,
        )
        report = _Report(cut, ZoneInfo(cut.timezone))
        _attempts(session, report)
        _lots(session, report)
        _shipments(session, report)
        _periods(session, report)
        readings = list(_readings(session, cut)) if export else []
    return report.result(readings)
