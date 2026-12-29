"""Charge the slicer's weights to the spools of a printer that measures nothing.

Bambu Lab printers do not report the filament a print used. Without this, a
finished print would leave the balance of its spools for a person to correct.

The transaction that records the end of a print stages one receipt per spool,
under the same authority as its reservation: PrintStash sent the print, the
printer confirmed the start and somebody chose the spools from the current
inventory. The ``printing.spool_estimate`` Job then sends each receipt once. A
print that stopped early pays for the filament its toolpath feeds up to the
last layer, or for its progress when the toolpath cannot tell.

A request whose answer was lost is never repeated. It stays for review.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from printstash_core.gcode.layer_shares import shares_fed_by_layer
from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    File,
    JobKind,
    LaneName,
    Printer,
    PrinterProvider,
    PrintJob,
    PrintJobState,
    ProductionAttempt,
    SpoolConsumptionReceipt,
    SystemConfig,
    WorkPriority,
)
from app.db.models.spool_consumption import SpoolConsumptionBasis as Basis
from app.db.models.spool_consumption import SpoolConsumptionReason as Reason
from app.db.models.spool_consumption import SpoolConsumptionState as State
from app.db.session import get_session_factory
from app.modules.media.sliced_gcode import is_container, plate_requirements
from app.modules.media.three_mf_preview import EmbeddedGcodeError, iter_plate_gcode
from app.modules.printing import print_spools, spool_reservations, spoolman_editing
from app.modules.printing.spoolman import SpoolmanClient, SpoolmanError
from app.modules.storage.artifact_content import ArtifactContentError, resolve
from app.modules.work.async_steps import run_async
from app.modules.work.contracts import (
    JobContext,
    JobDefinition,
    RetryPolicy,
    Step,
    WorkItem,
)
from app.modules.work.submission import nudge_after_commit

logger = get_logger(__name__)

ESTIMATING_PROVIDERS = frozenset({PrinterProvider.BAMBU_LAN})
"""Printers that never measure filament and never tell Spoolman themselves."""

_FLIGHT = timedelta(seconds=30)
_REQUEST_TIMEOUT_S = 10.0
_WAITING = Reason.INTERRUPTED_BEFORE_DISPATCH


@dataclass(frozen=True)
class RunPosition:
    """How far a print had got. A printer may forget both when it stops."""

    progress: float
    layer: int

    @classmethod
    def of(cls, job: PrintJob) -> RunPosition:
        return cls(job.progress, job.external_current_layer or 0)

    def furthest(self, other: RunPosition) -> RunPosition:
        return RunPosition(
            max(self.progress, other.progress), max(self.layer, other.layer)
        )


def _writable(config: SystemConfig | None) -> bool:
    return bool(
        config
        and config.spoolman_enabled
        and config.spoolman_write_enabled
        and config.spoolman_base_url
    )


def _planned_tools(session: Session, job: PrintJob) -> dict[int, dict[str, float]]:
    """The planned grams of each filament, by the spool that feeds it."""
    assert job.id is not None
    if job.plate_index is None:
        return {}
    weights = {
        need.tool_index: need.used_g
        for need in plate_requirements(session, job.file_id, job.plate_index)[1]
    }
    plan = print_spools.spools_for_jobs(session, [job.id]).get(
        job.id, print_spools.EMPTY
    )
    tools: dict[int, dict[str, float]] = {}
    for entry in plan.planned:
        fed = weights if entry.tool_index is None else {entry.tool_index}
        for tool in fed:
            grams = weights.get(tool)
            if grams is not None:
                tools.setdefault(entry.spool.spool_id, {})[str(tool)] = grams
    return tools


def stage(
    session: Session,
    job: PrintJob,
    printer: Printer | None,
    production: ProductionAttempt | None,
    reached: RunPosition,
) -> None:
    """Record what each spool owes for a print whose end was just seen.

    Called in the transaction that records the end, after its reservation
    became terminal. It stages nothing when any part of the authority or of the
    plan is missing: that print stays under **Review accounting**.
    """
    if (
        printer is None
        or printer.id is None
        or printer.provider not in ESTIMATING_PROVIDERS
        or production is None
        or production.id is None
        or job.id is None
        or job.finished_at is None
        or job.start_confirmed_at is None
    ):
        return
    edit, config = spoolman_editing.read(session)
    if (
        not _writable(config)
        or job.spool_selection_target is None
        or job.spool_selection_target != spoolman_editing.inventory_target(edit, config)
    ):
        return
    demands = spool_reservations.unsettled_demands(session, production.id)
    if not demands:
        return
    part, layer = 1.0, None
    tools: dict[int, dict[str, float]] = {}
    if job.state is not PrintJobState.COMPLETED:
        part = min(reached.progress, 1.0)
        layer = reached.layer or None
        if part <= 0 and layer is not None and job.external_total_layers:
            part = min(layer / job.external_total_layers, 1.0)
        if part <= 0:
            return
        if layer is not None:
            tools = _planned_tools(session, job)
    for spool_id, grams in demands.items():
        session.add(
            SpoolConsumptionReceipt(
                print_job_ref=job.id,
                print_job_id=job.id,
                production_attempt_id=production.id,
                printer_id=printer.id,
                printer_name=printer.name,
                spool_id=spool_id,
                grams=float(grams) * part,
                basis=Basis.ESTIMATED,
                stopped_layer=layer if spool_id in tools else None,
                planned_tools_g=tools.get(spool_id),
                spool_selection_target=job.spool_selection_target,
                settings_epoch=edit.edit_epoch,
                settings_version=edit.edit_version,
                state=State.NEEDS_REVIEW,
                reason=_WAITING,
                finished_at=ensure_utc(job.finished_at).replace(tzinfo=None),
            )
        )
    nudge_after_commit(session, JobKind.PRINTING_SPOOL_ESTIMATE)


def _subject(attempt_id: int) -> str:
    return f"print_run/{attempt_id}"


def _attempt_id(subject: str) -> int:
    prefix, _, value = subject.partition("/")
    if prefix != "print_run":
        raise ValueError("invalid_spool_estimate_subject")
    return int(value)


def _receipts(session: Session, attempt_id: int, reason: Reason):
    return session.exec(
        select(SpoolConsumptionReceipt)
        .where(
            SpoolConsumptionReceipt.production_attempt_id == attempt_id,
            SpoolConsumptionReceipt.basis == Basis.ESTIMATED,
            SpoolConsumptionReceipt.state == State.NEEDS_REVIEW,
            SpoolConsumptionReceipt.reason == reason,
        )
        .order_by(col(SpoolConsumptionReceipt.id))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()


class SpoolEstimateSource:
    def pending(self, session: Session, *, now: datetime, limit: int) -> list[WorkItem]:
        attempts = session.exec(
            select(SpoolConsumptionReceipt.production_attempt_id)
            .where(
                SpoolConsumptionReceipt.basis == Basis.ESTIMATED,
                SpoolConsumptionReceipt.state == State.NEEDS_REVIEW,
                SpoolConsumptionReceipt.reason == _WAITING,
                col(SpoolConsumptionReceipt.production_attempt_id).is_not(None),
            )
            .distinct()
            .order_by(col(SpoolConsumptionReceipt.production_attempt_id))
            .limit(limit)
        ).all()
        return [
            WorkItem(_subject(attempt_id), priority=WorkPriority.INTERACTIVE)
            for attempt_id in attempts
            if attempt_id is not None
        ]

    def next_due(self, session: Session, *, now: datetime) -> datetime | None:
        return None


@dataclass(frozen=True)
class _StoppedPrint:
    file: File
    plate_index: int
    layer: int


def _stopped_print(session: Session, attempt_id: int) -> _StoppedPrint | None:
    """The toolpath to read for a stopped print, if it is still the one it ran."""
    receipt = next(
        (row for row in _receipts(session, attempt_id, _WAITING) if row.stopped_layer),
        None,
    )
    production = session.get(ProductionAttempt, attempt_id)
    if receipt is None or receipt.stopped_layer is None or production is None:
        return None
    file = session.get(File, production.file_id)
    if (
        file is None
        or production.plate_index is None
        or file.sha256 != production.material_revision_sha256
        or not is_container(file)
    ):
        return None
    session.expunge(file)
    return _StoppedPrint(file, production.plate_index, receipt.stopped_layer)


def _fed_shares(stopped: _StoppedPrint) -> dict[int, float]:
    try:
        with resolve(stopped.file).materialize() as path:
            return shares_fed_by_layer(
                iter_plate_gcode(path, stopped.plate_index), stopped.layer
            )
    except (ArtifactContentError, EmbeddedGcodeError, ValueError) as error:
        logger.info(
            "The toolpath of file %s cannot weigh a stopped print (%s)",
            stopped.file.id,
            type(error).__name__,
        )
        return {}


def _weigh(
    tools: Mapping[str, float] | None, shares: Mapping[int, float]
) -> float | None:
    if not tools or any(int(tool) not in shares for tool in tools):
        return None
    return sum(grams * shares[int(tool)] for tool, grams in tools.items())


def _weigh_stopped_print(attempt_id: int) -> None:
    """Replace the progress estimate of a stopped print with its toolpath's."""
    with get_session_factory().scoped_session() as session:
        stopped = _stopped_print(session, attempt_id)
    if stopped is None:
        return
    shares = _fed_shares(stopped)
    if not shares:
        return
    with get_session_factory().scoped_session() as session:
        spool_reservations.lock_stock(session)
        for receipt in _receipts(session, attempt_id, _WAITING):
            grams = _weigh(receipt.planned_tools_g, shares)
            if grams is None:
                continue
            receipt.stopped_layer = None
            if grams <= 0:
                session.delete(receipt)
                continue
            receipt.grams = grams
            receipt.edit_version += 1
        session.flush()
        spool_reservations.settle_estimates(session, attempt_id)
        session.commit()


@dataclass(frozen=True)
class _Charge:
    receipt_id: int
    edit_version: int
    target: str
    spool_id: int
    grams: float
    base_url: str
    api_key: str | None


def _waiting_spools(attempt_id: int) -> list[int]:
    with get_session_factory().scoped_session() as session:
        return [row.spool_id for row in _receipts(session, attempt_id, _WAITING)]


def _refusal(session: Session, receipt: SpoolConsumptionReceipt) -> Reason | None:
    """Why the inventory this receipt was staged for can no longer be charged."""
    edit, config = spoolman_editing.read(session)
    if config is None or not config.spoolman_enabled:
        return Reason.INTEGRATION_DISABLED
    if not config.spoolman_write_enabled:
        return Reason.WRITE_DISABLED
    if receipt.settings_epoch != edit.edit_epoch:
        return Reason.CONFIGURATION_CHANGED
    if receipt.spool_selection_target != spoolman_editing.inventory_target(
        edit, config
    ):
        return Reason.SPOOL_SELECTION_TARGET_CHANGED
    return None


def _claim(attempt_id: int, spool_id: int) -> _Charge | None:
    """Commit to sending one receipt. From here on it is never sent again."""
    with get_session_factory().scoped_session() as session:
        spool_reservations.lock_stock(session)
        receipt = next(
            (
                row
                for row in _receipts(session, attempt_id, _WAITING)
                if row.spool_id == spool_id
            ),
            None,
        )
        if receipt is None:
            return None
        assert receipt.id is not None and receipt.grams is not None
        assert receipt.spool_selection_target is not None
        receipt.edit_version += 1
        refusal = _refusal(session, receipt)
        if refusal is not None:
            receipt.reason = refusal
            session.commit()
            return None
        _, config = spoolman_editing.read(session)
        assert config is not None and config.spoolman_base_url is not None
        now = utcnow().replace(tzinfo=None)
        spool_reservations.stage_accounting_change(
            session, receipt.spool_selection_target, spool_id
        )
        receipt.reason = Reason.DISPATCH_OUTCOME_UNKNOWN
        receipt.dispatch_started_at = now
        receipt.flight_until = now + _FLIGHT
        charge = _Charge(
            receipt.id,
            receipt.edit_version,
            receipt.spool_selection_target,
            spool_id,
            receipt.grams,
            config.spoolman_base_url,
            config.spoolman_api_key,
        )
        session.commit()
        return charge


def _record_charged(attempt_id: int, charge: _Charge) -> None:
    with get_session_factory().scoped_session() as session:
        spool_reservations.lock_stock(session)
        receipt = next(
            (
                row
                for row in _receipts(
                    session, attempt_id, Reason.DISPATCH_OUTCOME_UNKNOWN
                )
                if row.id == charge.receipt_id
                and row.edit_version == charge.edit_version
            ),
            None,
        )
        if receipt is None:
            return
        spool_reservations.stage_accounting_change(
            session, charge.target, charge.spool_id
        )
        receipt.state = State.APPLIED
        receipt.reason = Reason.APPLIED
        receipt.flight_until = None
        receipt.edit_version += 1
        session.flush()
        spool_reservations.settle_estimates(session, attempt_id)
        session.commit()


def _current_client() -> SpoolmanClient | None:
    with get_session_factory().scoped_session() as session:
        _, config = spoolman_editing.read(session)
        if config is None or not _writable(config) or not config.spoolman_base_url:
            return None
        return SpoolmanClient(
            config.spoolman_base_url,
            config.spoolman_api_key,
            timeout=_REQUEST_TIMEOUT_S,
        )


def _charge(ctx: JobContext) -> None:
    """Send what a print owes, one spool at a time.

    Each spool is read first, so a Spoolman that is down fails the step before
    the claim uses up the only request that spool gets.
    """
    attempt_id = _attempt_id(ctx.subject_key)
    _weigh_stopped_print(attempt_id)
    charged = 0
    for spool_id in _waiting_spools(attempt_id):
        client = _current_client()
        if client is not None:
            run_async(client.get_spool(spool_id))
        charge = _claim(attempt_id, spool_id)
        if charge is None:
            continue
        sender = SpoolmanClient(
            charge.base_url, charge.api_key, timeout=_REQUEST_TIMEOUT_S
        )
        try:
            answer = run_async(sender.use_spool_weight(spool_id, charge.grams))
        except SpoolmanError as error:
            logger.info(
                "Spoolman receipt %s did not confirm usage (%s)",
                charge.receipt_id,
                error.code,
            )
            continue
        if answer.get("id") == spool_id:
            _record_charged(attempt_id, charge)
            charged += 1
    ctx.update(result={"charged": charged})


def _withdraw(session: Session, subject: str, reason: Reason) -> None:
    for receipt in _receipts(session, _attempt_id(subject), _WAITING):
        receipt.reason = reason
        receipt.edit_version += 1


def _return_to_pending(session: Session, subject: str) -> bool:
    unsent = [
        receipt
        for receipt in _receipts(
            session, _attempt_id(subject), Reason.PROVIDER_UNAVAILABLE
        )
        if receipt.dispatch_started_at is None
    ]
    for receipt in unsent:
        receipt.reason = _WAITING
        receipt.edit_version += 1
    return bool(unsent)


def definition() -> JobDefinition:
    return JobDefinition(
        name=JobKind.PRINTING_SPOOL_ESTIMATE,
        lane=LaneName.NETWORK,
        label="Estimated filament use",
        source=SpoolEstimateSource(),
        steps=(
            Step(
                "printing.spool_estimate.charge",
                _charge,
                RetryPolicy(
                    max_attempts=4, interval_seconds=5, retry_on=(SpoolmanError,)
                ),
            ),
        ),
        cancel=lambda session, subject: _withdraw(
            session, subject, Reason.WRITE_DISABLED
        ),
        on_failure=lambda session, subject, _error: _withdraw(
            session, subject, Reason.PROVIDER_UNAVAILABLE
        ),
        retry=_return_to_pending,
    )
