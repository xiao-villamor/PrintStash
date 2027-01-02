"""Match a companion's final extrusion counters to a locked local execution."""

from collections import defaultdict
from decimal import Decimal
from math import fsum, isclose

from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc
from app.db.models import (
    LocalSpoolMovement,
    PrintJob,
    PrintJobState,
    ProductionAttempt,
    SpoolReservationAttempt,
)
from app.db.models.production_attempts import ProductionAttemptSource
from app.db.models.spool_consumption import SpoolConsumptionResolution
from app.modules.printing import feed_changes, print_spools
from app.modules.printing.spool_inventory import compat, source
from app.modules.printing.spool_reservations import StockAccounting
from app.schemas.spool_compat import LengthUse
from app.schemas.spool_reservations import (
    AttemptAccountingDecision,
    DeductRoll,
    MeasuredTools,
    RollAccountingDecision,
)


def _mismatch() -> OperationError:
    return OperationError("stock_measurement_mismatch", kind=ErrorKind.CONFLICT)


def decision(
    session: Session, pending: StockAccounting, report: MeasuredTools
) -> AttemptAccountingDecision:
    """Only direct measurements for the current unchanged tool plan can settle stock."""
    job_id = pending.job_id
    if (
        job_id is None
        or not source.is_local_target(pending.selection_target)
        or pending.production_attempt_id != report.production_attempt_id
        or len(pending.spool_ids) < 2
    ):
        raise _mismatch()
    job = session.get(PrintJob, job_id)
    run = session.get(
        ProductionAttempt, report.production_attempt_id, populate_existing=True
    )
    attempt = session.get(
        SpoolReservationAttempt, pending.attempt_id, populate_existing=True
    )
    if (
        job is None
        or job.deleted_at is not None
        or job.state != PrintJobState.COMPLETED
        or job.spool_selection_target != pending.selection_target
        or job.printer_id is None
        or job.printer_id != pending.printer_id
        or attempt is None
        or attempt.dispatch_number != job.dispatch_attempts
        or attempt.production_attempt_id != report.production_attempt_id
        or run is None
        or run.job_id != job_id
        or not run.is_current
        or run.printer_id != job.printer_id
        or run.file_id != job.file_id
        or run.plate_index
        != (
            job.plate_index if job.plate_index is not None else job.external_plate_index
        )
        or run.source != ProductionAttemptSource.VAULT
        or run.state != PrintJobState.COMPLETED
        or run.observed_finished_at is None
        or run.filament_used_mm is None
        or run.filament_used_mm <= 0
        or feed_changes.took_over(session, job_id)
    ):
        raise _mismatch()
    start = job.start_requested_at or run.observed_started_at
    if start is None or not isclose(
        fsum(t.length_mm for t in report.tools),
        run.filament_used_mm,
        rel_tol=0,
        abs_tol=0.000001,
    ):
        raise _mismatch()
    plan = (
        print_spools.spools_for_jobs(session, [job_id])
        .get(job_id, print_spools.EMPTY)
        .planned
    )
    assignments = {entry.tool_index: entry.spool.spool_id for entry in plan}
    if (
        len(assignments) != len(report.tools)
        or len({t.tool_index for t in report.tools}) != len(report.tools)
        or set(assignments.values()) != set(pending.spool_ids)
    ):
        raise _mismatch()
    lengths: dict[int, list[float]] = defaultdict(list)
    revisions: dict[int, int] = {}
    for t in report.tools:
        if (
            assignments.get(t.tool_index) != t.spool_id
            or revisions.setdefault(t.spool_id, t.revision) != t.revision
        ):
            raise _mismatch()
        lengths[t.spool_id].append(t.length_mm)
    changed = session.exec(
        select(LocalSpoolMovement.id)
        .where(
            col(LocalSpoolMovement.spool_id).in_(pending.spool_ids),
            LocalSpoolMovement.created_at >= ensure_utc(start).replace(tzinfo=None),
        )
        .limit(1)
    ).first()
    if changed is not None:
        raise _mismatch()
    decisions: list[RollAccountingDecision | DeductRoll] = []
    for key, parts in lengths.items():
        row = compat.roll(session, key)
        if row.archived or row.revision != revisions[key]:
            raise _mismatch()
        length = fsum(parts)
        if length > 1_000_000_000:
            raise _mismatch()
        if length == 0:
            decisions.append(
                RollAccountingDecision(
                    spool_id=key,
                    resolution=SpoolConsumptionResolution.NO_ADJUSTMENT_NEEDED,
                )
            )
        else:
            mg = compat.usage_mg(row, LengthUse(use_length=length))
            decisions.append(
                DeductRoll(
                    spool_id=key,
                    revision=row.revision,
                    resolution="deduct",
                    grams=Decimal(mg) / 1000,
                )
            )
    return AttemptAccountingDecision(spools=decisions)
