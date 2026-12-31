"""Own the completion receipt and the single, non-repeatable Spoolman request."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from typing import Protocol, runtime_checkable
from uuid import UUID

from printstash_core.printers.moonraker_spoolman import (
    SpoolmanComponentAbsent,
    SpoolmanNativeStatus,
    SpoolmanObservation,
    SpoolmanUnavailable,
    SpoolmanUnavailableReason,
)
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql import ColumnElement
from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    Printer,
    PrinterProvider,
    PrintJob,
    PrintJobState,
    SystemConfig,
)
from app.db.models.spool_consumption import (
    SpoolConsumptionReason as Reason,
)
from app.db.models.spool_consumption import (
    SpoolConsumptionReceipt,
)
from app.db.models.spool_consumption import (
    SpoolConsumptionState as State,
)
from app.db.session import SessionFactory
from app.db.transactions import begin_write
from app.modules.printing import (
    print_results,
    print_spools,
    production_attempts,
    spool_receipts,
    spool_reservations,
    spoolman_editing,
)
from app.modules.printing.printer_reports import ReportedRun
from app.modules.printing.spoolman import (
    SpoolmanClient,
    SpoolmanError,
)
from app.modules.printing.start_evidence import confirmed_start_owns_run

logger = get_logger(__name__)

# The sender must begin within the initial window. A separate, longer guard
# keeps the manual action disabled across a process crash or an ordinary timeout.
PROBE_WINDOW = timedelta(seconds=10)
SEND_WINDOW = timedelta(seconds=2)
FLIGHT_DURATION = timedelta(seconds=30)
REQUEST_TIMEOUT = 4.0


@runtime_checkable
class Inspector(Protocol):
    async def inspect_spoolman(self) -> SpoolmanObservation: ...

    async def aclose(self) -> None: ...


@dataclass(frozen=True)
class RunIdentity:
    filename: str
    run_id: str
    started_at: datetime

    def matches(self, job: PrintJob) -> bool:
        return (
            self.filename == job.remote_filename
            and self.run_id == job.provider_job_id
            and self.started_at == job.provider_started_at
        )

    @property
    def reported(self) -> ReportedRun:
        return ReportedRun(self.run_id, self.started_at)

    def physical_key(self, instance_id: UUID) -> str:
        # The controller namespace survives local aliases, deleted printer rows,
        # and a Spoolman destination change. Run IDs can be reused by Moonraker.
        payload = json.dumps(
            [instance_id.hex, self.run_id, self.started_at.isoformat(), self.filename],
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode()).hexdigest()


@dataclass(frozen=True)
class SettingsVersion:
    epoch: str
    spoolman: int
    printer: int
    selection_target: str | None


@dataclass(frozen=True)
class WatchedStart:
    identity: RunIdentity
    settings: SettingsVersion
    spool_id: int
    observation: SpoolmanObservation


@dataclass(frozen=True)
class ObservedRunMeasurement:
    identity: RunIdentity
    used_mm: float


@dataclass(frozen=True)
class MeasuredRun:
    start: WatchedStart
    used_mm: float


@dataclass(frozen=True)
class Completion:
    receipt_id: int
    printer_id: int
    job_id: int
    measured: MeasuredRun


@dataclass(frozen=True)
class StagedCompletion:
    receipt_id: int
    dispatch: Completion | None


@dataclass(frozen=True)
class _Dispatch:
    receipt_id: int
    spool_id: int
    grams: float
    base_url: str
    api_key: str | None
    send_until: datetime
    settings_epoch: str
    physical_key: str
    edit_version: int
    selection_target: str


_OBSERVATION_REASONS = {
    SpoolmanUnavailableReason.ACCESS_DENIED: Reason.PROVIDER_PERMISSION_DENIED,
    SpoolmanUnavailableReason.TIMEOUT: Reason.PROVIDER_TIMEOUT,
    SpoolmanUnavailableReason.COMPONENT_FAILED: Reason.EVIDENCE_INCOMPLETE,
    SpoolmanUnavailableReason.INCONSISTENT_COMPONENT: Reason.EVIDENCE_INCOMPLETE,
    SpoolmanUnavailableReason.INVALID_RESPONSE: Reason.EVIDENCE_INCOMPLETE,
    SpoolmanUnavailableReason.INSTANCE_IDENTITY_UNAVAILABLE: Reason.CONTROLLER_IDENTITY_UNAVAILABLE,
    SpoolmanUnavailableReason.HTTP_ERROR: Reason.PROVIDER_UNAVAILABLE,
    SpoolmanUnavailableReason.TRANSPORT_ERROR: Reason.PROVIDER_UNAVAILABLE,
}


async def inspect(client: Inspector) -> SpoolmanObservation:
    try:
        async with asyncio.timeout(6):
            return await client.inspect_spoolman()
    except TimeoutError:
        return SpoolmanUnavailable(utcnow(), SpoolmanUnavailableReason.TIMEOUT)


def unavailable_reason(observation: SpoolmanUnavailable) -> Reason:
    return _OBSERVATION_REASONS[observation.reason]


def native_reason(observation: SpoolmanNativeStatus, spool_id: int | None) -> Reason:
    if spool_id is None:
        if observation.connected and observation.active_spool_id is not None:
            return Reason.NATIVE_ACTIVE
        if observation.pending_spool_ids:
            return Reason.NATIVE_PENDING
    else:
        if spool_id in observation.pending_spool_ids:
            return Reason.NATIVE_PENDING
        if observation.connected and observation.active_spool_id == spool_id:
            return Reason.NATIVE_ACTIVE
    if not observation.connected:
        return Reason.NATIVE_OFFLINE
    if observation.active_spool_id is None and not observation.pending_spool_ids:
        return Reason.NATIVE_INACTIVE
    return Reason.SPOOL_MISMATCH


def _current_version(
    session: Session, printer: Printer
) -> tuple[SettingsVersion, SystemConfig | None]:
    edit, config = spoolman_editing.read(session)
    return SettingsVersion(
        edit.edit_epoch,
        edit.edit_version,
        printer.edit_version,
        spoolman_editing.inventory_target(edit, config),
    ), config


def _eligible(config: SystemConfig | None) -> bool:
    return bool(config and config.spoolman_enabled and config.spoolman_write_enabled)


def start_settings(
    factory: SessionFactory,
    printer_id: int,
    printer_version: int,
    printer_epoch: str,
    job_id: int,
    identity: RunIdentity,
) -> tuple[SettingsVersion, int] | None:
    with factory.session() as session:
        printer = session.get(Printer, printer_id)
        job = session.get(PrintJob, job_id)
        if (
            printer is None
            or printer.deleted_at is not None
            or printer.provider is not PrinterProvider.MOONRAKER
            or printer.edit_version != printer_version
            or job is None
            or job.printer_id != printer_id
            or job.deleted_at is not None
            or job.dedupe_absorbed_at is not None
            or job.finished_at is not None
            or job.spool_id is None
            or job.spool_id <= 0
            or not identity.matches(job)
        ):
            return None
        version, config = _current_version(session, printer)
        if (
            version.epoch != printer_epoch
            or not _eligible(config)
            or job.spool_selection_target is None
            or job.spool_selection_target != version.selection_target
        ):
            return None
        return version, job.spool_id


def lock_printer(session: Session, printer_id: int) -> Printer | None:
    begin_write(session, immediate=True)
    return session.exec(
        select(Printer)
        .where(col(Printer.id) == printer_id)
        .with_for_update(key_share=True)
    ).one_or_none()


def _new_receipt(
    job: PrintJob, printer: Printer, version: SettingsVersion, *, state: State
) -> SpoolConsumptionReceipt:
    assert job.id is not None and printer.id is not None and job.spool_id is not None
    return SpoolConsumptionReceipt(
        print_job_ref=job.id,
        print_job_id=job.id,
        printer_id=printer.id,
        printer_name=printer.name,
        spool_id=job.spool_id,
        spool_selection_target=job.spool_selection_target,
        settings_epoch=version.epoch,
        settings_version=version.spoolman,
        state=state,
        reason=Reason.ATTEMPT_UNVERIFIED,
    )


def remember_start(
    factory: SessionFactory, printer_id: int, job_id: int, start: WatchedStart
) -> bool:
    with factory.session() as session:
        printer = lock_printer(session, printer_id)
        job = production_attempts.lock_job(session, job_id)
        if printer is None or job is None or job.finished_at is not None:
            return False
        version, config = _current_version(session, printer)
        if (
            printer.deleted_at is not None
            or job.deleted_at is not None
            or job.dedupe_absorbed_at is not None
            or job.printer_id != printer_id
            or not start.identity.matches(job)
            or job.spool_id != start.spool_id
            or job.spool_selection_target is None
            or job.spool_selection_target != version.selection_target
            or version != start.settings
            or not _eligible(config)
        ):
            return False
        receipt = spool_receipts.for_job(session, job_id)
        if receipt is None:
            basis = print_results.filament_mass_basis(session, job)
            if basis is None:
                return False
            receipt = _new_receipt(job, printer, version, state=State.OBSERVING)
            receipt.observed_diameter_mm = basis.diameter_mm
            receipt.observed_density_g_cm3 = basis.density_g_cm3
            receipt.observed_at = start.observation.observed_at.replace(tzinfo=None)
            session.add(receipt)
            session.commit()
            return True
        return (
            receipt.state is State.OBSERVING
            and receipt.spool_id == job.spool_id
            and receipt.settings_epoch == version.epoch
            and receipt.settings_version == version.spoolman
        )


def _positive_weight(job: PrintJob) -> float | None:
    grams = job.filament_used_g
    used_mm = job.filament_used_mm
    if (
        grams is not None
        and isfinite(grams)
        and grams > 0
        and used_mm is not None
        and isfinite(used_mm)
        and used_mm > 0
    ):
        return grams
    return None


def _observed_basis(
    receipt: SpoolConsumptionReceipt,
) -> print_results.FilamentMassBasis | None:
    diameter = receipt.observed_diameter_mm
    density = receipt.observed_density_g_cm3
    if diameter is None or density is None:
        return None
    return print_results.FilamentMassBasis(diameter, density)


def _apply_measurement(
    receipt: SpoolConsumptionReceipt, job: PrintJob, used_mm: float
) -> float | None:
    basis = _observed_basis(receipt)
    grams = basis.grams(used_mm) if basis is not None else None
    if grams is not None:
        job.filament_used_mm = used_mm
        job.filament_used_g = grams
    return grams


def _finish_receipt(
    session: Session,
    receipt: SpoolConsumptionReceipt,
    job: PrintJob,
    grams: float,
    reason: Reason,
) -> None:
    assert job.finished_at is not None
    receipt.state = State.NEEDS_REVIEW
    receipt.reason = reason
    receipt.grams = grams
    receipt.finished_at = ensure_utc(job.finished_at).replace(tzinfo=None)
    receipt.edit_version += 1
    session.add(receipt)


def stage_completion(
    session: Session,
    job: PrintJob,
    printer: Printer,
    measured: MeasuredRun | None,
    *,
    observed: ObservedRunMeasurement | None = None,
) -> StagedCompletion | None:
    """Stage usage evidence in the owning live completion transaction."""
    if printer.provider is not PrinterProvider.MOONRAKER:
        return None
    assert job.id is not None and printer.id is not None
    if job.spool_selection_target is not None:
        spool_reservations.lock_stock(session)
    receipt = spool_receipts.for_job(session, job.id)
    if receipt is not None:
        if receipt.state is not State.OBSERVING:
            return None
        if observed is None or not observed.identity.matches(job):
            # A zero sampled during printing is preliminary. Keep the
            # observation open for exact history when the end is unmeasured.
            if job.filament_used_mm == 0:
                job.filament_used_mm = None
                job.filament_used_g = None
            return None
        grams = _apply_measurement(receipt, job, observed.used_mm)
        if grams == 0:
            session.delete(receipt)
            return None
    else:
        grams = _positive_weight(job)
    if grams is None:
        return None
    # Keep the measurement for history even when an operator already
    # settled this attempt. That decision closes the receipt path.
    if (
        job.spool_selection_target is not None
        and spool_reservations.accounting_resolved(session, job)
    ):
        if receipt is not None:
            session.delete(receipt)
        return None
    version, config = _current_version(session, printer)
    start = measured.start if measured is not None else None
    if receipt is None:
        if not _eligible(config) or job.spool_id is None or job.spool_id <= 0:
            return None
        receipt = _new_receipt(job, printer, version, state=State.OBSERVING)
        start = None
    if config is None or not config.spoolman_enabled:
        reason = Reason.INTEGRATION_DISABLED
    elif not config.spoolman_write_enabled:
        reason = Reason.WRITE_DISABLED
    elif not config.spoolman_base_url:
        reason = Reason.NOT_CONFIGURED
    elif receipt.spool_selection_target is None:
        reason = Reason.SPOOL_SELECTION_UNVERIFIED
    elif (
        receipt.spool_selection_target != version.selection_target
        or receipt.spool_selection_target != job.spool_selection_target
    ):
        reason = Reason.SPOOL_SELECTION_TARGET_CHANGED
    elif (
        receipt.spool_id != job.spool_id
        or (start is not None and version != start.settings)
        or receipt.settings_epoch != version.epoch
        or receipt.settings_version != version.spoolman
    ):
        reason = Reason.CONFIGURATION_CHANGED
    elif (
        start is None
        or not start.identity.matches(job)
        or start.spool_id != receipt.spool_id
        or measured is None
        or observed is None
        or measured.used_mm != observed.used_mm
        or not confirmed_start_owns_run(job, start.identity.reported)
    ):
        reason = Reason.ATTEMPT_UNVERIFIED
    else:
        reason = Reason.INTERRUPTED_BEFORE_DISPATCH
    _finish_receipt(session, receipt, job, grams, reason)
    if job.spool_selection_target is None:
        return None
    if reason is Reason.INTERRUPTED_BEFORE_DISPATCH:
        receipt.flight_until = ensure_utc(utcnow()).replace(tzinfo=None) + PROBE_WINDOW
    session.flush()
    assert receipt.id is not None
    dispatch = (
        Completion(receipt.id, printer.id, job.id, measured)
        if reason is Reason.INTERRUPTED_BEFORE_DISPATCH and measured is not None
        else None
    )
    return StagedCompletion(receipt.id, dispatch)


def discard_start(session: Session, job_id: int) -> None:
    receipt = spool_receipts.for_job(session, job_id)
    if receipt is not None and receipt.state is State.OBSERVING:
        session.delete(receipt)


def discard_starts(session: Session, job_scope: ColumnElement[bool]) -> None:
    """Remove only unclosed observations when their original jobs are retired."""
    jobs = select(col(PrintJob.id)).where(job_scope)
    session.exec(
        delete(SpoolConsumptionReceipt).where(
            col(SpoolConsumptionReceipt.print_job_ref).in_(jobs),
            col(SpoolConsumptionReceipt.state) == State.OBSERVING,
        )
    )


def discard_orphaned_starts(session: Session) -> None:
    """Prune unclosed observations detached by the job foreign key."""
    session.exec(
        delete(SpoolConsumptionReceipt).where(
            col(SpoolConsumptionReceipt.print_job_ref).is_(None),
            col(SpoolConsumptionReceipt.state) == State.OBSERVING,
        )
    )


def stage_import_completion(session: Session, job: PrintJob, used_mm: float) -> bool:
    """Settle an observed attempt under the history writer's stock lock."""
    if job.id is None:
        return False
    receipt = spool_receipts.for_job(session, job.id)
    if receipt is None or receipt.state is not State.OBSERVING:
        return False
    grams = _apply_measurement(receipt, job, used_mm)
    if grams is None:
        return False
    # Statistics use the measured weight once it is known. The catalog
    # cost stays frozen at completion, independently of this evidence.
    job.filament_g_effective = grams
    if grams == 0 or spool_reservations.accounting_resolved(session, job):
        session.delete(receipt)
    else:
        _finish_receipt(session, receipt, job, grams, Reason.ATTEMPT_UNVERIFIED)
    return True


def _decision(
    start: SpoolmanObservation,
    finish: SpoolmanObservation,
    spool_id: int,
) -> tuple[Reason, UUID | None]:
    if isinstance(finish, SpoolmanNativeStatus):
        reason = native_reason(finish, spool_id)
        if reason in (Reason.NATIVE_ACTIVE, Reason.NATIVE_PENDING):
            return Reason.NATIVE_TARGET_UNVERIFIED, None
        return reason, None
    if isinstance(finish, SpoolmanUnavailable):
        return unavailable_reason(finish), None
    if isinstance(start, SpoolmanUnavailable):
        return unavailable_reason(start), None
    if not isinstance(start, SpoolmanComponentAbsent):
        return Reason.CONFIGURATION_CHANGED, None
    if start.instance_id != finish.instance_id:
        return Reason.CONTROLLER_IDENTITY_UNAVAILABLE, None
    return Reason.DISPATCH_OUTCOME_UNKNOWN, finish.instance_id


def _claim(
    factory: SessionFactory,
    completion: Completion,
    observation: SpoolmanObservation,
) -> _Dispatch | None:
    with factory.session() as session:
        printer = lock_printer(session, completion.printer_id)
        job = production_attempts.lock_job(session, completion.job_id)
        # Re-read both accounting and PRI-86 authority under the same mutex
        # used by terminal staging and operator review.
        spool_reservations.lock_stock(session)
        receipt = session.exec(
            select(SpoolConsumptionReceipt)
            .where(col(SpoolConsumptionReceipt.id) == completion.receipt_id)
            .with_for_update()
        ).one_or_none()
        if (
            receipt is None
            or receipt.state is not State.NEEDS_REVIEW
            or receipt.reason is not Reason.INTERRUPTED_BEFORE_DISPATCH
            or receipt.flight_until is None
            or ensure_utc(utcnow()) >= ensure_utc(receipt.flight_until)
        ):
            return None
        if (
            printer is None
            or printer.deleted_at is not None
            or job is None
            or (
                receipt.print_job_ref != job.id
                or job.deleted_at is not None
                or job.dedupe_absorbed_at is not None
                or job.state is not PrintJobState.COMPLETED
                or job.printer_id != completion.printer_id
                or job.spool_id != receipt.spool_id
                or completion.measured.start.spool_id != receipt.spool_id
                or _positive_weight(job) != receipt.grams
                or job.filament_used_mm != completion.measured.used_mm
                or not completion.measured.start.identity.matches(job)
                or not confirmed_start_owns_run(
                    job, completion.measured.start.identity.reported
                )
            )
        ):
            receipt.reason = Reason.ATTEMPT_UNVERIFIED
            receipt.flight_until = None
            receipt.edit_version += 1
            session.commit()
            return None
        version, config = _current_version(session, printer)
        if (
            receipt.spool_selection_target is None
            or receipt.spool_selection_target != job.spool_selection_target
            or receipt.spool_selection_target != version.selection_target
        ):
            receipt.reason = Reason.SPOOL_SELECTION_TARGET_CHANGED
            receipt.flight_until = None
            receipt.edit_version += 1
            session.commit()
            return None
        if (
            version != completion.measured.start.settings
            or not _eligible(config)
            or config is None
            or not config.spoolman_base_url
        ):
            receipt.reason = Reason.CONFIGURATION_CHANGED
            receipt.flight_until = None
            receipt.edit_version += 1
            session.commit()
            return None
        if spool_reservations.accounting_resolved(session, job):
            # An operator decision can only supersede an unsent draft.
            # Preserve any evidence of a committed physical claim.
            if receipt.physical_key is None and receipt.dispatch_started_at is None:
                session.delete(receipt)
                session.commit()
            return None
        assert receipt.spool_id is not None
        now = utcnow()
        reason, instance_id = _decision(
            completion.measured.start.observation, observation, receipt.spool_id
        )
        if instance_id is not None:
            reported = print_spools.spools_for_jobs(session, [receipt.print_job_id])
            reported_ids = {
                entry.spool.spool_id
                for entry in reported.get(
                    receipt.print_job_id, print_spools.EMPTY
                ).reported
                if entry.provider == "spoolman"
            }
            if reported_ids:
                reason = (
                    Reason.NATIVE_TARGET_UNVERIFIED
                    if reported_ids == {receipt.spool_id}
                    else Reason.SPOOL_MISMATCH
                )
                instance_id = None
        if instance_id is not None:
            # This read is the cutoff for profile changes. An admitted
            # attempt sends the saved receipt grams, even if sync commits
            # a new profile before the claim commits or the request starts.
            current_basis = print_results.filament_mass_basis(session, job)
            if current_basis is None or current_basis != _observed_basis(receipt):
                reason = Reason.ATTEMPT_UNVERIFIED
                instance_id = None
        receipt.reason = reason
        receipt.observed_at = observation.observed_at.replace(tzinfo=None)
        receipt.edit_version += 1
        if instance_id is None:
            receipt.flight_until = None
            session.commit()
            return None
        assert receipt.grams is not None
        physical_key = completion.measured.start.identity.physical_key(instance_id)
        spool_reservations.stage_accounting_change(
            session, receipt.spool_selection_target, receipt.spool_id
        )
        receipt.physical_key = physical_key
        receipt.dispatch_started_at = ensure_utc(now).replace(tzinfo=None)
        receipt.flight_until = receipt.dispatch_started_at + FLIGHT_DURATION
        dispatch = _Dispatch(
            completion.receipt_id,
            receipt.spool_id,
            receipt.grams,
            config.spoolman_base_url,
            config.spoolman_api_key,
            now + SEND_WINDOW,
            version.epoch,
            physical_key,
            receipt.edit_version,
            receipt.spool_selection_target,
        )
        try:
            # This commit is the fence: a unique violation means another
            # local job claimed this same physical controller's attempt.
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            if _is_physical_claim_conflict(exc) and _record_identity_collision(
                factory, completion, dispatch
            ):
                return None
            raise
        return dispatch


def _is_physical_claim_conflict(error: IntegrityError) -> bool:
    original = error.orig
    diagnostic = getattr(original, "diag", None)
    if (
        getattr(diagnostic, "constraint_name", None)
        == "uq_spool_consumption_physical_key"
    ):
        return True
    return (
        isinstance(original, sqlite3.IntegrityError)
        and original.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_UNIQUE
        and str(original)
        == "UNIQUE constraint failed: spool_consumption_receipts.physical_key"
    )


def _record_identity_collision(
    factory: SessionFactory,
    completion: Completion,
    dispatch: _Dispatch,
) -> bool:
    with factory.session() as session:
        lock_printer(session, completion.printer_id)
        edit, _ = spoolman_editing.read(session)
        winner = session.exec(
            select(col(SpoolConsumptionReceipt.id)).where(
                col(SpoolConsumptionReceipt.physical_key) == dispatch.physical_key,
                col(SpoolConsumptionReceipt.id) != dispatch.receipt_id,
            )
        ).one_or_none()
        if winner is None or edit.edit_epoch != dispatch.settings_epoch:
            return False
        receipt = session.exec(
            select(SpoolConsumptionReceipt)
            .where(col(SpoolConsumptionReceipt.id) == dispatch.receipt_id)
            .with_for_update()
        ).one_or_none()
        if (
            receipt is not None
            and receipt.state is State.NEEDS_REVIEW
            and receipt.reason is Reason.INTERRUPTED_BEFORE_DISPATCH
            and receipt.edit_version == dispatch.edit_version - 1
        ):
            receipt.reason = Reason.ATTEMPT_IDENTITY_COLLISION
            receipt.flight_until = None
            receipt.edit_version += 1
            session.commit()
        return True


async def dispatch_once(
    factory: SessionFactory,
    completion: Completion,
    observation: SpoolmanObservation,
    is_current: Callable[[], bool],
) -> None:
    if not is_current():
        return
    dispatch = await asyncio.to_thread(_claim, factory, completion, observation)
    if (
        dispatch is None
        or ensure_utc(utcnow()) >= ensure_utc(dispatch.send_until)
        or not is_current()
    ):
        return
    client = SpoolmanClient(
        dispatch.base_url, dispatch.api_key, timeout=REQUEST_TIMEOUT
    )
    try:
        async with asyncio.timeout(REQUEST_TIMEOUT):
            response = await client.use_spool_weight(dispatch.spool_id, dispatch.grams)
    except (SpoolmanError, TimeoutError) as exc:
        # A server error or transport failure may have happened after the
        # provider changed the balance. Never reopen the committed claim.
        reason = exc.code if isinstance(exc, SpoolmanError) else "timeout"
        logger.info(
            "Spoolman receipt %s did not confirm usage (%s)",
            dispatch.receipt_id,
            reason,
        )
        return
    spool = response.get("id")
    if type(spool) is not int or spool != dispatch.spool_id:
        logger.info(
            "Spoolman receipt %s returned no matching spool", dispatch.receipt_id
        )
        return
    await asyncio.to_thread(_record_result, factory, dispatch)


def _record_result(factory: SessionFactory, dispatch: _Dispatch) -> None:
    with factory.session() as session:
        spool_reservations.lock_stock(session)
        edit, _ = spoolman_editing.read(session)
        if edit.edit_epoch != dispatch.settings_epoch:
            return
        receipt = session.exec(
            select(SpoolConsumptionReceipt)
            .where(
                col(SpoolConsumptionReceipt.id) == dispatch.receipt_id,
                col(SpoolConsumptionReceipt.physical_key) == dispatch.physical_key,
                col(SpoolConsumptionReceipt.edit_version) == dispatch.edit_version,
                col(SpoolConsumptionReceipt.state) == State.NEEDS_REVIEW,
                col(SpoolConsumptionReceipt.reason) == Reason.DISPATCH_OUTCOME_UNKNOWN,
            )
            .with_for_update()
        ).one_or_none()
        if receipt is not None:
            spool_reservations.stage_accounting_change(
                session, dispatch.selection_target, dispatch.spool_id
            )
            receipt.reason = Reason.APPLIED
            receipt.state = State.APPLIED
            receipt.flight_until = None
            receipt.edit_version += 1
            session.commit()
