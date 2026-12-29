"""Read each printer's own history so runs PrintStash missed still count.

Live tracking records a run only while PrintStash watches the printer. A run
that started and ended while PrintStash was stopped, or while the printer was
unreachable, exists only in the printer's history. This module owns the
``printing.history_sync`` Job that reads that history for every printer whose
provider keeps one (``Capability.PRINT_HISTORY``) and records the missed runs
through :mod:`job_import`.

Intent lives in ``printer_history_syncs``: the hub requests a sync when a
printer comes online and when one of its prints ends, and every printer is
read again after :data:`RESYNC_INTERVAL` as a backstop. The first read of a
printer starts at the moment it was added to PrintStash, so years of earlier
history do not appear in Statistics at once; the per-Model import still
reaches older runs on request. A printer whose clock runs ahead dates its runs
in the future: once they are all read, the next read starts at the newest run
that is not, or every print after the clock is corrected would stay hidden.

On a printer that waits until somebody removes the part, the queue also waits for
that read. What it finds may be a part on the bed, and the printer already says it
is ready. ``mark_unread`` starts that wait and ``unread`` ends it.

Some firmware of a provider that keeps a history never answers the request for
it. A printer that has never answered offers none, which is no failure, and is
read again after :data:`UNOFFERED_INTERVAL`. One that has answered is failing.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from printstash_core.printers import (
    HISTORY_UNANSWERED,
    Capability,
    HistoryCursor,
    PrintHistoryClient,
    ProviderError,
    ProviderRun,
)
from sqlalchemy import ColumnElement, and_, func, or_, update
from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    JobKind,
    Printer,
    PrinterHistorySync,
    PrinterProvider,
    PrinterStatus,
    PrintJob,
    PrintJobState,
    WorkPriority,
)
from app.db.models.production_attempts import TERMINAL, ProductionAttempt
from app.db.models.types import PROVIDER_JOB_DISAPPEARED
from app.db.scopes import live
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.printing import job_import, needs_you
from app.modules.printing.jobs import wake_dispatch_after_commit
from app.modules.work.async_steps import run_async
from app.modules.work.contracts import JobContext, JobOutcome, WorkItem
from app.modules.work.submission import nudge_after_commit

logger = get_logger(__name__)

RESYNC_INTERVAL = timedelta(hours=1)
UNOFFERED_INTERVAL = timedelta(days=1)
PAGE_SIZE = job_import.HISTORY_PAGE_SIZE
# Pages read in one Job; a longer backlog continues in the next one.
MAX_PAGES = 10
READ_WAIT = timedelta(minutes=5)
"""The longest the queue waits for a read that never ends.

A read that fails ends the wait at once.
"""
MAX_RECOVERY_RUNS = job_import.MODEL_IMPORT_MAX_PAGES * job_import.HISTORY_PAGE_SIZE
_SUBJECT_PREFIX = "printer/"
# The provider refused to read history now (a Centauri Carbon while it
# prints). The next request or the resync interval tries again.
_DEFERRED_CODES = frozenset({"provider_busy"})
_NO_HISTORY = "history_unsupported"


def history_providers() -> frozenset[PrinterProvider]:
    """Providers whose printers keep a history PrintStash can read."""
    from app.modules.printing.printer_provider import (
        PROVIDERS,
        capabilities_for_provider,
    )

    return frozenset(
        provider
        for provider in PROVIDERS
        if capabilities_for_provider(provider).supports(Capability.PRINT_HISTORY)
    )


def subject_key(printer_id: int) -> str:
    return f"{_SUBJECT_PREFIX}{printer_id}"


def printer_id_from_subject(subject: str) -> int:
    if not subject.startswith(_SUBJECT_PREFIX):
        raise ValueError(f"not a printer history subject: {subject!r}")
    return int(subject[len(_SUBJECT_PREFIX) :])


def request(session: Session, printer: Printer) -> bool:
    """Record that ``printer``'s history may hold unrecorded runs.

    Joins the caller's transaction; the Job is nudged once it commits.
    Returns False for a provider without a readable history.
    """
    if printer.id is None or printer.provider not in history_providers():
        return False
    sync = session.get(PrinterHistorySync, printer.id)
    if sync is None:
        sync = PrinterHistorySync(printer_id=printer.id)
    sync.requested_at = utcnow()
    session.add(sync)
    nudge_after_commit(session, JobKind.PRINTING_HISTORY_SYNC)
    return True


def request_for(printer_id: int) -> None:
    """Request a sync in its own transaction (the hub's reconnect path)."""
    with get_session_factory().scoped_session() as session:
        printer = session.get(Printer, printer_id)
        if printer is None or printer.deleted_at is not None:
            return
        if request(session, printer):
            session.commit()


def mark_unread(printer_id: int) -> None:
    """Make the queue wait until the history of this printer is read.

    Called before the printer's status can say ready again, because the queue
    acts on that status at once.
    """
    with get_session_factory().scoped_session() as session:
        printer = session.get(Printer, printer_id)
        if (
            printer is None
            or not printer.operator_release_required
            or printer.provider not in history_providers()
        ):
            return
        sync = session.get(PrinterHistorySync, printer_id)
        if sync is None:
            sync = PrinterHistorySync(printer_id=printer_id)
        sync.requested_at = utcnow()
        sync.attempted_at = None
        session.add(sync)
        session.commit()


def mark_all_unread() -> None:
    """The same for every such printer, before a starting process runs the queue.

    The stored status is from before PrintStash stopped and may still say ready.
    """
    waits = select(Printer.id).where(col(Printer.operator_release_required).is_(True))
    with get_session_factory().scoped_session() as session:
        session.exec(
            update(PrinterHistorySync)
            .where(col(PrinterHistorySync.printer_id).in_(waits))
            .values(requested_at=utcnow(), attempted_at=None)
        )
        session.commit()


def unread(now: datetime) -> ColumnElement[bool]:
    """Whether a printer may hold a part from a print nobody saw.

    A read answers it only if it began after the mark. The wait is bounded, so a
    read that never ends cannot keep the printer from the queue.
    """
    return and_(
        col(Printer.operator_release_required).is_(True),
        col(Printer.provider).in_(sorted(history_providers())),
        col(PrinterHistorySync.attempted_at).is_(None),
        col(PrinterHistorySync.requested_at) > now - READ_WAIT,
    )


class HistorySyncSource:
    """Printers due a history read: requested since the last read, or stale."""

    def _due(self, now: datetime):
        attempted_at = col(PrinterHistorySync.attempted_at)
        return (
            select(col(PrinterHistorySync.printer_id))
            .join(Printer, col(Printer.id) == PrinterHistorySync.printer_id)
            .where(
                live(Printer),
                col(Printer.provider).in_(sorted(history_providers())),
                Printer.status != PrinterStatus.OFFLINE,
                or_(
                    attempted_at.is_(None),
                    col(PrinterHistorySync.requested_at) > attempted_at,
                    and_(
                        attempted_at <= now - RESYNC_INTERVAL,
                        col(PrinterHistorySync.last_error).is_distinct_from(
                            _NO_HISTORY
                        ),
                    ),
                    attempted_at <= now - UNOFFERED_INTERVAL,
                ),
            )
        )

    def pending(self, session: Session, *, now: datetime, limit: int) -> list[WorkItem]:
        if limit <= 0:
            return []
        ids = session.exec(
            self._due(now)
            .order_by(col(PrinterHistorySync.attempted_at), col(Printer.id))
            .limit(limit)
        ).all()
        return [
            WorkItem(
                subject_key=subject_key(printer_id), priority=WorkPriority.BACKFILL
            )
            for printer_id in ids
        ]

    def next_due(self, session: Session, *, now: datetime) -> datetime | None:
        oldest = func.min(PrinterHistorySync.attempted_at)
        last_error = col(PrinterHistorySync.last_error)
        offered, unoffered = session.exec(
            select(
                oldest.filter(last_error.is_distinct_from(_NO_HISTORY)),
                oldest.filter(last_error == _NO_HISTORY),
            )
            .join(Printer, col(Printer.id) == PrinterHistorySync.printer_id)
            .where(
                live(Printer), col(Printer.provider).in_(sorted(history_providers()))
            )
        ).one()
        # Stored timestamps are naive UTC; the reconciler's clock is aware.
        dues = [
            ensure_utc(attempted_at) + interval
            for attempted_at, interval in (
                (offered, RESYNC_INTERVAL),
                (unoffered, UNOFFERED_INTERVAL),
            )
            if attempted_at is not None
        ]
        due = min(dues, default=None)
        return due if due is not None and due > ensure_utc(now) else None


@dataclass(frozen=True)
class SyncReport:
    """What one history read found, for the Job's result."""

    read: int = 0
    imported: int = 0
    updated: int = 0
    printer_total_runs: int | None = None
    recorded_runs: int | None = None
    complete: bool = True
    error: str | None = None

    def as_result(self) -> dict[str, object]:
        return {
            "runs_read": self.read,
            "runs_imported": self.imported,
            "attempts_updated": self.updated,
            "printer_total_runs": self.printer_total_runs,
            "recorded_runs": self.recorded_runs,
            "complete": self.complete,
            "error": self.error,
        }


def _position(
    session: Session, sync: PrinterHistorySync, printer: Printer
) -> HistoryCursor:
    if sync.cursor is None:
        return HistoryCursor(printer.created_at.replace(tzinfo=UTC))
    if sync.cursor_run_id is None:
        return HistoryCursor(sync.cursor.replace(tzinfo=UTC))
    seen = session.exec(
        select(col(ProductionAttempt.provider_job_id)).where(
            ProductionAttempt.printer_id == printer.id,
            ProductionAttempt.provider == printer.provider,
            ProductionAttempt.provider_started_at == sync.cursor,
            col(ProductionAttempt.provider_job_id).is_not(None),
            col(ProductionAttempt.state).in_(TERMINAL),
            col(ProductionAttempt.error).is_distinct_from(PROVIDER_JOB_DISAPPEARED),
        )
    )
    return HistoryCursor(
        sync.cursor.replace(tzinfo=UTC),
        sync.cursor_run_id,
        frozenset(identifier for identifier in seen if identifier is not None),
    )


def _recorded_runs(session: Session, printer_id: int) -> int:
    return session.exec(
        select(func.count())
        .select_from(PrintJob)
        .where(
            PrintJob.printer_id == printer_id,
            live(PrintJob),
            col(PrintJob.state).in_(
                (
                    PrintJobState.COMPLETED,
                    PrintJobState.CANCELLED,
                    PrintJobState.FAILED,
                )
            ),
        )
    ).one()


def _finish(
    printer_id: int,
    *,
    attempted_at: datetime,
    cursor: HistoryCursor | None,
    report: SyncReport,
    holds_bed_as: int | None = None,
) -> SyncReport:
    with get_session_factory().scoped_session() as session:
        begin_write(session, immediate=True)
        sync = session.get(PrinterHistorySync, printer_id, with_for_update=True)
        if sync is None:
            return report
        answered = report.complete and (
            sync.requested_at is None
            or ensure_utc(sync.requested_at) <= ensure_utc(attempted_at)
        )
        if sync.attempted_at is not None:
            sync.attempted_at = attempted_at
        elif answered:
            sync.attempted_at = attempted_at
            wake_dispatch_after_commit(session)
        else:
            nudge_after_commit(session, JobKind.PRINTING_HISTORY_SYNC)
        if cursor is not None:
            sync.cursor = (
                cursor.since.astimezone(UTC).replace(tzinfo=None)
                if cursor.since is not None
                else None
            )
            sync.cursor_run_id = cursor.run_id
        if report.printer_total_runs is not None:
            sync.printer_total_runs = report.printer_total_runs
        sync.last_error = report.error
        if report.error is None and report.complete:
            sync.synced_at = attempted_at
        if not report.complete:
            # More history waits beyond this Job's page budget.
            sync.requested_at = utcnow()
            nudge_after_commit(session, JobKind.PRINTING_HISTORY_SYNC)
        elif holds_bed_as is not None:
            needs_you.bed_occupied(session, session.get_one(PrintJob, holds_bed_as))
        recorded = _recorded_runs(session, printer_id)
        session.add(sync)
        session.commit()
    total = report.printer_total_runs
    if total is not None and total > recorded:
        # Count-only gaps are reported, not recorded: they carry no file,
        # time or outcome to count in Statistics.
        logger.info(
            "printer %s reports %d runs; PrintStash has recorded %d",
            printer_id,
            total,
            recorded,
        )
    return replace(report, recorded_runs=recorded)


def _is_after(cursor: HistoryCursor, moment: datetime) -> bool:
    return cursor.since is not None and cursor.since > moment


def sync_printer(printer_id: int, build_client) -> SyncReport:
    """Read ``printer_id``'s history after its cursor and record new runs."""
    attempted_at = utcnow()
    with get_session_factory().scoped_session() as session:
        printer = session.get(Printer, printer_id)
        sync = session.get(PrinterHistorySync, printer_id)
        if printer is None or printer.deleted_at is not None or sync is None:
            return SyncReport(error="printer_gone")
        if printer.provider not in history_providers():
            return SyncReport(error=_NO_HISTORY)
        position = _position(session, sync, printer)
        answered = sync.synced_at is not None or sync.cursor is not None
        watched = (
            job_import.watched_ultimaker_ids(session, printer_id)
            if printer.provider is PrinterProvider.ULTIMAKER
            else set()
        )
        try:
            client = build_client(printer)
        except ProviderError as exc:
            return _finish(
                printer_id,
                attempted_at=attempted_at,
                cursor=None,
                report=SyncReport(error=exc.code),
            )
    if not isinstance(client, PrintHistoryClient):
        return SyncReport(error=_NO_HISTORY)

    read = imported = updated = 0
    total: int | None = None
    cursor: HistoryCursor | None = None
    holds_bed_as: int | None = None
    present = HistoryCursor(None) if _is_after(position, attempted_at) else position
    complete = False
    try:
        scan = HistoryCursor(None) if watched else position
        pages_left = MAX_PAGES
        recovery_left = MAX_RECOVERY_RUNS
        while pages_left:
            page = run_async(scan.read(client, limit=PAGE_SIZE))
            answered = True
            total = page.total_runs if page.total_runs is not None else total
            runs: tuple[ProviderRun, ...] = page.runs
            if not runs:
                complete = True
                break
            scan = scan.advance(runs)
            if watched:
                recovery_left -= len(runs)
                if recovery_left < 0:
                    raise ProviderError(
                        "history window exceeded", code="provider_history_incomplete"
                    )
                older = tuple(
                    run
                    for run in runs
                    if run.run_id in watched and not position.includes(run)
                )
                if older:
                    with get_session_factory().scoped_session() as session:
                        recovered = job_import.import_runs(
                            session,
                            printer_id=printer_id,
                            runs=older,
                            recover_only=True,
                        )
                    read += len(older)
                    imported += sum(result.imported for result in recovered)
                    updated += sum(result.updated for result in recovered)
                runs = tuple(run for run in runs if position.includes(run))
            if runs:
                pages_left -= 1
                with get_session_factory().scoped_session() as session:
                    results = job_import.import_runs(
                        session, printer_id=printer_id, runs=runs
                    )
                read += len(runs)
                imported += sum(result.imported for result in results)
                updated += sum(result.updated for result in results)
                holds_bed_as = next(
                    (r.holds_bed_as for r in results if r.holds_bed_as is not None),
                    None,
                )
                cursor = scan
                if past := [run for run in runs if run.started_at <= attempted_at]:
                    present = present.advance(past)
            if page.complete:
                complete = True
                break
        if complete and _is_after(cursor or position, attempted_at):
            cursor = present
    except Exception as exc:  # noqa: BLE001 - recorded on the sync, read again later
        # Runs imported before the failure keep their cursor; the rest are
        # read again by the next request or the resync interval, never in a
        # tight loop.
        code = exc.code if isinstance(exc, ProviderError) else "history_read_failed"
        if code == HISTORY_UNANSWERED and not answered:
            code = _NO_HISTORY
        if not isinstance(exc, ProviderError):
            logger.exception("printer %s history read failed", printer_id)
        return _finish(
            printer_id,
            attempted_at=attempted_at,
            cursor=cursor,
            report=SyncReport(
                read=read,
                imported=imported,
                updated=updated,
                printer_total_runs=total,
                error=code,
            ),
            holds_bed_as=holds_bed_as,
        )
    return _finish(
        printer_id,
        attempted_at=attempted_at,
        cursor=cursor,
        holds_bed_as=holds_bed_as,
        report=SyncReport(
            read=read,
            imported=imported,
            updated=updated,
            printer_total_runs=total,
            complete=complete,
        ),
    )


def run_step(ctx: JobContext, build_client) -> None:
    report = sync_printer(printer_id_from_subject(ctx.subject_key), build_client)
    ctx.update(result=report.as_result())
    if report.error is not None and report.error not in _DEFERRED_CODES | {
        "printer_gone",
        _NO_HISTORY,
    }:
        ctx.finish(JobOutcome.FAILED, error=report.error)
