"""Charge the slicer's weights to the spools of a printer that measures nothing.

Bambu Lab printers do not report the filament a print used. Without this, a
finished print would leave the balance of its spools for a person to correct.

The transaction that records the end of a print stages one receipt per spool,
under the same authority as its reservation: PrintStash sent the print, the
printer confirmed the start and somebody chose the spools from the current
inventory. The ``printing.spool_estimate`` Job then sends each receipt once. A
print that stopped early pays for the filament its toolpath feeds up to the
last layer, or for its progress when the toolpath cannot tell.

When the AMS goes on with a tray nobody chose, each spool pays for the part it
fed. That tray's spool is unknown, so its receipt waits until a person says
which one was in it.

A request whose answer was lost is never repeated. It stays for review.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from printstash_core.gcode.layer_shares import shares_fed_by_layers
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
from app.modules.printing import (
    feed_changes,
    print_spools,
    spool_reservations,
    spoolman_editing,
)
from app.modules.printing.feed_changes import RunPosition, Stretch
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
_LEAST_GRAMS = 0.01
_WAITING = Reason.INTERRUPTED_BEFORE_DISPATCH

type _Span = dict[str, float | None]
"""The planned grams of a tool and the layers between which one spool fed it."""


def _writable(config: SystemConfig | None) -> bool:
    return bool(
        config
        and config.spoolman_enabled
        and config.spoolman_write_enabled
        and config.spoolman_base_url
    )


@dataclass(frozen=True)
class _Planned:
    spool_id: int
    grams: float


def _planned_tools(
    session: Session, job: PrintJob, demands: Mapping[int, Decimal]
) -> dict[int, _Planned] | None:
    """The spool and the reserved grams of each filament.

    ``None`` when the plan does not say how the spools share the filaments.
    """
    if job.id is None or job.plate_index is None:
        return None
    needs = plate_requirements(session, job.file_id, job.plate_index)[1]
    weights = {need.tool_index: need.used_g for need in needs}
    plan = print_spools.spools_for_jobs(session, [job.id]).get(
        job.id, print_spools.EMPTY
    )
    tools: dict[int, _Planned] = {}
    totals: defaultdict[int, float] = defaultdict(float)
    for entry in plan.planned:
        spool_id = entry.spool.spool_id
        for tool in weights if entry.tool_index is None else (entry.tool_index,):
            grams = weights.get(tool)
            if not grams:
                return None
            tools[tool] = _Planned(spool_id, grams)
            totals[spool_id] += grams
    if totals.keys() != demands.keys():
        return None
    return {
        tool: _Planned(
            planned.spool_id,
            planned.grams * float(demands[planned.spool_id]) / totals[planned.spool_id],
        )
        for tool, planned in tools.items()
    }


_START = RunPosition(0.0, 0)


@dataclass
class _Owed:
    grams: float = 0.0
    spans: list[_Span] = field(default_factory=list)

    def add(self, tool: int, grams: float, stretch: Stretch) -> None:
        since = (stretch.since or _START).progress
        until = stretch.until.progress if stretch.until else 1.0
        self.grams += grams * max(until - since, 0.0)
        self.spans.append(
            {
                "tool": tool,
                "grams": grams,
                "since": stretch.since.layer if stretch.since else None,
                "until": stretch.until.layer if stretch.until else None,
            }
        )

    @property
    def spans_to_weigh(self) -> list[_Span] | None:
        """The layers to read in the toolpath, when they can say more."""
        bounds = [span[edge] for span in self.spans for edge in ("since", "until")]
        known = [layer for layer in bounds if layer is not None]
        return self.spans if known and all(known) else None


type _Feed = tuple[int | None, str | None]
"""A planned spool, or the tray nobody chose whose spool is unknown."""


def _owed(
    session: Session,
    job: PrintJob,
    demands: Mapping[int, Decimal],
    end: RunPosition | None,
) -> dict[_Feed, _Owed] | None:
    """What each spool fed, or ``None`` when only a person can tell."""
    assert job.id is not None
    planned = _planned_tools(session, job, demands)
    parts = feed_changes.stretches(session, job.id, (planned or {}).keys(), end)
    if parts is None:
        return None
    if planned is None:
        if feed_changes.took_over(session, job.id):
            return None
        part = end.progress if end else 1.0
        return {
            (spool, None): _Owed(float(grams) * part)
            for spool, grams in demands.items()
        }
    owed: defaultdict[_Feed, _Owed] = defaultdict(_Owed)
    for tool, filament in planned.items():
        for stretch in parts[tool]:
            feed: _Feed = (
                (filament.spool_id, None)
                if stretch.feed is None
                else (None, stretch.feed)
            )
            owed[feed].add(tool, filament.grams, stretch)
    return dict(owed)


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
    end = None
    if job.state is not PrintJobState.COMPLETED:
        end = reached
        if end.progress <= 0 and end.layer and job.external_total_layers:
            end = RunPosition(
                min(end.layer / job.external_total_layers, 1.0), end.layer
            )
        if end.progress <= 0:
            return
    owed = _owed(session, job, demands, end)
    if owed is None:
        return
    for (spool_id, feed), debt in owed.items():
        spans = debt.spans_to_weigh
        if debt.grams <= 0 and spans is None:
            continue
        session.add(
            SpoolConsumptionReceipt(
                print_job_ref=job.id,
                print_job_id=job.id,
                production_attempt_id=production.id,
                printer_id=printer.id,
                printer_name=printer.name,
                spool_id=spool_id,
                feed_key=feed,
                grams=max(debt.grams, _LEAST_GRAMS),
                basis=Basis.ESTIMATED,
                fed_spans=spans,
                spool_selection_target=job.spool_selection_target,
                settings_epoch=edit.edit_epoch,
                settings_version=edit.edit_version,
                state=State.NEEDS_REVIEW,
                reason=_WAITING if feed is None else Reason.SPOOL_NOT_CHOSEN,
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


def _receipts(session: Session, attempt_id: int, *reasons: Reason):
    return session.exec(
        select(SpoolConsumptionReceipt)
        .where(
            SpoolConsumptionReceipt.production_attempt_id == attempt_id,
            SpoolConsumptionReceipt.basis == Basis.ESTIMATED,
            SpoolConsumptionReceipt.state == State.NEEDS_REVIEW,
            col(SpoolConsumptionReceipt.reason).in_(reasons),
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
class _Toolpath:
    file: File
    plate_index: int
    layers: frozenset[int]


def _unweighed(session: Session, attempt_id: int) -> list[SpoolConsumptionReceipt]:
    return [
        receipt
        for receipt in _receipts(session, attempt_id, _WAITING, Reason.SPOOL_NOT_CHOSEN)
        if receipt.fed_spans
    ]


def _bounds(receipt: SpoolConsumptionReceipt) -> set[int]:
    return {
        int(layer)
        for span in receipt.fed_spans or ()
        for layer in (span["since"], span["until"])
        if layer is not None
    }


def _toolpath(session: Session, attempt_id: int) -> _Toolpath | None:
    """The toolpath that tells what each spool fed, if it is still the one it ran."""
    layers = {
        layer
        for receipt in _unweighed(session, attempt_id)
        for layer in _bounds(receipt)
    }
    production = session.get(ProductionAttempt, attempt_id)
    if not layers or production is None:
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
    return _Toolpath(file, production.plate_index, frozenset(layers))


def _fed_shares(toolpath: _Toolpath) -> dict[int, dict[int, float]]:
    try:
        with resolve(toolpath.file).materialize() as path:
            return shares_fed_by_layers(
                iter_plate_gcode(path, toolpath.plate_index), toolpath.layers
            )
    except (ArtifactContentError, EmbeddedGcodeError, ValueError) as error:
        logger.info(
            "The toolpath of file %s cannot weigh a print (%s)",
            toolpath.file.id,
            type(error).__name__,
        )
        return {}


def _weigh(
    spans: Sequence[_Span], shares: Mapping[int, Mapping[int, float]]
) -> float | None:
    total = 0.0
    for span in spans:
        tool, grams = span["tool"], span["grams"]
        assert tool is not None and grams is not None
        reached = []
        for layer, unbounded in ((span["since"], 0.0), (span["until"], 1.0)):
            share = (
                unbounded
                if layer is None
                else shares.get(int(layer), {}).get(int(tool))
            )
            if share is None:
                return None
            reached.append(share)
        total += grams * max(reached[1] - reached[0], 0.0)
    return total


def _weigh_print(attempt_id: int) -> None:
    """Replace the estimates made from progress with the toolpath's own."""
    with get_session_factory().scoped_session() as session:
        toolpath = _toolpath(session, attempt_id)
    if toolpath is None:
        return
    shares = _fed_shares(toolpath)
    with get_session_factory().scoped_session() as session:
        spool_reservations.lock_stock(session)
        receipts = _unweighed(session, attempt_id)
        weights = [_weigh(receipt.fed_spans or (), shares) for receipt in receipts]
        for receipt, grams in zip(receipts, weights, strict=True):
            receipt.fed_spans = None
            if None in weights or grams is None:
                continue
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


def _waiting(attempt_id: int) -> list[tuple[int, int]]:
    """The receipts to send, each with its spool."""
    with get_session_factory().scoped_session() as session:
        return [
            (row.id, row.spool_id)
            for row in _receipts(session, attempt_id, _WAITING)
            if row.id is not None and row.spool_id is not None
        ]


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


def _claim(attempt_id: int, receipt_id: int, spool_id: int) -> _Charge | None:
    """Commit to sending one receipt. From here on it is never sent again."""
    with get_session_factory().scoped_session() as session:
        spool_reservations.lock_stock(session)
        receipt = next(
            (
                row
                for row in _receipts(session, attempt_id, _WAITING)
                if row.id == receipt_id and row.spool_id == spool_id
            ),
            None,
        )
        if receipt is None:
            return None
        assert receipt.grams is not None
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
            receipt_id,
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
    _weigh_print(attempt_id)
    charged = 0
    for receipt_id, spool_id in _waiting(attempt_id):
        client = _current_client()
        if client is not None:
            run_async(client.get_spool(spool_id))
        charge = _claim(attempt_id, receipt_id, spool_id)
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
