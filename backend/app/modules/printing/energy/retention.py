"""Compact mature meter evidence in the maintenance caller's transaction."""

from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction
from itertools import groupby, pairwise
from typing import NamedTuple

from sqlalchemy import func, or_
from sqlmodel import Session, col, select

from app.core.time import ensure_utc
from app.db.models import AnalyticsFactKind, PrintJob
from app.db.models.attempt_receipts import (
    AttemptReceipt,
    AttemptSettlement,
    ReceiptState,
    SettlementIssue,
)
from app.db.models.energy import (
    EnergyBinding,
    EnergyHealth,
    EnergyReading,
    EnergyWork,
    Quantity,
)
from app.db.models.energy_alerts import MAX_WINDOW_MINUTES, EnergyIdleInterval
from app.db.models.energy_rollups import (
    EnergyRetentionPosition,
    EnergyRollup,
    RollupGrain,
)
from app.db.models.production_attempts import ProductionAttempt
from app.db.transactions import begin_write
from app.modules.analytics.outbox import record_cost_changes
from app.modules.printing.production_attempts import ACTIVE, TERMINAL, lock_printer

from . import attribution as engine
from .evidence import _binding, _reading

_RAW_AGE = timedelta(days=30)
_HOUR_AGE = timedelta(days=365)
_HOUR = timedelta(hours=1)
PROBE_RECOVERY_GRACE = timedelta(days=1)
_MAX_LIMIT = 5000
_MAX_SERIES = 32
_MAX_ATTEMPTS = 512
# Beyond the budget, allow context for tied timestamps including epoch cuts.
_EDGE_CONTEXT = 32
_POWER_INTEGRAL_SCALE = 2 * 3_600_000_000  # twice mW·µs per mWh


class _Bucket(NamedTuple):
    grain: RollupGrain
    start: datetime


@dataclass(frozen=True, slots=True)
class _Protection:
    start: datetime | None
    end: datetime | None
    frozen_at: datetime | None = None

    def blocks(self, start: datetime, end: datetime, received_at: datetime) -> bool:
        if self.frozen_at is not None:
            assert self.start is not None and self.end is not None
            return (
                self.start < end and start < self.end and self.frozen_at < received_at
            )
        return (self.start is None or self.start <= end) and (
            self.end is None or self.end >= start
        )


def _hour_start(at: datetime) -> datetime:
    return at.replace(minute=0, second=0, microsecond=0)


def _windows(window: engine.Interval) -> Iterator[engine.Interval]:
    cursor = window.start
    while cursor < window.end:
        end = min(_hour_start(cursor) + _HOUR, window.end)
        yield engine.Interval(cursor, end)
        cursor = end


def _durable_receipt(receipt: AttemptReceipt | None) -> bool:
    if receipt is None or receipt.state is not ReceiptState.CLOSED:
        return False
    energy = receipt.snapshot.get("energy")
    return (
        receipt.snapshot.get("missing") == []
        and isinstance(energy, dict)
        and energy.get("requires_review") is False
        and isinstance(energy.get("evidence"), dict)
        and bool(energy["evidence"])
    )


def _legacy_attempt_overlaps(
    session: Session, printer_id: int, start: datetime, end: datetime
) -> bool:
    job = PrintJob
    job_start = func.coalesce(col(job.provider_started_at), col(job.started_at))
    job_end = col(job.finished_at)
    state = col(job.state)
    represented = (
        select(col(ProductionAttempt.id))
        .where(
            ProductionAttempt.job_id == col(job.id),
            col(ProductionAttempt.is_current).is_(True),
            ProductionAttempt.printer_id == printer_id,
            col(ProductionAttempt.state).in_(ACTIVE) == state.in_(ACTIVE),
        )
        .correlate(job)
        .exists()
    )
    return (
        session.exec(
            select(col(job.id))
            .where(
                job.printer_id == printer_id,
                state.in_(ACTIVE | TERMINAL),
                or_(
                    job_start.is_not(None),
                    state.in_(ACTIVE),
                    col(job.source).in_(("manual", "printer_history")),
                ),
                or_(job_start.is_(None), job_start <= end),
                or_(job_end.is_(None), job_end >= start, state.in_(ACTIVE)),
                ~represented,
            )
            .limit(1)
        ).first()
        is not None
    )


def _binding_overlaps(
    session: Session, binding: EnergyBinding, start: datetime, end: datetime
) -> bool:
    other_start, other_end = col(EnergyBinding.started_at), col(EnergyBinding.ended_at)
    return (
        session.exec(
            select(col(EnergyBinding.id))
            .where(
                EnergyBinding.id != binding.id,
                or_(
                    col(EnergyBinding.printer_id) == binding.printer_id,
                    col(EnergyBinding.physical_id) == binding.physical_id,
                ),
                other_start < min(end, binding.ended_at or end),
                or_(
                    other_end.is_(None),
                    (other_end > max(start, binding.started_at))
                    & (other_end > other_start),
                ),
            )
            .limit(1)
        ).first()
        is not None
    )


def _attempts(
    session: Session, printer_id: int, start: datetime, end: datetime
) -> tuple[list[engine.AttemptWindow], list[_Protection]]:
    attempt_start = col(ProductionAttempt.started_at)
    attempt_end = col(ProductionAttempt.finished_at)
    state = col(ProductionAttempt.state)
    ids = session.exec(
        select(col(ProductionAttempt.id))
        .where(
            ProductionAttempt.printer_id == printer_id,
            or_(attempt_start.is_(None), attempt_start <= end),
            or_(attempt_end.is_(None), attempt_end >= start, state.not_in(TERMINAL)),
        )
        .order_by(col(ProductionAttempt.id))
        .limit(_MAX_ATTEMPTS + 1)
        .with_for_update()
    ).all()
    if not ids:
        return [], []
    if len(ids) > _MAX_ATTEMPTS:
        return [], [_Protection(None, None)]

    settlements = session.exec(
        select(AttemptSettlement)
        .where(col(AttemptSettlement.attempt_id).in_(ids))
        .order_by(col(AttemptSettlement.attempt_id))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    pending = {
        row.attempt_id
        for row in settlements
        if row.due_at is not None
        or row.error_code not in (None, SettlementIssue.WITHDRAWN)
        or row.proposal is not None
    }
    latest_version = (
        select(col(AttemptReceipt.version))
        .where(AttemptReceipt.attempt_id == col(ProductionAttempt.id))
        .order_by(col(AttemptReceipt.version).desc())
        .limit(1)
        .correlate(ProductionAttempt)
        .scalar_subquery()
    )
    rows = session.exec(
        select(ProductionAttempt, AttemptReceipt)
        .outerjoin(
            AttemptReceipt,
            (col(AttemptReceipt.attempt_id) == col(ProductionAttempt.id))
            & (col(AttemptReceipt.version) == latest_version),
        )
        .where(col(ProductionAttempt.id).in_(ids))
        .execution_options(populate_existing=True)
    )
    windows: list[engine.AttemptWindow] = []
    protected: list[_Protection] = []
    for attempt, receipt in rows:
        assert attempt.id is not None
        first = attempt.started_at
        final = attempt.finished_at if attempt.state in TERMINAL else None
        if (
            first is None
            or final is None
            or attempt.id in pending
            or not _durable_receipt(receipt)
        ):
            protected.append(_Protection(first, final))
        else:
            assert receipt is not None
            # A closed snapshot cannot vouch for overlapping evidence received
            # after it was frozen, even if a proposal has not been staged yet.
            protected.append(_Protection(first, final, receipt.created_at))
        if first is not None and final is not None and first < final:
            windows.append(
                engine.AttemptWindow(
                    attempt.id, printer_id, engine.Interval(first, final)
                )
            )
    return windows, protected


def _batch_rows(
    session: Session,
    position: EnergyRetentionPosition,
    cutoff: datetime,
    budget: int,
) -> list[tuple[datetime, list[EnergyReading]]]:
    observed = col(EnergyReading.observed_at)
    query = select(EnergyReading).where(
        EnergyReading.binding_id == position.binding_id,
        EnergyReading.quantity == position.quantity,
        observed <= cutoff,
    )
    if position.anchor_at is not None:
        query = query.where(observed >= position.anchor_at)
    cap = budget + _EDGE_CONTEXT + 1
    rows = session.exec(
        query.order_by(observed, col(EnergyReading.id))
        .limit(cap)
        .execution_options(populate_existing=True)
    ).all()
    groups = [
        (at, list(group)) for at, group in groupby(rows, lambda row: row.observed_at)
    ]
    if len(rows) == cap:
        groups.pop()  # The final timestamp may have additional reports.
    return groups


def _segments(
    binding: EnergyBinding,
    quantity: Quantity,
    groups: Sequence[tuple[datetime, list[EnergyReading]]],
    attempts: list[engine.AttemptWindow],
) -> dict[datetime, engine.Segment]:
    channel = _binding(binding)
    readings = [_reading(row) for _, rows in groups for row in rows]
    if any(
        row.observed_at < channel.started_at
        or (channel.ended_at is not None and row.observed_at > channel.ended_at)
        for row in readings
    ):
        raise ValueError("reading falls outside its binding")
    if quantity is Quantity.ENERGY:
        balance = engine.attribute_energy([channel], readings, attempts).balances[
            channel.id
        ]
        return {segment.window.start: segment for segment in balance.segments}
    if channel.power_entity is None:
        raise ValueError("power reading has no corresponding binding entity")
    # Per-attempt attribution excludes power outside a print. Retention needs the same
    # validated pairs for the entire channel, including outside of attempts.
    return {
        first.observed_at: engine.Segment(
            engine.Interval(first.observed_at, last.observed_at),
            first,
            last,
            0,
            engine.Source.POWER,
            engine.Destination.UNASSIGNED,
            None,
            True,
        )
        for first, last in engine._pairs(channel, engine.Quantity.POWER, readings, [])
    }


_DESTINATION_FIELD = {
    engine.Destination.PRINT: "printing_mwh",
    engine.Destination.IDLE: "idle_mwh",
    engine.Destination.OTHER: "other_mwh",
    engine.Destination.UNASSIGNED: "unassigned_mwh",
}


def _contributions(
    segment: engine.Segment, hour_cutoff: datetime
) -> dict[_Bucket, dict[str, int]]:
    window = segment.window
    hour = _hour_start(window.start)
    if window.end > hour + _HOUR and not segment.can_split:
        return {}
    totals: dict[_Bucket, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    allocated = 0
    integral = Fraction()
    for part in _windows(window):
        if segment.method is engine.Source.POWER:
            integral += segment.weight(part) * _POWER_INTEGRAL_SCALE
            through = engine._round_units(integral)
            fields = {
                "power_integral_twice_mw_us": through - allocated,
                "power_covered_us": part.microseconds,
            }
        else:
            elapsed = engine.Interval(window.start, part.end).microseconds
            through = engine._round_units(
                Fraction(segment.energy_mwh * elapsed, window.microseconds)
            )
            fields = {
                "valid_mwh": through - allocated,
                _DESTINATION_FIELD[segment.destination]: through - allocated,
                "counter_covered_us": part.microseconds,
            }
            if part != window or segment.method is engine.Source.ESTIMATED_COUNTER:
                fields["estimated_counter_covered_us"] = part.microseconds
        allocated = through
        start = _hour_start(part.start)
        day = start.replace(hour=0)
        buckets = [_Bucket(RollupGrain.DAY, day)]
        if start + _HOUR > hour_cutoff:
            buckets.append(_Bucket(RollupGrain.HOUR, start))
        for bucket in buckets:
            for field, value in fields.items():
                totals[bucket][field] += value
    return totals


class _Rollups:
    def __init__(self, session: Session, hour_cutoff: datetime) -> None:
        self.session = session
        self.hour_cutoff = hour_cutoff
        self.cache: dict[tuple[int, _Bucket], EnergyRollup] = {}
        self.changed_bindings: set[int] = set()

    def add(self, binding_id: int, segment: engine.Segment) -> bool:
        contributions = _contributions(segment, self.hour_cutoff)
        if not contributions:
            return False
        rows: list[tuple[EnergyRollup, dict[str, int]]] = []
        for bucket, fields in contributions.items():
            key = (binding_id, bucket)
            row = self.cache.get(key)
            if row is None:
                row = self.session.get(
                    EnergyRollup, (binding_id, *bucket), populate_existing=True
                )
                if row is None:
                    row = EnergyRollup(
                        binding_id=binding_id,
                        grain=bucket.grain,
                        bucket_start=bucket.start,
                    )
                self.cache[key] = row
            totals = {
                field: getattr(row, field) + value for field, value in fields.items()
            }
            if any(value > engine.MAX_VALUE for value in totals.values()):
                return False
            rows.append((row, totals))
        for row, totals in rows:
            for field, value in totals.items():
                setattr(row, field, value)
            self.session.add(row)
        self.changed_bindings.add(binding_id)
        return True


def _candidates(
    session: Session, cutoff: datetime, limit: int
) -> list[tuple[int, int, Quantity]]:
    candidates: list[tuple[int, int, Quantity, int]] = []
    for quantity in Quantity:
        position = EnergyRetentionPosition
        has_readings = (
            select(col(EnergyReading.id))
            .where(
                EnergyReading.binding_id == col(EnergyBinding.id),
                EnergyReading.quantity == quantity,
                col(EnergyReading.received_at) <= cutoff,
                col(EnergyReading.observed_at) <= cutoff,
                or_(
                    col(position.anchor_at).is_(None),
                    col(EnergyReading.observed_at) > col(position.anchor_at),
                ),
            )
            .correlate(EnergyBinding, position)
            .exists()
        )
        passes = func.coalesce(col(position.passes), 0)
        for binding, printer, previous in session.exec(
            select(col(EnergyBinding.id), col(EnergyBinding.printer_id), passes)
            .outerjoin(
                position,
                (col(position.binding_id) == col(EnergyBinding.id))
                & (col(position.quantity) == quantity),
            )
            .where(
                col(EnergyBinding.printer_id).is_not(None),
                EnergyBinding.health != EnergyHealth.REVIEW,
                has_readings,
            )
            .order_by(passes, col(EnergyBinding.id))
            .limit(limit)
        ):
            assert binding is not None and printer is not None
            candidates.append((binding, printer, quantity, previous))
    candidates.sort(key=lambda row: (row[3], row[0], row[2]))
    return [
        (binding, printer, quantity)
        for binding, printer, quantity, _ in candidates[:limit]
    ]


def _series(
    session: Session,
    position: EnergyRetentionPosition,
    binding: EnergyBinding,
    rollups: _Rollups,
    cutoff: datetime,
    budget: int,
    counts: dict[str, int],
) -> int:
    groups = _batch_rows(session, position, cutoff, budget)
    if not groups:
        return 0
    # The cursor anchor is intentionally kept in raw storage. Missing it
    # prevents reconstruction of the next edge.
    if position.anchor_at is not None and groups[0][0] != position.anchor_at:
        return 0
    if len(groups) == 1:
        return 0
    assert binding.printer_id is not None
    start, end = groups[0][0], groups[-1][0]
    if _binding_overlaps(session, binding, start, end) or _legacy_attempt_overlaps(
        session, binding.printer_id, start, end
    ):
        return 0
    windows, protected = _attempts(session, binding.printer_id, start, end)
    try:
        segments = _segments(binding, position.quantity, groups, windows)
    except ValueError:
        return 0  # Invalid stored evidence remains available for review.

    spent = 0
    for (start, left), (end, right) in pairwise(groups):
        received_at = max(row.received_at for row in (*left, *right))
        if (
            spent + len(left) > budget
            or received_at > cutoff
            or any(guard.blocks(start, end, received_at) for guard in protected)
        ):
            break
        left_id = left[-1].id
        right_id = right[-1].id
        assert left_id is not None and right_id is not None
        late_anchor = (
            position.anchor_max_id is not None and left_id > position.anchor_max_id
        )
        segment = segments.get(start)
        represented = (
            not late_anchor
            and segment is not None
            and segment.window.end == end
            # Query-window midpoints may support a receipt estimate during reconciliation,
            # but they do not establish clocked coverage for a UTC bucket.
            and all(row.verified_time for row in (*left, *right))
            and rollups.add(position.binding_id, segment)
        )
        if represented:
            counts["pairs_compacted"] += 1
            if not position.retain_anchor:
                for row in left:
                    session.delete(row)
                counts["readings_deleted"] += len(left)
        else:
            # An ambiguous or invalid edge needs both endpoints. Keep its
            # right endpoint when it becomes the next pair's left endpoint.
            counts["pairs_retained"] += 1
        position.anchor_at = end
        position.anchor_max_id = right_id
        position.retain_anchor = not represented
        spent += len(left)
    return spent


def _prune(
    session: Session, rollups: _Rollups, now: datetime, limit: int
) -> tuple[int, int, int]:
    hours = session.exec(
        select(EnergyRollup)
        .where(
            EnergyRollup.grain == RollupGrain.HOUR,
            col(EnergyRollup.bucket_start) <= now - _HOUR_AGE - _HOUR,
        )
        .order_by(col(EnergyRollup.bucket_start), col(EnergyRollup.binding_id))
        .limit(limit)
    ).all()
    # Workers lease through due_at. An expired probe cannot acquire a fresh
    # lease, but leave any still-live lease alone even beyond the grace period.
    probes = session.exec(
        select(EnergyWork)
        .where(
            col(EnergyWork.binding_id).is_(None),
            col(EnergyWork.expires_at) <= now - PROBE_RECOVERY_GRACE,
            or_(
                col(EnergyWork.lease_id).is_(None),
                col(EnergyWork.due_at).is_(None),
                col(EnergyWork.due_at) <= now,
            ),
        )
        .order_by(col(EnergyWork.expires_at), col(EnergyWork.id))
        .limit(limit)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).all()
    # Alert windows use a half-open intersection. An interval crossing the
    # cutoff still proves inactivity and must remain intact until its end ages out.
    idle = session.exec(
        select(EnergyIdleInterval)
        .where(
            col(EnergyIdleInterval.ended_at)
            <= now - timedelta(minutes=MAX_WINDOW_MINUTES)
        )
        .order_by(col(EnergyIdleInterval.ended_at), col(EnergyIdleInterval.printer_id))
        .limit(limit)
        .with_for_update(skip_locked=True)
    ).all()
    rollups.changed_bindings.update(row.binding_id for row in hours)
    for row in (*hours, *probes, *idle):
        session.delete(row)
    return len(hours), len(probes), len(idle)


def compact(session: Session, *, now: datetime, limit: int = 5000) -> dict[str, int]:
    """Stage a bounded pass. The maintenance caller commits the transaction."""
    counts = dict(
        readings_deleted=0,
        pairs_compacted=0,
        pairs_retained=0,
        hours_deleted=0,
        probes_deleted=0,
        idle_intervals_deleted=0,
    )
    budget = min(limit, _MAX_LIMIT)
    if budget <= 0:
        return counts
    moment = ensure_utc(now).replace(tzinfo=None)
    cutoff = moment - _RAW_AGE
    begin_write(session, immediate=True)
    # Use one lock order across maintenance passes. Meter producers lock
    # printer then binding, and receipt writers serialize on the attempt.
    if (
        session.get_bind().dialect.name == "postgresql"
        and not session.exec(select(func.pg_try_advisory_xact_lock(72816409609))).one()
    ):
        return counts
    with session.begin_nested():
        rollups = _Rollups(session, moment - _HOUR_AGE)
        candidates = _candidates(session, cutoff, min(budget, _MAX_SERIES))
        remaining = budget
        for index, (binding_id, printer_id, quantity) in enumerate(candidates):
            lock_printer(session, printer_id)
            binding = session.get(
                EnergyBinding, binding_id, with_for_update=True, populate_existing=True
            )
            if (
                binding is None
                or binding.printer_id != printer_id
                or binding.health == EnergyHealth.REVIEW
            ):
                continue
            position = session.get(
                EnergyRetentionPosition, (binding_id, quantity), populate_existing=True
            )
            if position is None:
                position = EnergyRetentionPosition(
                    binding_id=binding_id, quantity=quantity
                )
            position.passes += 1
            session.add(position)
            # Share the row budget across active series, with unused work
            # flowing to the remaining series in the pass.
            allowance = remaining // (len(candidates) - index)
            remaining -= _series(
                session, position, binding, rollups, cutoff, allowance, counts
            )

        (
            counts["hours_deleted"],
            counts["probes_deleted"],
            counts["idle_intervals_deleted"],
        ) = _prune(session, rollups, moment, budget)
    record_cost_changes(session, AnalyticsFactKind.COST_METER, rollups.changed_bindings)
    return counts
