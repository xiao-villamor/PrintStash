"""Recurring meter intent and the binding's source-report ledger."""

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import String, cast, func, literal, update
from sqlmodel import Session, col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import ACTIVE_JOB_STATES, Job, JobKind, Printer, PrinterStatus
from app.db.models.attempt_receipts import AttemptSettlement
from app.db.models.energy import (
    EnergyBinding,
    EnergyConnection,
    EnergyHealth,
    EnergyReading,
    EnergyWork,
    Quantity,
)
from app.db.models.production_attempts import TERMINAL, ProductionAttempt
from app.db.scopes import live
from app.db.transactions import begin_write
from app.modules.work.contracts import WorkItem
from app.modules.work.submission import nudge_after_commit

from . import EnergyProvider, MeterReading, ReadingQuality
from .collector import PASS_TIMEOUT, quantity

_SUSPENDED_CONNECTIONS = (
    EnergyHealth.PAUSED,
    EnergyHealth.RETIRED,
    EnergyHealth.UNAUTHORIZED,
)


class ReportConflict(Exception):
    """One source report carried contradictory evidence."""


def subject(work_id: UUID) -> str:
    return f"energy/{work_id}"


class SamplingSource:
    @staticmethod
    def _available():
        # Both supported databases stringify UUIDs differently. Compare the
        # canonical hex digits to the indexed active Job subject.
        digits = func.replace(cast(col(EnergyWork.id), String), "-", "")
        key = literal("energy/") + func.substr(digits, 1, 8)
        for start, count in ((9, 4), (13, 4), (17, 4), (21, 12)):
            key = key + "-" + func.substr(digits, start, count)
        active = (
            select(col(Job.id))
            .where(
                Job.kind == JobKind.PRINTING_ENERGY,
                col(Job.subject_key) == key,
                col(Job.state).in_(ACTIVE_JOB_STATES),
            )
            .exists()
        )
        return (
            select(col(EnergyWork.id), col(EnergyWork.due_at))
            .join(EnergyBinding, col(EnergyWork.binding_id) == col(EnergyBinding.id))
            .join(
                EnergyConnection,
                col(EnergyWork.connection_id) == col(EnergyConnection.id),
            )
            .join(Printer, col(EnergyBinding.printer_id) == col(Printer.id))
            .where(
                col(EnergyWork.due_at).is_not(None),
                col(EnergyBinding.ended_at).is_(None),
                EnergyBinding.health != EnergyHealth.REVIEW,
                col(EnergyConnection.health).not_in(_SUSPENDED_CONNECTIONS),
                col(EnergyWork.connection_version) == col(EnergyConnection.version),
                col(EnergyBinding.connection_version)
                == col(EnergyWork.connection_version),
                live(Printer),
                ~active,
            )
            .order_by(col(EnergyWork.due_at), col(EnergyWork.id))
        )

    def pending(self, session: Session, *, now: datetime, limit: int) -> list[WorkItem]:
        if limit <= 0:
            return []
        rows = session.exec(
            self._available().where(col(EnergyWork.due_at) <= now).limit(limit)
        )
        return [WorkItem(subject(work_id)) for work_id, _ in rows]

    def next_due(self, session: Session, *, now: datetime) -> datetime | None:
        row = session.exec(
            self._available().where(col(EnergyWork.due_at) > now).limit(1)
        ).first()
        return ensure_utc(row[1]) if row is not None and row[1] is not None else None


def request(session: Session, printer_id: int) -> None:
    """Advance the existing deadline in the caller's printer transaction.

    A running sample satisfies coincident requests. Parked work stays parked
    until an authorized retry, credential rotation or replacement binding.
    """
    begin_write(session, immediate=True)
    now = utcnow()
    active = (
        select(col(EnergyBinding.id))
        .join(Printer, col(EnergyBinding.printer_id) == col(Printer.id))
        .where(
            EnergyBinding.printer_id == printer_id,
            col(EnergyBinding.ended_at).is_(None),
            live(Printer),
        )
    )
    updated = session.execute(
        update(EnergyWork)
        .where(
            col(EnergyWork.binding_id).in_(active),
            col(EnergyWork.due_at) > now,
            col(EnergyWork.lease_id).is_(None),
            col(EnergyWork.failures) == 0,
        )
        .values(due_at=now)
        .returning(col(EnergyWork.id))
    ).first()
    if updated is not None:
        nudge_after_commit(session, JobKind.PRINTING_ENERGY)


def interval(binding: EnergyBinding, status: PrinterStatus) -> timedelta:
    base = (
        binding.cadence_s
        if status in (PrinterStatus.PRINTING, PrinterStatus.PAUSED)
        else 120
    )
    return timedelta(seconds=max(base, binding.publication_s))


def _query_start(
    reading: MeterReading, binding: EnergyBinding, now: datetime
) -> datetime | None:
    if (
        reading.source.provider is not EnergyProvider.SHELLY
        or reading.source_at is not None
        or reading.report_id is not None
    ):
        return None
    start = ensure_utc(reading.requested_at)
    end = ensure_utc(reading.received_at)
    oldest = now - timedelta(
        seconds=max(120, 2 * binding.cadence_s, 2 * binding.publication_s)
    )
    if (
        start < max(oldest, ensure_utc(binding.started_at))
        or not start < end <= now
        or end - start > timedelta(seconds=PASS_TIMEOUT)
        or (binding.ended_at is not None and end > ensure_utc(binding.ended_at))
    ):
        return None
    return start


def store(
    session: Session,
    binding: EnergyBinding,
    readings: tuple[MeterReading, ...],
    *,
    now: datetime,
) -> datetime | None:
    """Stage observations under the binding lock and return latest fresh time.

    For Shelly the returned freshness is about the response, and the midpoint
    orders the series. Neither represents a verified device timestamp.
    """
    assert binding.id is not None
    pending: dict[tuple[Quantity, datetime, str], EnergyReading] = {}
    latest_pending: dict[tuple[Quantity, bool], EnergyReading] = {}
    fresh: list[datetime] = []
    previous_at: dict[tuple[Quantity, bool], datetime] = {}
    for reading in readings:
        requested = None
        received = ensure_utc(reading.received_at)
        if reading.quality is ReadingQuality.QUERY_WINDOW:
            requested = _query_start(reading, binding, now)
            if requested is None:
                continue
            at = requested + (received - requested) / 2
            # Scope is the binding and quantity. These UTC bounds identify one
            # query independently of its value or its assigned counter epoch.
            key = f"query:{requested.isoformat()}/{received.isoformat()}"
        else:
            at = reading.source_at
            key = reading.report_id
            if (
                at is None
                or at < ensure_utc(binding.started_at)
                or at > now
                or key is None
            ):
                continue

        kind = quantity(reading)
        verified = requested is None
        identity = (kind, at, key)
        same_source = (
            pending.get(identity)
            or session.exec(
                select(EnergyReading)
                .where(
                    EnergyReading.binding_id == binding.id,
                    EnergyReading.quantity == kind,
                    EnergyReading.observed_at == at,
                    EnergyReading.source_key == key,
                )
                .limit(1)
            ).first()
        )
        if same_source is not None:
            if (same_source.value, same_source.unit) != (
                reading.value,
                reading.source.unit.value,
            ):
                raise ReportConflict
            if requested is not None:
                fresh.append(received)
            elif reading.quality == ReadingQuality.REPORTED:
                fresh.append(at)
            continue
        if verified and reading.quality != ReadingQuality.REPORTED:
            continue

        series = (kind, verified)
        time_source = col(EnergyReading.verified_time).is_(verified)
        if not verified:
            # Legacy unverified points have no query bounds.
            time_source &= col(EnergyReading.requested_at).is_not(None)
        latest = (
            latest_pending.get(series)
            or session.exec(
                select(EnergyReading)
                .where(
                    EnergyReading.binding_id == binding.id,
                    EnergyReading.quantity == kind,
                    time_source,
                )
                .order_by(
                    col(EnergyReading.observed_at).desc(), col(EnergyReading.id).desc()
                )
                .limit(1)
            ).first()
        )
        if latest is not None and at <= ensure_utc(latest.observed_at):
            continue
        previous_at.setdefault(
            series, ensure_utc(latest.observed_at if latest else binding.started_at)
        )
        fresh.append(at if verified else received)
        epoch = 0
        if latest is not None and kind == Quantity.ENERGY:
            # For a query pair a jump is impossible only if it exceeds the
            # power limit over the longest possible elapsed time.
            earlier = latest.observed_at if verified else latest.requested_at
            assert earlier is not None
            later = at if verified else received
            elapsed = (later - ensure_utc(earlier)) // timedelta(microseconds=1)
            delta = reading.value - latest.value
            # mWh = W * elapsed microseconds / 3,600,000. Allow the
            # recorded quantization before declaring a physical discontinuity.
            impossible = (
                delta - latest.resolution
            ) * 3_600_000 > binding.max_power_w * elapsed
            epoch = latest.epoch + int(delta < 0 or impossible)
        point = EnergyReading(
            binding_id=binding.id,
            quantity=kind,
            observed_at=at,
            requested_at=requested,
            received_at=received,
            source_key=key,
            epoch=epoch,
            value=reading.value,
            unit=reading.source.unit.value,
            verified_time=verified,
        )
        pending[identity] = latest_pending[series] = point
    session.add_all(pending.values())
    # Only the first new endpoint enclosing a finish can change that attempt.
    # Do this in the observation transaction, including after a timeout produced
    # a receipt. The settlement Job proposes corrections for issued receipts.
    for series, previous in previous_at.items():
        end = col(ProductionAttempt.finished_at)
        affected = select(col(ProductionAttempt.id)).where(
            ProductionAttempt.printer_id == binding.printer_id,
            col(ProductionAttempt.state).in_(TERMINAL),
            end > previous,
            end <= latest_pending[series].observed_at,
        )
        changed = session.execute(
            update(AttemptSettlement)
            .where(
                col(AttemptSettlement.attempt_id).in_(affected),
                col(AttemptSettlement.error_code).is_(None),
            )
            .values(due_at=now)
            .execution_options(synchronize_session=False)
            .returning(col(AttemptSettlement.attempt_id))
        ).first()
        if changed:
            nudge_after_commit(session, JobKind.PRINTING_SETTLE)
    return max(fresh, default=None)
