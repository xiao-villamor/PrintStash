"""The background work of Pending Imports.

Owns the Work Source, the steps and the Job Definitions for resolving, importing
and retention.
"""

from __future__ import annotations

from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import CaptureUploadSlot, InboxItem, InboxItemState, JobKind
from app.db.session import get_session_factory
from app.modules.ingestion import scratch_windows
from app.modules.ingestion.inbox import (
    disposal,
    import_execution,
    resolution,
    stored_data,
)
from app.modules.ingestion.inbox.lifecycle import PENDING_IMPORT
from app.modules.work.jobs import safe_error


def _item_id(subject_key: str) -> int:
    prefix, _, value = subject_key.partition("/")
    if prefix != "inbox_item" or not value.isdigit():
        raise ValueError(f"not_a_pending_import:{subject_key}")
    return int(value)


class ResolveSource:
    """Captured URL imports that still need resolving to a manifest.

    Pull, so a capture never depends on the request that created it having
    dispatched anything: every CAPTURED item with a source URL is pending.
    """

    def pending(self, session: Session, *, now, limit: int):
        from app.db.models import WorkPriority
        from app.modules.work.contracts import WorkItem

        rows = session.exec(
            select(InboxItem.id, InboxItem.owner_user_id)
            .where(
                InboxItem.state == InboxItemState.CAPTURED,
                col(InboxItem.source_url).is_not(None),
                col(InboxItem.capture_request_key).is_(None),
                ~select(CaptureUploadSlot.id)
                .where(CaptureUploadSlot.inbox_item_id == InboxItem.id)
                .exists(),
            )
            .order_by(col(InboxItem.id))
            .limit(limit)
        ).all()
        return [
            WorkItem(
                subject_key=f"inbox_item/{item_id}",
                priority=WorkPriority.INTERACTIVE,
                owner_user_id=owner,
            )
            for item_id, owner in rows
        ]

    def next_due(self, session: Session, *, now):
        return None


def _resolve_step(ctx) -> None:
    from app.modules.work.async_steps import run_async

    run_async(
        resolution.resolve(
            _item_id(ctx.subject_key),
            owner=scratch_windows.JobWindowOwner(ctx.job_id, ctx.execution_epoch),
            session_factory=get_session_factory(),
        )
    )


def _import_step(ctx) -> None:
    import_execution.run_import_job(_item_id(ctx.subject_key), ctx)


def _withdraw(session: Session, subject_key: str) -> None:
    """Cancelling a Pending Import's Job fails the item; the user may dismiss it."""
    row = session.get(InboxItem, _item_id(subject_key))
    if row is None or row.state not in {
        InboxItemState.CAPTURED,
        InboxItemState.RESOLVING,
        InboxItemState.IMPORTING,
    }:
        return
    PENDING_IMPORT.enter(row, InboxItemState.FAILED)
    row.error_code = "cancelled"
    row.retryable = True
    row.updated_at = utcnow()
    session.add(row)


def _failed(session: Session, subject_key: str, reason: str) -> None:
    """Settle the item of a Job that failed, retryable unless its data is damaged.

    Damaged stored data reads the same on every attempt.
    """
    row = session.get(InboxItem, _item_id(subject_key))
    if row is None or row.state not in {
        InboxItemState.RESOLVING,
        InboxItemState.IMPORTING,
    }:
        return
    PENDING_IMPORT.enter(row, InboxItemState.FAILED)
    row.error_code = safe_error(reason) or "import_failed"
    row.retryable = row.error_code != stored_data.DATA_UNREADABLE
    row.updated_at = utcnow()
    session.add(row)


def _retention() -> dict[str, int]:
    return {
        "history": disposal.prune_history(),
        "browser_leases": disposal.prune_expired_browser_leases(),
    }


def definitions():
    """The Job Definitions of Pending Imports.

    An item owns its retry, which may reselect files, so the Jobs' own retry defers
    to that flow.
    """
    from app.db.models import LaneName
    from app.modules.work.contracts import JobDefinition, Step
    from app.modules.work.sources import fixed, scheduled

    return [
        scheduled(
            JobKind.INGESTION_INBOX_RETENTION,
            cron=fixed("35 * * * *"),
            run=_retention,
            label="Pending Import retention",
        ),
        JobDefinition(
            name=JobKind.INGESTION_INBOX_RESOLVE,
            lane=LaneName.NETWORK,
            steps=(
                Step(f"{JobKind.INGESTION_INBOX_RESOLVE.value}.run", _resolve_step),
            ),
            source=ResolveSource(),
            cancel=_withdraw,
            on_failure=_failed,
            retry=lambda _session, _subject: False,
            label="Pending Import resolution",
        ),
        JobDefinition(
            name=JobKind.INGESTION_INBOX_IMPORT,
            lane=LaneName.NETWORK,
            steps=(Step(f"{JobKind.INGESTION_INBOX_IMPORT.value}.run", _import_step),),
            cancel=_withdraw,
            on_failure=_failed,
            retry=lambda _session, _subject: False,
            label="Pending Imports",
            adds_to_library=True,
        ),
    ]
