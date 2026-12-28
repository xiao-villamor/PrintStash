"""Printing Jobs: fleet dispatch and printer history sync.

The ``printing.dispatch`` Job routes queued fleet work onto free printers.
``printing.history_sync`` reads each printer's own history
(:mod:`app.modules.printing.history_sync`).

Dispatch is one drain over the whole queue, because routing is a fleet-wide
decision (which printer, in what order). The lane is global with concurrency
one. Immediate and queued starts share a database lease; attempts that exceed
the lease age are settled as ``dispatch_outcome_unknown`` (never retried
automatically: the printer may already be printing it).

A drain that finds nothing it can route (every printer busy) parks the source
briefly instead of resubmitting itself; new work being queued, or a printer
losing the job it was running, wakes it immediately. A print with an earliest
start is invisible to the drain until then; the source reports that moment as
its next due time, so the wake survives a restart.
"""

from __future__ import annotations

import time
from datetime import datetime

from sqlalchemy import or_
from sqlmodel import Session, col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    JobKind,
    LaneName,
    PrintJob,
    PrintJobState,
    WorkPriority,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.modules.printing import start_schedule
from app.modules.printing.dispatch_leases import stranded_attempts
from app.modules.printing.spool_reservations import held_jobs
from app.modules.work.async_steps import run_async
from app.modules.work.contracts import JobContext, JobDefinition, Step, WorkItem
from app.modules.work.sources import (
    clear_idle,
    idle_mark,
    idle_window,
    park_unless_woken,
    wake,
)
from app.modules.work.submission import nudge_after_commit

DISPATCH_DEFINITION = "printing.dispatch"
SUBJECT = "fleet/queue"
SLICE_SECONDS = 30.0
IDLE_SECONDS = 30.0

_provider_builder = None


def bind_provider_builder(builder) -> None:
    """Composition sets the provider client factory this process dispatches with."""
    global _provider_builder
    _provider_builder = builder


def provider_builder():
    if _provider_builder is not None:
        return _provider_builder
    from app.modules.printing.printer_provider import build_provider_registry

    return build_provider_registry()


def wake_dispatch() -> None:
    """New or released fleet work: unpark the dispatcher and nudge it."""
    from app.modules.work import nudge

    clear_idle(JobKind.PRINTING_DISPATCH)
    nudge(JobKind.PRINTING_DISPATCH)


def wake_dispatch_after_commit(session: Session) -> None:
    """Release waiting work together with the change that makes it routable.

    The wake is part of the caller's transaction: rolling back leaves the
    dispatcher parked. Which job may start, and where, is still the drain's
    decision.
    """
    wake(session, JobKind.PRINTING_DISPATCH)
    nudge_after_commit(session, JobKind.PRINTING_DISPATCH)


class DispatchSource:
    def pending(self, session: Session, *, now: datetime, limit: int) -> list[WorkItem]:
        if limit <= 0:
            return []
        queued = select(PrintJob.id).where(
            PrintJob.state == PrintJobState.QUEUED,
            col(PrintJob.id).not_in(held_jobs()),
            col(PrintJob.dispatch_claimed_at).is_(None),
            col(PrintJob.hold_reason).is_(None),
            start_schedule.due(now),
            live(PrintJob),
        )
        stranded = stranded_attempts(now).limit(1)
        parked = idle_window(session, JobKind.PRINTING_DISPATCH)
        if parked is not None and now < parked[1]:
            # Parked: only work queued or due since the drain gave up can wake it.
            queued = queued.where(
                or_(
                    col(PrintJob.created_at) > parked[0],
                    col(PrintJob.scheduled_start_at) > parked[0],
                )
            )
        if (
            session.exec(queued.limit(1)).first() is None
            and session.exec(stranded).first() is None
        ):
            return []
        return [WorkItem(subject_key=SUBJECT, priority=WorkPriority.INTERACTIVE)]

    def next_due(self, session: Session, *, now: datetime) -> datetime | None:
        parked = idle_window(session, JobKind.PRINTING_DISPATCH)
        moments = [start_schedule.next_start(session, now)]
        if parked is not None and now < parked[1]:
            moments.append(parked[1])
        return min(
            (ensure_utc(moment) for moment in moments if moment is not None),
            default=None,
        )


def _drain(ctx: JobContext) -> None:
    """Send what can be sent, and rest only once nothing is left to try.

    A slice whose time ran out, for example in an upload to a printer that then
    refused the start, has not looked at the jobs for the other printers.
    """
    from app.modules.printing.printer_jobs import (
        drain_dispatch_queue,
        reconcile_stranded_dispatches,
        scheduler_status,
    )

    mark = idle_mark(JobKind.PRINTING_DISPATCH)
    stranded = reconcile_stranded_dispatches()
    with get_session_factory().scoped_session() as session:
        start_schedule.hold_missed(session, utcnow())
    slice_ends = time.monotonic() + SLICE_SECONDS
    dispatched = run_async(
        drain_dispatch_queue(provider_builder(), budget_seconds=SLICE_SECONDS)
    )
    if dispatched == 0 and time.monotonic() < slice_ends:
        park_unless_woken(JobKind.PRINTING_DISPATCH, seconds=IDLE_SECONDS, mark=mark)
    else:
        clear_idle(JobKind.PRINTING_DISPATCH)
    ctx.update(
        result={
            "dispatched": dispatched,
            "stranded_settled": stranded,
            "last_dispatch_at": scheduler_status.last_dispatch_at.isoformat()
            if scheduler_status.last_dispatch_at
            else None,
            "last_error": scheduler_status.last_error,
            "sliced_at": utcnow().isoformat(),
        }
    )


def scheduler_snapshot() -> dict[str, object]:
    """The dispatcher's state, read from the database so every process agrees.

    ``running`` means dispatch Jobs can run (the engine is bound); ticks and
    outcomes come from the dispatch definition's cursor and latest Job, not
    from process memory, because the dispatch may run on another worker.
    """
    import json

    from app.db.models import Job, ReconcileCursor
    from app.modules.work import bound

    with get_session_factory().scoped_session() as session:
        cursor = session.get(ReconcileCursor, JobKind.PRINTING_DISPATCH)
        latest = session.exec(
            select(Job)
            .where(Job.kind == JobKind.PRINTING_DISPATCH)
            .order_by(col(Job.updated_at).desc(), col(Job.id).desc())
            .limit(1)
        ).first()
        result = json.loads(latest.status_json).get("result") or {} if latest else {}
        return {
            "running": bound(),
            "last_tick_at": cursor.last_pass_finished_at if cursor else None,
            "last_dispatch_at": result.get("last_dispatch_at"),
            "last_error": result.get("last_error"),
        }


def _sync_history(ctx: JobContext) -> None:
    from app.modules.printing import history_sync

    history_sync.run_step(ctx, provider_builder())


def definitions() -> list[JobDefinition]:
    from app.modules.printing.history_sync import HistorySyncSource

    return [
        JobDefinition(
            name=JobKind.PRINTING_DISPATCH,
            lane=LaneName.PRINTING,
            steps=(Step(f"{JobKind.PRINTING_DISPATCH.value}.drain", _drain),),
            source=DispatchSource(),
            retry=lambda _session, _subject: True,
            label="Fleet dispatch",
            drain=True,
        ),
        # Printer I/O, one printer per Job: network-bound like URL imports,
        # and kept off the single global dispatch lane.
        JobDefinition(
            name=JobKind.PRINTING_HISTORY_SYNC,
            lane=LaneName.NETWORK,
            steps=(Step(f"{JobKind.PRINTING_HISTORY_SYNC.value}.read", _sync_history),),
            source=HistorySyncSource(),
            label="Printer history sync",
        ),
    ]
