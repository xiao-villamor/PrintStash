"""Stage physical execution evidence in the caller's PrintJob transaction."""

from collections.abc import Sequence
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timedelta

from printstash_core.printers import ProviderRun
from sqlalchemy import ColumnElement, func
from sqlalchemy.orm import aliased
from sqlmodel import Session, col, delete, select, update

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc
from app.db.models import (
    AnalyticsFactKind,
    Printer,
    PrinterProvider,
    PrintJob,
    PrintJobFeedAssignment,
    PrintJobSpool,
    PrintJobState,
    PrintSpoolRole,
)
from app.db.models.production_attempts import (
    ACTIVE,
    TERMINAL,
    AttemptEnergySource,
    ProductionAttempt,
    ProductionAttemptSource,
)
from app.db.models.types import (
    DISPATCH_OUTCOME_UNKNOWN,
    PRINT_END_UNEXPLAINED,
    PROVIDER_JOB_DISAPPEARED,
    AttemptOutcome,
)
from app.db.scopes import trashed
from app.db.transactions import begin_write
from app.modules.administration.audit import insert_audited_rows
from app.modules.analytics.outbox import record_cost_changes
from app.modules.printing import (
    attempt_shares,
    failure_categories,
    feed_changes,
    spool_receipts,
    spool_reservations,
)
from app.modules.printing.attempt_shares import Counter
from app.modules.printing.energy import sampling
from app.modules.printing.expenses import jobs as settlement_jobs
from app.modules.printing.expenses import late_material
from app.modules.printing.failure_alerts import watches as failure_watches
from app.modules.printing.feed_assignments import selections_for_jobs
from app.modules.printing.print_spools import ReportedSpool, spools_for_jobs

_CLOCK_CHANGE = timedelta(minutes=1)


def _naive_utc(moment: datetime | None) -> datetime | None:
    return ensure_utc(moment).replace(tzinfo=None) if moment is not None else None


def attempt_outcome(state: PrintJobState, error: str | None) -> AttemptOutcome:
    """What an ended run counts as, which is no failure when nobody knows."""
    if state is PrintJobState.FAILED and error == PRINT_END_UNEXPLAINED:
        return AttemptOutcome.UNKNOWN
    return AttemptOutcome(state.value)


def lock_printer(session: Session, printer_id: int) -> None:
    """Serialize physical observations with history imports for the printer."""
    # PostgreSQL's NO KEY UPDATE lock lets a concurrent dispatch insert
    # its printer FK while we wait for that dispatch to release its job row.
    session.exec(
        select(col(Printer.id))
        .where(Printer.id == printer_id)
        .with_for_update(key_share=True)
    ).one_or_none()


def lock_job(session: Session, job_id: int) -> PrintJob | None:
    """Reload under the caller's SQLite writer reservation or PostgreSQL row lock."""
    return session.exec(
        select(PrintJob)
        .where(PrintJob.id == job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()


def record(
    session: Session,
    job: PrintJob,
    *,
    observed: bool = False,
    end_observed: bool | None = None,
    terminal_usage: bool = False,
    receipt_id: int | None = None,
) -> ProductionAttempt | None:
    """Capture the current execution after updating its job and legacy costs.

    A real terminal report can prove execution without proving a start time.
    Queue admission, transport failure and upload-only completion supply no
    such evidence. The caller serializes mutations to the job.
    """
    assert job.id is not None
    if job.state not in ACTIVE | TERMINAL:
        return None
    begin_write(session, immediate=True)
    attempt = session.exec(
        select(ProductionAttempt)
        .where(ProductionAttempt.job_id == job.id, col(ProductionAttempt.is_current))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    first_observation = attempt is None
    previous_facts = _costed_run(attempt)
    previous_state = attempt.state if attempt is not None else None
    previous_material = attempt.gcode_material_evidence if attempt is not None else None
    if attempt is None:
        if not (
            observed
            or job.state in ACTIVE
            or job.started_at is not None
            or job.provider_started_at is not None
            or job.source in {"manual", "printer_history"}
        ):
            return None
        ordinal = session.exec(
            select(func.max(ProductionAttempt.ordinal)).where(
                ProductionAttempt.job_id == job.id
            )
        ).one()
        printer = (
            session.get(Printer, job.printer_id) if job.printer_id is not None else None
        )
        attempt = _new_attempt(
            job, (ordinal or 0) + 1, printer.provider if printer else None
        )
        session.add(attempt)

    _copy_job(
        attempt,
        job,
        end_observed=end_observed if end_observed is not None else first_observation,
        earlier=attempt_shares.before_current(session, [job.id]).get(job.id, [])
        if attempt.ordinal > 1
        else [],
    )
    _set_window(attempt)
    if _costed_run(attempt) != previous_facts:
        session.flush()
        assert attempt.id is not None
        record_cost_changes(session, AnalyticsFactKind.COST_ATTEMPT, [attempt.id])
    if (
        first_observation
        and attempt.source is not ProductionAttemptSource.PRINTER_HISTORY
    ):
        late_material.capture(session, attempt)
    state_changed = previous_state != attempt.state
    if state_changed:
        if job.printer_id is not None and job.source not in {
            "printer_history",
            "manual",
        }:
            sampling.request(session, job.printer_id)
            failure_watches.print_changed(session, job.printer_id)
    if state_changed or previous_material != attempt.gcode_material_evidence:
        settlement_jobs.request(session, attempt)
    if terminal_usage and job.spool_selection_target is not None:
        session.flush()
        assert attempt.id is not None
        spool_reservations.stage_terminal(
            session, job, production_attempt_id=attempt.id, receipt_id=receipt_id
        )
    return attempt


def _costed_run(attempt: ProductionAttempt | None) -> tuple[object, ...] | None:
    """What cost reports show of a finished run besides its receipt."""
    if attempt is None or attempt.state not in TERMINAL or attempt.finished_at is None:
        return None
    return (
        attempt.state,
        attempt.started_at,
        attempt.finished_at,
        attempt.printer_id,
        attempt.model_id,
    )


def _new_attempt(
    job: PrintJob, ordinal: int, provider: PrinterProvider | None
) -> ProductionAttempt:
    assert job.id is not None
    return ProductionAttempt(
        job_id=job.id,
        historical_job_id=job.id,
        ordinal=ordinal,
        printer_id=job.printer_id,
        provider=provider,
        file_id=job.file_id,
        model_id=job.model_id,
        plate_index=_job_plate(job),
        remote_filename=job.remote_filename,
        source=ProductionAttemptSource(job.source),
        state=job.state,
        progress=job.progress,
    )


def _job_plate(job: PrintJob) -> int | None:
    return job.plate_index if job.plate_index is not None else job.external_plate_index


def _copy_job(
    attempt: ProductionAttempt,
    job: PrintJob,
    *,
    end_observed: bool,
    earlier: Sequence[ProductionAttempt] = (),
) -> None:
    frozen_material = attempt.material_extraction_state is not None
    ended_before = attempt.id is not None and attempt.state in TERMINAL
    if not frozen_material:
        attempt.file_id = job.file_id
        attempt.model_id = job.model_id
        attempt.plate_index = _job_plate(job)
    elif (attempt.file_id, attempt.model_id, attempt.plate_index) != (
        job.file_id,
        job.model_id,
        _job_plate(job),
    ):
        late_material.require_review(attempt, "revision_or_plate_changed")
    attempt.state = job.state
    attempt.progress = job.progress
    attempt.error = job.error
    attempt.provider_job_id = job.provider_job_id
    attempt.external_task_id = job.external_task_id
    attempt.external_subtask_id = job.external_subtask_id
    attempt.external_project_id = job.external_project_id
    if attempt.provider_started_at is None:
        attempt.provider_started_at = _naive_utc(job.provider_started_at)
    if job.source != "printer_history":
        attempt.observed_started_at = _naive_utc(job.started_at)
        if end_observed:
            attempt.observed_finished_at = _naive_utc(job.finished_at)
    elif job.provider_started_at not in (None, job.started_at):
        attempt.observed_started_at = _naive_utc(job.started_at)
    if attempt.elapsed_known is not None or not ended_before:
        told_by_history = (
            attempt.elapsed_known is True and attempt.provider_finished_at is not None
        )
        attempt.elapsed_known = job.elapsed_known or told_by_history
    attempt.actual_duration_s = job.actual_duration_s
    attempt.filament_used_mm = job.filament_used_mm
    attempt.filament_used_g = job.filament_used_g
    attempt.filament_g_effective = job.filament_g_effective
    # A tracked attempt keeps its original material terms even if the mutable
    # job's completion path has since priced it against the current catalog.
    if not frozen_material:
        attempt.cost = job.cost
        if attempt.production_rates is None:
            attempt.production_rates = deepcopy(job.production_rates)
    _copy_observed_time(attempt, job)
    attempt.production_cost = deepcopy(job.production_cost)
    if job.energy_kwh is not None and not earlier:
        attempt.energy_kwh = job.energy_kwh
    if earlier:
        attempt_shares.take_share(attempt, job, earlier)


def _copy_observed_time(attempt: ProductionAttempt, job: PrintJob) -> None:
    """Follow what the job learns about its time after its rates were frozen."""
    if attempt.production_rates is None:
        return
    unseen = {"last_seen_printing": None, "stopped_seconds": 0}
    told = unseen | (job.production_rates or {})
    learned = {key: told[key] for key in unseen}
    if any((unseen | attempt.production_rates)[key] != learned[key] for key in unseen):
        attempt.production_rates = attempt.production_rates | learned


def stage_history(
    session: Session,
    printer: Printer,
    recorded: dict[int, tuple[PrintJob, ProviderRun, bool]],
    new: Sequence[tuple[PrintJob, ProviderRun]],
    *,
    terminal_receipts: dict[int, int | None],
) -> None:
    """Capture one history page with batched reads and inserts."""
    current = {}
    ordinals = {}
    if recorded:
        current = {
            row.job_id: row
            for row in session.exec(
                select(ProductionAttempt)
                .where(
                    col(ProductionAttempt.job_id).in_(recorded),
                    col(ProductionAttempt.is_current),
                )
                .order_by(col(ProductionAttempt.id))
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        }
        missing = recorded.keys() - current.keys()
        if missing:
            ordinals = dict(
                session.exec(
                    select(
                        col(ProductionAttempt.job_id),
                        func.max(ProductionAttempt.ordinal),
                    )
                    .where(col(ProductionAttempt.job_id).in_(missing))
                    .group_by(col(ProductionAttempt.job_id))
                ).all()
            )

    earlier = attempt_shares.before_current(
        session,
        [
            job_id
            for job_id in recorded
            if job_id in current and current[job_id].ordinal > 1
        ],
    )
    created = []
    for job_id, (job, run, end_observed) in recorded.items():
        attempt = current.get(job_id)
        new_observation = attempt is None
        if attempt is None:
            attempt = _new_attempt(job, ordinals.get(job_id, 0) + 1, printer.provider)
            created.append(attempt)
        _copy_job(
            attempt,
            job,
            end_observed=new_observation and end_observed,
            earlier=earlier.get(job_id, []),
        )
        _merge_history(attempt, run)
    for job, run in new:
        attempt = _new_attempt(job, 1, printer.provider)
        _copy_job(attempt, job, end_observed=False)
        _merge_history(attempt, run)
        created.append(attempt)

    identities = insert_audited_rows(session, created, ProductionAttempt.job_id)
    changed = {
        row.id
        for row in current.values()
        if row.id is not None and session.is_modified(row)
    }
    settlement_jobs.request_history(session, changed | set(identities.values()))
    for job_id, receipt_id in terminal_receipts.items():
        attempt = current.get(job_id)
        attempt_id = attempt.id if attempt is not None else identities[job_id]
        assert attempt_id is not None
        spool_reservations.stage_terminal(
            session,
            recorded[job_id][0],
            production_attempt_id=attempt_id,
            receipt_id=receipt_id,
        )


def _start_of_window(
    attempt: ProductionAttempt, end: datetime | None
) -> datetime | None:
    """The printer's own start, unless its clock was wrong when the run began.

    A Klipper host without a battery clock boots with an old date and corrects
    it later, often during the print. The start it told then disagrees with when
    the print was seen, and only its end and its length can be trusted.
    """
    told, seen = attempt.provider_started_at, attempt.observed_started_at
    if (
        told is None
        or seen is None
        or attempt.provider is not PrinterProvider.MOONRAKER
    ):
        return told or seen
    if attempt.source is ProductionAttemptSource.PRINTER_HISTORY:
        return seen
    if end is None or attempt.actual_duration_s is None:
        return told
    lasted = timedelta(seconds=attempt.actual_duration_s)
    if told - _CLOCK_CHANGE <= seen <= told + lasted + _CLOCK_CHANGE:
        return told
    return end - lasted


def _set_window(attempt: ProductionAttempt) -> None:
    end = attempt.provider_finished_at or attempt.observed_finished_at
    start = _start_of_window(attempt, end)
    if start is not None and end is not None and end < start:
        # Keep conflicting source timestamps for review. The normalized
        # window has no accepted end until the conflict is reconciled.
        end = None
    attempt.started_at = start if attempt.printer_id is not None else None
    attempt.finished_at = end


def _merge_history(attempt: ProductionAttempt, run: ProviderRun) -> None:
    if attempt.provider_started_at is None:
        attempt.provider_started_at = _naive_utc(run.started_at)
    if run.finished_at is not None:
        attempt.provider_finished_at = _naive_utc(run.finished_at)
        if not run.cut_short:
            attempt.elapsed_known = True
    if attempt.provider_job_id is None:
        attempt.provider_job_id = run.run_id
    if attempt.actual_duration_s is None and run.observed_duration_s is not None:
        attempt.actual_duration_s = run.observed_duration_s
    if attempt.filament_used_mm is None:
        attempt.filament_used_mm = run.filament_used_mm
    if run.energy_fields:
        attempt.energy_fields = [asdict(field) for field in run.energy_fields]
    if run.energy_kwh is not None and (
        not run.energy_fields
        or (len(run.energy_fields) == 1 and run.energy_fields[0].per_job)
    ):
        attempt.provider_energy_kwh = run.energy_kwh
        if attempt.energy_kwh in (None, run.energy_kwh):
            attempt.energy_kwh = run.energy_kwh
            attempt.energy_source = AttemptEnergySource.PROVIDER_HISTORY
    _set_window(attempt)


def reconcile_history(
    session: Session,
    attempt: ProductionAttempt,
    run: ProviderRun,
    state: PrintJobState,
    reported_spools: Sequence[ReportedSpool],
) -> bool:
    """Recover late provider facts without reopening a reused job or its cost."""
    fields = attempt.model_dump()
    if attempt.error == PROVIDER_JOB_DISAPPEARED:
        attempt.state = state
        attempt.error = failure_categories.history_error(attempt.provider, run.status)
        if state is PrintJobState.COMPLETED:
            attempt.progress = 1.0
    energy = attempt.energy_kwh
    filled = attempt_shares.fill_from_history(
        session,
        attempt,
        {
            Counter.DURATION: run.observed_duration_s,
            Counter.FILAMENT: run.filament_used_mm,
        },
    )
    _merge_history(attempt, run)
    if filled or attempt.energy_kwh != energy:
        others = attempt_shares.total_again(session, attempt)
        for row in others:
            _set_window(row)
        settlement_jobs.request_history(
            session,
            {row.id for row in others if row.id is not None and row.state in TERMINAL},
        )
    if reported_spools:
        evidence = attempt.material_evidence or {}
        incoming = {entry.provider for entry in reported_spools}
        remaining = [
            entry
            for entry in evidence.get("reported_spools", [])
            if entry["provider"] not in incoming
        ]
        attempt.material_evidence = {
            **evidence,
            "reported_spools": remaining + [asdict(entry) for entry in reported_spools],
        }
    return fields != attempt.model_dump()


def retire_for_retry(session: Session, job: PrintJob) -> ProductionAttempt | None:
    """Preserve the old execution, then clear execution data from the queue row."""
    bound = job.spool_selection_target is not None
    if bound and job.error == DISPATCH_OUTCOME_UNKNOWN:
        raise OperationError("stock_accounting_pending", kind=ErrorKind.CONFLICT)
    attempt = (
        record(session, job) if job.error != "operator_confirmed_not_printed" else None
    )
    assert job.id is not None
    if bound:
        spool_reservations.lock_stock(session)
        if (
            attempt is not None
            and job.printer_id is not None
            and attempt.state in TERMINAL
            and (
                attempt.observed_finished_at is not None
                or attempt.provider_finished_at is not None
            )
        ):
            session.flush()
            assert attempt.id is not None
            spool_reservations.stage_terminal(
                session,
                job,
                production_attempt_id=attempt.id,
                receipt_id=spool_receipts.current_finalized_id(session, job),
            )
        spool_receipts.retire_for_retry(session, job.id)
    if attempt is not None:
        attempt.is_current = False
        spools = spools_for_jobs(session, {job.id}).get(job.id)
        feeds = selections_for_jobs(session, {job.id}).get(job.id, [])
        if spools is not None or feeds:
            attempt.material_evidence = {
                "planned_spools": [asdict(entry) for entry in spools.planned]
                if spools
                else [],
                "reported_spools": [asdict(entry) for entry in spools.reported]
                if spools
                else [],
                "feeds": [
                    row.model_dump(
                        include={
                            "filament_index",
                            "slot_key",
                            "expected_tray_uuid",
                            "initial_remain_percent",
                            "printer_estimated_usage_pct_points",
                            "spool_replaced",
                        }
                    )
                    for row in feeds
                ],
            }

    job.progress = 0.0
    job.started_at = None
    job.start_time_known = False
    job.finished_at = None
    job.finish_time_known = False
    job.provider_job_id = None
    job.provider_started_at = None
    job.external_display_name = None
    job.external_task_id = None
    job.external_subtask_id = None
    job.external_project_id = None
    job.external_profile_id = None
    job.external_gcode_file = None
    job.external_plate_index = None
    job.external_current_layer = None
    job.external_total_layers = None
    job.external_nozzle_diameter = None
    job.actual_duration_s = None
    job.energy_kwh = None
    job.filament_used_mm = None
    job.filament_used_g = None
    job.filament_g_effective = None
    job.cost = None
    job.production_rates = None
    job.production_cost = None
    session.exec(
        delete(PrintJobSpool).where(
            col(PrintJobSpool.print_job_id) == job.id,
            col(PrintJobSpool.role) == PrintSpoolRole.REPORTED,
        )
    )
    feed_changes.forget(session, job.id)
    session.exec(
        update(PrintJobFeedAssignment)
        .where(col(PrintJobFeedAssignment.job_id) == job.id)
        .values(
            initial_remain_percent=None,
            printer_estimated_usage_pct_points=None,
            spool_replaced=False,
        )
    )
    return attempt


def _last_seen_printing(attempt: ProductionAttempt, lost_at: datetime) -> datetime:
    """The end of a run that vanished: no later than when it was missed."""
    if attempt.observed_started_at is None or attempt.actual_duration_s is None:
        return lost_at
    lasted = timedelta(seconds=attempt.actual_duration_s)
    return min(lost_at, attempt.observed_started_at + lasted)


def retire_for_resumption(
    session: Session, job: PrintJob, readings: attempt_shares.Readings
) -> None:
    """Preserve the interrupted execution of a print its printer goes on with.

    The run that takes over proves that this one ended, which a print missing
    from its printer does not. Without an end no cost report shows its part.
    """
    rates, lost_at = job.production_rates, _naive_utc(job.finished_at)
    attempt = retire_for_retry(session, job)
    job.production_rates = rates
    if attempt is None:
        return
    attempt_shares.mark_resumed(attempt, readings)
    if attempt.finished_at is None and lost_at is not None:
        attempt.observed_finished_at = _last_seen_printing(attempt, lost_at)
        _set_window(attempt)
        session.flush()
        assert attempt.id is not None
        record_cost_changes(session, AnalyticsFactKind.COST_ATTEMPT, [attempt.id])
        settlement_jobs.request(session, attempt)


def replays_retired_run(
    session: Session,
    printer_id: int,
    filename: str,
    run_id: str | None,
    started_at: datetime | None,
    *,
    terminal: bool,
) -> bool:
    """Recognize a late live report after its PrintJob was requeued or removed."""
    if started_at is None and not terminal:
        return False
    retired = ~col(ProductionAttempt.is_current)
    if run_id is not None and started_at is not None:
        retired |= finished_outside_history()
    query = select(col(ProductionAttempt.id)).where(
        col(ProductionAttempt.printer_id) == printer_id, retired
    )
    if run_id is None or started_at is None:
        query = query.where(col(ProductionAttempt.remote_filename) == filename)
    if run_id is None and started_at is None:
        # Without provider identity, a terminal tick during the requeue gap
        # cannot establish a second run. Let history or a new start identify it.
        query = query.join(
            PrintJob, col(PrintJob.id) == col(ProductionAttempt.job_id)
        ).where(col(PrintJob.state) == PrintJobState.QUEUED)
    elif run_id is not None:
        query = query.where(col(ProductionAttempt.provider_job_id) == run_id)
    if started_at is not None:
        start = _naive_utc(started_at)
        assert start is not None
        tolerance = timedelta(seconds=2)
        query = query.where(
            col(ProductionAttempt.provider_started_at).between(
                start - tolerance, start + tolerance
            )
        )
    if run_id is not None and started_at is not None:
        provider = col(ProductionAttempt.provider)
        named = query.where(provider.in_(tuple(PrinterProvider)))
        legacy = query.where(provider.is_(None))
        return session.exec(select(named.union_all(legacy).exists())).one()
    return session.exec(query.limit(1)).first() is not None


def finished_outside_history() -> ColumnElement[bool]:
    """Finished executions whose PrintJob was purged or deleted from history."""
    job = aliased(PrintJob)
    deleted = (
        select(job.id).where(job.id == ProductionAttempt.job_id, trashed(job)).exists()
    )
    return col(ProductionAttempt.state).in_(TERMINAL) & (
        col(ProductionAttempt.job_id).is_(None) | deleted
    )


def last_run_outside_history(
    session: Session, printer_id: int
) -> ProductionAttempt | None:
    """The printer's last finished execution, when no PrintJob shows it any more."""
    last = (
        select(col(ProductionAttempt.id))
        .where(
            ProductionAttempt.printer_id == printer_id,
            col(ProductionAttempt.state).in_(TERMINAL),
            col(ProductionAttempt.finished_at).is_not(None),
        )
        .order_by(
            col(ProductionAttempt.finished_at).desc(), col(ProductionAttempt.id).desc()
        )
        .limit(1)
        .scalar_subquery()
    )
    return session.exec(
        select(ProductionAttempt).where(
            ProductionAttempt.id == last, finished_outside_history()
        )
    ).one_or_none()


def historical_attempt(
    job: PrintJob, provider: PrinterProvider | None
) -> ProductionAttempt:
    """Only frozen evidence survives an upgrade. No modern price or meter is inferred."""
    row = _new_attempt(job, 1, provider)
    _copy_job(row, job, end_observed=True)
    row.elapsed_known = job.elapsed_known or None
    if job.source == "printer_history":
        row.provider_started_at = _naive_utc(job.provider_started_at or job.started_at)
        row.provider_finished_at = _naive_utc(job.finished_at)
    _set_window(row)
    return row
