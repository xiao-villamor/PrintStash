"""Committed financial facts for the optional, disposable analytics database."""

import json
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

from pydantic import TypeAdapter
from sqlalchemy import Select, select
from sqlmodel import Session, col

from app.core.time import ensure_utc
from app.db.models.analytics import AnalyticsFactKind
from app.db.models.attempt_receipts import AttemptReceipt, ReceiptState
from app.db.models.cost_lots import CostLot, LotState
from app.db.models.energy import EnergyBinding
from app.db.models.energy_rollups import EnergyRollup
from app.db.models.expense_catalog import ExpensePeriod, ExpensePeriodLine
from app.db.models.production_attempts import TERMINAL, ProductionAttempt
from app.db.models.shipments import ShipmentAction, ShipmentClaim, ShipmentRevision
from app.db.models.types import AttemptOutcome
from app.db.transactions import read_snapshot
from app.modules.analytics.layout import (
    ID_LIST,
    ColumnLayout,
    boolean,
    id_list,
    integer,
    measure,
    physical_columns,
    string,
    timestamp,
)
from app.modules.analytics.outbox import COST_OWNERS, CostChanges, CostOwner
from app.modules.printing.expenses.reporting.delivery import Delivery
from app.modules.printing.expenses.reporting.facts import Energy, Entry, Position, micro
from app.modules.printing.expenses.reporting.projection import (
    attempt_components,
    decimal_amount,
    energy_fact,
)
from app.modules.printing.production_attempts import attempt_outcome
from app.schemas.attempt_receipts import EnergySummary, ReceiptRead
from app.schemas.cost_lots import LotExpenseRead, LotReceipt
from app.schemas.expense_catalog import ExpenseCopy
from app.schemas.shipments import ShipmentRead

if TYPE_CHECKING:
    from duckdb import DuckDBPyConnection

_BATCH_SIZE = 512
_EXPENSE_COPY = TypeAdapter(ExpenseCopy)


@dataclass(frozen=True)
class _Table:
    name: str
    key: str
    columns: tuple[ColumnLayout, ...]

    @property
    def build(self) -> str:
        return f"{self.name}_build"


def _amount(name: str) -> ColumnLayout:
    return ColumnLayout(name, "decimal", "DECIMAL(38,6)")


_ENERGY = (
    integer("energy_mwh"),
    string("energy_source"),
    boolean("energy_estimated"),
    boolean("energy_requires_review"),
    measure("possible_seconds"),
    measure("counter_seconds"),
    measure("power_seconds"),
    integer("tariff_version"),
)
# Keep physical attempts, ledger lines, shipped units, and allocated money in
# separate grains. Each population can be reduced before joining by owner.
_ATTEMPT = _Table(
    "cost_attempt",
    "attempt_id",
    (
        integer("attempt_id"),
        integer("historical_job_id"),
        integer("printer_id"),
        integer("model_id"),
        string("outcome"),
        timestamp("started_at"),
        timestamp("finished_at"),
        integer("receipt_id"),
        integer("receipt_version"),
        timestamp("receipt_created_at"),
        string("receipt_state"),
        string("currency"),
        _amount("known_amount"),
        integer("complete_micros"),
        boolean("cost_estimated"),
        *_ENERGY,
    ),
)
_ENTRY = _Table(
    "cost_entry",
    "kind, owner_id, revision, line_id",
    (
        string("kind"),
        integer("owner_id"),
        integer("revision"),
        integer("line_id"),
        timestamp("effective_at"),
        string("currency"),
        string("category"),
        _amount("technical_amount"),
        _amount("posted_amount"),
        integer("currency_exponent"),
        string("state"),
        string("source"),
        boolean("estimated"),
        integer("receipt_id"),
        integer("issued_version"),
        integer("source_line_id"),
        integer("calculation_version"),
    ),
)
_LOT = _Table(
    "cost_lot",
    "lot_id, revision",
    (
        integer("lot_id"),
        integer("revision"),
        integer("build_id"),
        timestamp("closed_at"),
        string("currency"),
        integer("currency_exponent"),
        integer("produced_units"),
        integer("accepted_units"),
        integer("rejected_units"),
        integer("total_micros"),
        boolean("estimated"),
        boolean("loss"),
    ),
)
_LOT_ATTEMPT = _Table(
    "cost_lot_attempt",
    "lot_id, revision, attempt_id",
    (
        integer("lot_id"),
        integer("revision"),
        integer("attempt_id"),
        integer("receipt_id"),
        integer("receipt_version"),
        string("outcome"),
        _amount("technical_amount"),
        *_ENERGY,
    ),
)
_LOT_COMPONENT = _Table(
    "cost_lot_component",
    "lot_id, revision, attempt_id, line_id",
    (
        integer("lot_id"),
        integer("revision"),
        integer("attempt_id"),
        integer("line_id"),
        string("category"),
        _amount("technical_amount"),
    ),
)
_SHIPMENT_RANGE = _Table(
    "cost_shipment_range",
    "shipment_id, revision, lot_id, start_position",
    (
        integer("shipment_id"),
        integer("revision"),
        integer("issued_version"),
        integer("allocation_version"),
        timestamp("effective_at"),
        string("currency"),
        integer("lot_id"),
        integer("lot_version"),
        integer("start_position"),
        integer("end_position"),
        boolean("restocked"),
    ),
)
_ALLOCATION = _Table(
    "cost_allocation",
    "kind, shipment_id, revision, line_key, lot_id, start_position",
    (
        string("kind"),
        integer("shipment_id"),
        integer("revision"),
        integer("line_key"),
        integer("issued_version"),
        integer("allocation_version"),
        timestamp("effective_at"),
        string("currency"),
        integer("currency_exponent"),
        integer("source_line_id"),
        string("category"),
        integer("lot_id"),
        integer("lot_version"),
        integer("start_position"),
        integer("end_position"),
        integer("minor_units_per_position"),
        _amount("posted_amount"),
    ),
)
_CLAIM = _Table(
    "cost_claim",
    "lot_id, start_position",
    (
        integer("lot_id"),
        integer("start_position"),
        integer("end_position"),
        integer("shipment_id"),
        string("state"),
    ),
)
_METER = _Table(
    "cost_meter_bucket",
    "binding_id, grain, bucket_start",
    (
        integer("binding_id"),
        string("grain"),
        timestamp("bucket_start"),
        integer("printer_id"),
        integer("valid_mwh"),
        integer("printing_mwh"),
        integer("idle_mwh"),
        integer("other_mwh"),
        integer("unassigned_mwh"),
        integer("counter_covered_us"),
        integer("estimated_counter_covered_us"),
        integer("power_integral_twice_mw_us"),
        integer("power_covered_us"),
    ),
)
_TABLES = (
    _ATTEMPT,
    _ENTRY,
    _LOT,
    _LOT_ATTEMPT,
    _LOT_COMPONENT,
    _SHIPMENT_RANGE,
    _ALLOCATION,
    _CLAIM,
    _METER,
)
type _Fact = tuple[_Table, tuple[object, ...]]


@dataclass(frozen=True)
class _OwnedRows:
    table: _Table
    owner: str
    kinds: tuple[str, ...] = ()

    @property
    def where(self) -> str:
        owned = f"{self.owner} IN (SELECT unnest({ID_LIST}))"
        if not self.kinds:
            return owned
        kinds = ", ".join(f"'{kind}'" for kind in self.kinds)
        return f"kind IN ({kinds}) AND {owned}"

    @property
    def key_can_change_owner(self) -> bool:
        return self.owner not in self.table.key.split(", ")


@dataclass(frozen=True)
class _Ownership:
    """Every row derived from one financial record, and from no other."""

    facts: Callable[[Session, Sequence[int] | None], Iterator[_Fact]]
    rows: tuple[_OwnedRows, ...]


def _owned[*Columns](
    query: Select[*Columns], key: object, owners: Sequence[int] | None
) -> Select[*Columns]:
    return query if owners is None else query.where(col(key).in_(owners))


@contextmanager
def committed_cost_snapshot(session: Session) -> Iterator[None]:
    """Pin one read-only view of SQL and refuse sessions with pending writes."""
    if (
        session.new
        or session.dirty
        or session.deleted
        or session.in_nested_transaction()
    ):
        raise RuntimeError("analytics_cost_requires_committed_source")
    with session.no_autoflush, read_snapshot(session) as held:
        if not held:
            raise RuntimeError("analytics_cost_requires_committed_source")
        yield


def _energy(energy: Energy) -> tuple[object, ...]:
    return (
        int(energy.kwh * 1_000_000) if energy.kwh is not None else None,
        energy.source,
        energy.estimated,
        energy.requires_review,
        energy.possible_seconds,
        energy.counter_seconds,
        energy.power_seconds,
        energy.tariff_version,
    )


def _entry(entry: Entry) -> _Fact:
    return _ENTRY, (
        entry.kind,
        entry.owner_id,
        entry.revision,
        entry.line_id,
        entry.effective_at,
        entry.currency,
        entry.category,
        entry.technical_amount,
        entry.posted_amount,
        entry.currency_exponent,
        entry.state,
        entry.source,
        entry.estimated,
        entry.receipt_id,
        entry.issued_version,
        entry.source_line_id,
        entry.calculation_version,
    )


def _attempts(session: Session, owners: Sequence[int] | None) -> Iterator[_Fact]:
    attempt, receipt = ProductionAttempt, AttemptReceipt
    latest = (
        select(col(receipt.id))
        .where(col(receipt.attempt_id) == col(attempt.id))
        .order_by(col(receipt.version).desc())
        .limit(1)
        .correlate(attempt)
        .scalar_subquery()
    )
    query = (
        select(
            col(attempt.id),
            col(attempt.historical_job_id),
            col(attempt.printer_id),
            col(attempt.model_id),
            col(attempt.state),
            col(attempt.error),
            col(attempt.started_at),
            col(attempt.finished_at),
            col(receipt.id),
            col(receipt.version),
            col(receipt.created_at),
            col(receipt.state),
            col(receipt.currency),
            col(receipt.total_micros),
            col(receipt.snapshot),
        )
        .select_from(attempt)
        .outerjoin(receipt, col(receipt.id) == latest)
        .where(col(attempt.state).in_(TERMINAL), col(attempt.finished_at).is_not(None))
        .execution_options(yield_per=32)
    )
    with session.execute(_owned(query, attempt.id, owners)) as rows:
        for (
            identity,
            job,
            printer,
            model,
            state,
            error,
            start,
            end,
            receipt_id,
            revision,
            created,
            status,
            currency,
            total,
            data,
        ) in rows:
            snapshot = (
                ReceiptRead.model_validate(data) if receipt_id is not None else None
            )
            breakdown = snapshot.breakdown if snapshot else {}
            possible = (
                micro((end - start) // timedelta(microseconds=1))
                if start is not None and end > start
                else None
            )
            energy = (
                energy_fact(snapshot.energy, possible)
                if snapshot
                else Energy(possible_seconds=possible)
            )
            estimated = snapshot.estimated if snapshot else False
            complete = (
                snapshot is not None
                and not snapshot.missing
                and status != ReceiptState.INCOMPLETE
            )
            yield (
                _ATTEMPT,
                (
                    identity,
                    job,
                    printer,
                    model,
                    attempt_outcome(state, error),
                    start,
                    end,
                    receipt_id,
                    revision,
                    created,
                    status,
                    currency,
                    decimal_amount(breakdown.get("subtotal")),
                    total if complete else None,
                    estimated,
                    *_energy(energy),
                ),
            )
            if currency is not None:
                for line_id, (category, amount) in enumerate(
                    attempt_components(breakdown), 1
                ):
                    yield _entry(
                        Entry(
                            kind="attempt",
                            owner_id=identity,
                            revision=revision,
                            line_id=line_id,
                            effective_at=end,
                            currency=currency,
                            category=category,
                            technical_amount=amount,
                            state=status.value,
                            estimated=estimated,
                            receipt_id=receipt_id,
                        )
                    )


def _lots(session: Session, owners: Sequence[int] | None) -> Iterator[_Fact]:
    query = (
        select(
            col(CostLot.version),
            col(CostLot.build_id),
            col(CostLot.total_micros),
            col(CostLot.receipt),
        )
        .where(col(CostLot.state) == LotState.CLOSED)
        .execution_options(yield_per=32)
    )
    with session.execute(_owned(query, CostLot.id, owners)) as rows:
        for version, build, total, data in rows:
            lot = LotReceipt.model_validate(data)
            yield (
                _LOT,
                (
                    lot.id,
                    version,
                    build,
                    lot.closed_at,
                    lot.currency,
                    lot.currency_exponent,
                    lot.produced_units,
                    lot.accepted_units,
                    lot.rejected_units,
                    total,
                    lot.estimated,
                    lot.loss,
                ),
            )
            states = {
                attempt.attempt_id: AttemptOutcome.UNKNOWN
                if attempt.outcome_unknown
                else AttemptOutcome(attempt.state.value)
                for attempt in lot.evidence.attempts
            }
            for charge in lot.attempts:
                energy = charge.breakdown.get("energy")
                frozen = (
                    energy_fact(EnergySummary.model_validate(energy), None)
                    if energy is not None
                    else Energy()
                )
                yield (
                    _LOT_ATTEMPT,
                    (
                        lot.id,
                        version,
                        charge.attempt_id,
                        charge.breakdown.get("receipt_id"),
                        charge.version if charge.version > 0 else None,
                        states[charge.attempt_id],
                        decimal_amount(charge.total),
                        *_energy(frozen),
                    ),
                )
                for line_id, (category, amount) in enumerate(
                    attempt_components(charge.breakdown), 1
                ):
                    yield (
                        _LOT_COMPONENT,
                        (lot.id, version, charge.attempt_id, line_id, category, amount),
                    )
            extras: tuple[
                tuple[Literal["lot", "piece"], tuple[LotExpenseRead, ...]], ...
            ] = (("lot", lot.lot_lines), ("piece", lot.piece_lines))
            for kind, lines in extras:
                for line_id, line in enumerate(lines, 1):
                    yield _entry(
                        Entry(
                            kind=kind,
                            owner_id=lot.id,
                            revision=version,
                            line_id=line_id,
                            effective_at=lot.closed_at,
                            currency=lot.currency,
                            category=line.line.category.value,
                            technical_amount=decimal_amount(line.amount),
                            state="closed",
                            calculation_version=lot.calculation_version,
                        )
                    )


def _allocation(position: Position) -> _Fact:
    # Credit line keys distinguish multiple credits of the same original line.
    line_key = (
        position.entry_line_id
        if position.entry_line_id is not None
        else position.line_id
    )
    return _ALLOCATION, (
        position.kind,
        position.shipment_id,
        position.revision,
        line_key,
        position.issued_version,
        position.allocation_version,
        position.effective_at,
        position.currency,
        position.currency_exponent,
        position.line_id,
        position.category,
        position.lot_id,
        position.lot_version,
        position.start,
        position.end,
        position.minor_units_per_position,
        position.posted_amount,
    )


def _shipments(session: Session, owners: Sequence[int] | None) -> Iterator[_Fact]:
    query = (
        select(col(ShipmentRevision.operation), col(ShipmentRevision.receipt))
        .where(
            col(ShipmentRevision.operation).in_(
                (ShipmentAction.DISPATCH, ShipmentAction.RETURN, ShipmentAction.CREDIT)
            )
        )
        .execution_options(yield_per=32)
    )
    with session.execute(_owned(query, ShipmentRevision.shipment_id, owners)) as rows:
        for operation, data in rows:
            shipment = ShipmentRead.model_validate(data)
            issue = shipment.receipt
            if issue is None:
                raise ValueError("Missing issued allocation")
            effective = (
                shipment.dispatched_at
                if operation == ShipmentAction.DISPATCH
                else shipment.change.created_at
            )
            if effective is None:
                raise ValueError("Missing shipment clock")
            delivery = Delivery(shipment, ensure_utc(effective))
            allocation = issue.allocation
            prefix = (
                shipment.id,
                shipment.version,
                issue.issued_version,
                allocation.allocation_version,
                effective,
                allocation.currency,
            )
            if operation == ShipmentAction.RETURN:
                for span in delivery.returns():
                    yield (
                        _SHIPMENT_RANGE,
                        (
                            *prefix,
                            span.lot_id,
                            span.lot_version,
                            span.start,
                            span.end,
                            span.restocked,
                        ),
                    )
                continue
            if operation == ShipmentAction.DISPATCH:
                versions = {lot.lot_id: lot.version for lot in allocation.lots}
                # Production units are recorded once, independently of monetary line ranges.
                for span in allocation.positions:
                    yield (
                        _SHIPMENT_RANGE,
                        (
                            *prefix,
                            span.lot_id,
                            versions[span.lot_id],
                            span.start,
                            span.end,
                            None,
                        ),
                    )
            kind = "credit" if operation == ShipmentAction.CREDIT else "delivery"
            for entry, position in delivery.postings(kind=kind):
                if entry is not None:
                    yield _entry(entry)
                yield _allocation(position)
    claim = ShipmentClaim
    query = select(
        col(claim.lot_id),
        col(claim.start),
        col(claim.end),
        col(claim.shipment_id),
        col(claim.state),
    ).execution_options(yield_per=_BATCH_SIZE)
    with session.execute(_owned(query, claim.shipment_id, owners)) as rows:
        for row in rows:
            yield _CLAIM, tuple(row)


def _periods(session: Session, owners: Sequence[int] | None) -> Iterator[_Fact]:
    period, line = ExpensePeriod, ExpensePeriodLine
    query = (
        select(
            col(line.period_id),
            col(line.position),
            col(period.effective_at),
            col(period.currency),
            col(period.currency_exponent),
            col(period.calculation_version),
            col(line.amount_micros),
            col(line.evidence),
        )
        .select_from(line)
        .join(period, col(period.id) == col(line.period_id))
        .execution_options(yield_per=32)
    )
    with session.execute(_owned(query, line.period_id, owners)) as rows:
        for (
            identity,
            position,
            at,
            currency,
            exponent,
            recipe,
            amount,
            evidence,
        ) in rows:
            copy = _EXPENSE_COPY.validate_python(evidence)
            yield _entry(
                Entry(
                    kind="period",
                    owner_id=identity,
                    revision=1,
                    line_id=position,
                    effective_at=at,
                    currency=currency,
                    category=copy.line.category.value,
                    technical_amount=micro(amount),
                    currency_exponent=exponent,
                    state="posted",
                    source=copy.source,
                    calculation_version=recipe,
                )
            )


def _meters(session: Session, owners: Sequence[int] | None) -> Iterator[_Fact]:
    rollup = EnergyRollup
    query = (
        select(
            col(rollup.binding_id),
            col(rollup.grain),
            col(rollup.bucket_start),
            col(EnergyBinding.printer_id),
            col(rollup.valid_mwh),
            col(rollup.printing_mwh),
            col(rollup.idle_mwh),
            col(rollup.other_mwh),
            col(rollup.unassigned_mwh),
            col(rollup.counter_covered_us),
            col(rollup.estimated_counter_covered_us),
            col(rollup.power_integral_twice_mw_us),
            col(rollup.power_covered_us),
        )
        .select_from(rollup)
        .join(EnergyBinding, col(EnergyBinding.id) == col(rollup.binding_id))
        .execution_options(yield_per=_BATCH_SIZE)
    )
    with session.execute(_owned(query, rollup.binding_id, owners)) as rows:
        for row in rows:
            yield _METER, tuple(row)


_OWNERSHIP: dict[CostOwner, _Ownership] = {
    AnalyticsFactKind.COST_ATTEMPT: _Ownership(
        _attempts,
        (
            _OwnedRows(_ATTEMPT, "attempt_id"),
            _OwnedRows(_ENTRY, "owner_id", ("attempt",)),
        ),
    ),
    AnalyticsFactKind.COST_LOT: _Ownership(
        _lots,
        (
            _OwnedRows(_LOT, "lot_id"),
            _OwnedRows(_LOT_ATTEMPT, "lot_id"),
            _OwnedRows(_LOT_COMPONENT, "lot_id"),
            _OwnedRows(_ENTRY, "owner_id", ("lot", "piece")),
        ),
    ),
    AnalyticsFactKind.COST_SHIPMENT: _Ownership(
        _shipments,
        (
            _OwnedRows(_SHIPMENT_RANGE, "shipment_id"),
            _OwnedRows(_ALLOCATION, "shipment_id"),
            _OwnedRows(_CLAIM, "shipment_id"),
            _OwnedRows(_ENTRY, "owner_id", ("shipment", "credit")),
        ),
    ),
    AnalyticsFactKind.COST_PERIOD: _Ownership(
        _periods, (_OwnedRows(_ENTRY, "owner_id", ("period",)),)
    ),
    AnalyticsFactKind.COST_METER: _Ownership(
        _meters, (_OwnedRows(_METER, "binding_id"),)
    ),
}


def _encode(value: object) -> str:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return ensure_utc(value).replace(tzinfo=None).isoformat()
    raise TypeError("Unsupported analytics cost value")


def _insert(
    analytics: DuckDBPyConnection, table: _Table, rows: list[tuple[object, ...]]
) -> None:
    structure = ", ".join(f"{column.name} {column.duckdb}" for column in table.columns)
    names = tuple(column.name for column in table.columns)
    payload = json.dumps(
        [dict(zip(names, row, strict=True)) for row in rows],
        default=_encode,
        allow_nan=False,
    )
    analytics.execute(
        f"INSERT INTO {table.build} SELECT fact.* "
        f"FROM (SELECT unnest(CAST(?::JSON AS STRUCT({structure})[])) AS fact)",
        [payload],
    )


def stage_cost_tables(
    session: Session, analytics: DuckDBPyConnection, *, temporary: bool = False
) -> None:
    """Stage facts inside a caller-owned DuckDB transaction and pinned SQL snapshot."""
    facts = (
        fact for owner in COST_OWNERS for fact in _OWNERSHIP[owner].facts(session, None)
    )
    _stage(analytics, _TABLES, facts, temporary=temporary)


def _stage(
    analytics: DuckDBPyConnection,
    tables: Sequence[_Table],
    source: Iterable[_Fact],
    *,
    temporary: bool,
) -> None:
    batches: dict[_Table, list[tuple[object, ...]]] = {}
    create = "CREATE TEMP TABLE" if temporary else "CREATE TABLE"
    for table in tables:
        analytics.execute(
            f"{create} {table.build} ({physical_columns(table.columns)}, PRIMARY KEY ({table.key}))"
        )
        batches[table] = []
    try:
        for table, facts in source:
            batch = batches[table]
            batch.append(facts)
            if len(batch) == _BATCH_SIZE:
                _insert(analytics, table, batch)
                batch.clear()
        for table, batch in batches.items():
            if batch:
                _insert(analytics, table, batch)
    except ValueError, KeyError:
        # Receipt validation errors can carry the original private payload.
        raise RuntimeError("analytics_cost_snapshot_invalid") from None


def has_cost_layout(analytics: DuckDBPyConnection) -> bool:
    columns: dict[str, list[tuple[str, str]]] = {table.name: [] for table in _TABLES}
    for table, column, data_type in analytics.execute(
        "SELECT table_name, column_name, data_type "
        "FROM information_schema.columns WHERE table_schema = 'main' "
        "AND table_name LIKE 'cost_%' ORDER BY table_name, ordinal_position"
    ).fetchall():
        if table in columns:
            columns[table].append((column, data_type))
    return all(
        columns[table.name] == [(item.name, item.duckdb) for item in table.columns]
        for table in _TABLES
    )


def cost_tables_match(analytics: DuckDBPyConnection) -> bool:
    return all(_matches(analytics, table) for table in _TABLES)


def _matches(
    analytics: DuckDBPyConnection,
    table: _Table,
    where: str = "TRUE",
    owners: Sequence[str] = (),
) -> bool:
    current = f"SELECT * FROM {table.name} WHERE {where}"
    difference = analytics.execute(
        f"SELECT 1 FROM ((TABLE {table.build} EXCEPT ALL ({current})) "
        f"UNION ALL (({current}) EXCEPT ALL TABLE {table.build})) LIMIT 1",
        [*owners, *owners],
    ).fetchone()
    return difference is None


def replace_cost_owners(
    session: Session, analytics: DuckDBPyConnection, changes: CostChanges
) -> bool:
    """Replace the rows of the named records, returning whether any differed.

    A shipment can release a position another one then claims, and their changes
    can fall in different batches. The source holds one claim per position, so
    the staged claim also displaces the previous shipment's projected claim.
    """
    changed = False
    for owner, subjects in changes.items():
        ownership = _OWNERSHIP[owner]
        tables = [rows.table for rows in ownership.rows]
        _stage(analytics, tables, ownership.facts(session, subjects), temporary=True)
        selected = [id_list(subjects)]
        for rows in ownership.rows:
            table = rows.table
            if not _matches(analytics, table, rows.where, selected):
                changed = True
                analytics.execute(
                    f"DELETE FROM {table.name} WHERE {rows.where}", selected
                )
                if rows.key_can_change_owner:
                    analytics.execute(
                        f"DELETE FROM {table.name} WHERE ({table.key}) IN "
                        f"(SELECT ({table.key}) FROM {table.build})"
                    )
                analytics.execute(f"INSERT INTO {table.name} TABLE {table.build}")
            analytics.execute(f"DROP TABLE {table.build}")
    return changed


def publish_cost_tables(analytics: DuckDBPyConnection) -> None:
    for table in _TABLES:
        analytics.execute(f"DROP TABLE IF EXISTS {table.name}")
        analytics.execute(f"ALTER TABLE {table.build} RENAME TO {table.name}")
