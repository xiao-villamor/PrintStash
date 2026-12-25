"""The ``Job`` repository: creation, display-safe status, listing and retention.

A Job row is the application's record of background work on one subject. The
engine never owns it, so it survives a restore with a fresh engine database, an
engine swap, and an upgrade that cancels every in-flight execution.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Optional, cast

from sqlalchemy import bindparam, delete, func, literal, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.logging import get_logger
from app.core.time import ensure_utc, utcnow
from app.db.affected import affected
from app.db.models import (
    ACTIVE_JOB_STATES,
    File,
    IngestionScratchWindow,
    Job,
    JobKind,
    JobState,
    Model,
    StagingLease,
    WorkPriority,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.schemas.jobs import JobFailedItem, JobStatus, WorkFailure, WorkFailureArtifact

from .contracts import JobOutcome

logger = get_logger(__name__)

TERMINAL_STATES = frozenset({JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED})
_SECRET_QUERY = re.compile(
    r"(?i)(token|key|secret|password|cookie|signature|credential)=([^&\s]+)"
)
_ABS_PATH = re.compile(r"(?<![\w.-])(?:[A-Za-z]:[\\/]|/)[^\s:]+")
_MAX_FAILED_ITEMS = 100
_MAX_SUBJECT_KEY = 255
_STATUS_FIELDS = frozenset(JobStatus.model_fields) - {
    "job_id",
    "kind",
    "owner_user_id",
    "state",
    "priority",
    "attempts",
    "resubmits",
    "created_at",
    "started_at",
    "finished_at",
    "updated_at",
    "staging",
}
_COUNT_FIELDS = ("processed", "total", "succeeded", "deduplicated", "skipped", "failed")


def active_job_predicate() -> ColumnElement[bool]:
    """Expose closed active states to the database's partial-index planner.

    These values come only from the canonical enum, never request input. Bound
    state parameters prevent SQLite from proving the active-subject index's
    predicate; escaped SQLAlchemy literals preserve that proof on both dialects.
    Other query inputs remain bound parameters.
    """
    return col(Job.state).in_(
        [literal(state.value, literal_execute=True) for state in ACTIVE_JOB_STATES]
    )


class ActiveJobExists(Exception):
    """A non-terminal Job already claims this (definition, subject)."""

    def __init__(self, job_id: str) -> None:
        super().__init__(job_id)
        self.job_id = job_id


def safe_item(value: str | None) -> str | None:
    """Return a display-safe filename only; never expose server paths."""
    if not value:
        return None
    clean = value.replace("\\", "/").split("/")[-1].strip()
    clean = "".join(ch for ch in clean if ch.isprintable())
    return clean[:180] or None


def safe_error(value: str | None) -> str | None:
    """Remove paths and secret-bearing query values from user-facing errors."""
    if not value:
        return None
    clean = _SECRET_QUERY.sub(r"\1=[redacted]", value)
    clean = _ABS_PATH.sub("[path]", clean)
    clean = " ".join(clean.split())
    return clean[:500]


def failure_of(exc: BaseException) -> str:
    """The display-safe error a failed Job records for ``exc``.

    Its message, sanitized; an exception raised without one is still named,
    by its type, so a failure always says what failed.
    """
    return safe_error(str(exc)) or type(exc).__name__


def _safe_result(value: Any, key: str | None = None) -> Any:
    """Sanitize user-facing error/name fields without breaking manifest paths.

    ``entries[].name`` (archive manifests) is an archive-relative path, not a
    bare filename: stripping it to a basename would desync the UI from the
    selection it later submits.
    """
    if isinstance(value, dict):
        return {k: _safe_result(v, k) for k, v in value.items()}
    if isinstance(value, list):
        if key == "entries":
            return value
        return [_safe_result(item, key) for item in value]
    if isinstance(value, str) and key in {"error", "errors", "reason"}:
        return safe_error(value)
    if isinstance(value, str) and key == "name":
        return safe_item(value)
    return value


def status_of(row: Job) -> JobStatus:
    payload = json.loads(row.status_json)
    return JobStatus(
        job_id=row.id,
        staging=None,
        kind=row.kind,
        owner_user_id=row.owner_user_id,
        state=row.state,
        priority=row.priority,
        attempts=row.attempts,
        resubmits=row.resubmits,
        created_at=row.created_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        updated_at=row.updated_at,
        **{k: v for k, v in payload.items() if k in _STATUS_FIELDS},
    )


def _safe_failed_item(item: JobFailedItem) -> JobFailedItem:
    """A failed item's display-safe form; a name or reason sanitized to nothing
    is reported as redacted rather than dropped, so the count still adds up."""
    return JobFailedItem(
        name=safe_item(item.name) or "[redacted]",
        reason=safe_error(item.reason) or "[redacted]",
        retryable=item.retryable,
    )


def _merge(payload: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    """Merge reported fields into a status payload, sanitizing as it goes."""
    for key, value in fields.items():
        if value is None or key not in _STATUS_FIELDS:
            continue
        if key == "error":
            payload[key] = safe_error(str(value))
        elif key == "current_item":
            payload[key] = safe_item(str(value))
        elif key == "result":
            payload[key] = _safe_result(value)
        elif key == "progress":
            proposed = max(0.0, min(99.0, float(value)))
            payload[key] = max(float(payload.get("progress") or 0.0), proposed)
        elif key in _COUNT_FIELDS:
            payload[key] = max(0, int(value))
        elif key == "failed_items":
            payload[key] = [
                _safe_failed_item(JobFailedItem.model_validate(item)).model_dump()
                for item in list(value)[:_MAX_FAILED_ITEMS]
            ]
        elif isinstance(value, datetime):
            payload[key] = ensure_utc(value).isoformat()
        else:
            payload[key] = value
    return payload


@dataclass(frozen=True)
class Settlement:
    """What one settling write did to a Job this attempt holds.

    ``transitioned`` is false when an earlier write had already made the Job
    terminal. ``cleaned`` says the definition's settled cleanup committed with
    this write, so nothing has to replay it.
    """

    status: JobStatus
    transitioned: bool
    cleaned: bool


# Every Job listing and retention window agrees on one total order, so the
# rows a page shows, the rows its summaries cover, and the rows retention keeps
# are the same set even when several Jobs share an update timestamp.
_NEWEST_FIRST = (col(Job.updated_at).desc(), col(Job.id).desc())


# Reuse statement shapes, never their answers. A publisher only needs the
# three authority fields. A caller that mutates the Job still needs the
# entire row, including a refresh of any copy in its identity map.
_EXECUTION_ID = col(Job.id) == bindparam("execution_job_id")
_EXECUTION_FIELDS = select(Job.execution_epoch, Job.attempts, Job.state).where(
    _EXECUTION_ID
)
_LOCK_EXECUTION_FIELDS = _EXECUTION_FIELDS.with_for_update()
_LOCK_EXECUTION = (
    select(Job)
    .where(_EXECUTION_ID)
    .with_for_update()
    .execution_options(populate_existing=True)
)


class JobStore:
    """Every read and write of Job rows goes through this one owner."""

    def __init__(self) -> None:
        self._listeners: list[Any] = []

    # -- change notification ------------------------------------------------

    def subscribe(self, listener: Any) -> None:
        """Register ``listener(status)``, called after every committed change."""
        self._listeners.append(listener)

    def clear_listeners(self) -> None:
        self._listeners.clear()

    def _changed(self, status: JobStatus) -> None:
        for listener in list(self._listeners):
            try:
                listener(status)
            except Exception:  # noqa: BLE001 - delivery never fails the write
                logger.exception("job change listener failed")

    # -- creation -----------------------------------------------------------

    def create(
        self,
        *,
        definition: JobKind,
        subject_key: str,
        owner_user_id: int | None,
        priority: WorkPriority = WorkPriority.INTERACTIVE,
        session: Session | None = None,
        job_id: str | None = None,
        status: dict[str, Any] | None = None,
    ) -> str:
        """Create a queued Job, or raise ``ActiveJobExists`` for a claimed subject.

        With ``session`` the row joins the caller's transaction (the caller
        commits it together with the intent it records). Without one it commits
        on its own session.
        """
        if not 0 < len(subject_key) <= _MAX_SUBJECT_KEY:
            # A truncated key would claim another subject's Jobs.
            raise ValueError(f"job_subject_key_length:{len(subject_key)}")
        new_id = job_id or uuid.uuid4().hex
        now = utcnow()
        row = Job(
            id=new_id,
            kind=definition,
            subject_key=subject_key,
            owner_user_id=owner_user_id,
            priority=priority,
            state=JobState.QUEUED,
            status_json=json.dumps(_merge({}, status or {}), separators=(",", ":")),
            app_version=settings.app_version,
            created_at=now,
            updated_at=now,
        )
        if session is not None:
            existing = self._active_id(session, definition, subject_key)
            if existing is not None:
                raise ActiveJobExists(existing)
            session.add(row)
            session.flush()
            return new_id
        with get_session_factory().scoped_session() as own:
            existing = self._active_id(own, definition, subject_key)
            if existing is not None:
                raise ActiveJobExists(existing)
            own.add(row)
            # Every column is set above (no server defaults): read the status
            # now, since the commit expires the row and reading it after would
            # load it back.
            status_row = status_of(row)
            try:
                own.commit()
            except IntegrityError as exc:
                own.rollback()
                winner = self._active_id(own, definition, subject_key)
                if winner is None:
                    raise
                raise ActiveJobExists(winner) from exc
        self._changed(status_row)
        return new_id

    @staticmethod
    def _active_id(
        session: Session, definition: JobKind, subject_key: str
    ) -> str | None:
        return session.exec(
            select(Job.id).where(
                Job.kind == definition,
                Job.subject_key == subject_key,
                col(Job.state).in_(ACTIVE_JOB_STATES),
            )
        ).first()

    @staticmethod
    def awaits_submission(
        session: Session, definition: JobKind, *, besides: str
    ) -> bool:
        """Whether an active Job of ``definition`` other than ``besides`` has
        yet to reach the engine: never submitted, interrupted, or holding an
        epoch its last submission did not carry."""
        return (
            session.exec(
                select(Job.id)
                .where(
                    Job.kind == definition,
                    active_job_predicate(),
                    col(Job.id) != besides,
                    or_(
                        col(Job.state) == JobState.INTERRUPTED,
                        col(Job.attempts) == 0,
                        col(Job.submitted_epoch).is_(None),
                        col(Job.submitted_epoch) != col(Job.execution_epoch),
                    ),
                )
                .limit(1)
            ).first()
            is not None
        )

    @staticmethod
    def has_submitted_interactive_queue(
        session: Session, definition: JobKind, *, minimum: int = 1
    ) -> bool:
        # Only current attempts that made it to the engine can cover a wakeup.
        return (
            session.exec(
                select(Job.id)
                .where(
                    col(Job.kind) == definition,
                    active_job_predicate(),
                    col(Job.state) == JobState.QUEUED,
                    col(Job.priority) == WorkPriority.INTERACTIVE,
                    col(Job.submitted_epoch) == col(Job.execution_epoch),
                )
                .limit(1)
                .offset(minimum - 1)
            ).first()
            is not None
        )

    @staticmethod
    def any_active(
        session: Session,
        definitions: Iterable[JobKind],
        *,
        besides: str | None = None,
        priority: WorkPriority | None = None,
    ) -> bool:
        """Whether a Job of any of ``definitions`` other than ``besides`` is active.

        With ``priority``, only Jobs of that priority count.
        """
        kinds = list(definitions)
        if not kinds:
            return False
        statement = select(Job.id).where(
            col(Job.kind).in_(kinds), active_job_predicate()
        )
        if priority is not None:
            statement = statement.where(col(Job.priority) == priority)
        if besides is not None:
            statement = statement.where(col(Job.id) != besides)
        return session.exec(statement.limit(1)).first() is not None

    def active_for_subject(self, definition: JobKind, subject_key: str) -> str | None:
        with get_session_factory().scoped_session() as session:
            return self._active_id(session, definition, subject_key)

    @staticmethod
    def lock_execution(
        session: Session,
        job_id: str,
        *,
        epoch: str | None = None,
        attempt: int | None = None,
        states: Iterable[JobState] | None = None,
    ) -> Job | None:
        """Lock and validate execution authority in the caller's transaction."""
        begin_write(session, immediate=True)
        row = session.exec(_LOCK_EXECUTION, params={"execution_job_id": job_id}).first()
        if (
            row is None
            or (epoch is not None and row.execution_epoch != epoch)
            or (attempt is not None and row.attempts != attempt)
            or (states is not None and row.state not in states)
        ):
            return None
        return row

    @staticmethod
    def owns_execution(
        session: Session,
        job_id: str,
        *,
        epoch: str,
        attempt: int,
        state: JobState,
        for_update: bool = False,
    ) -> bool:
        """Check the current attempt, optionally fencing it until transaction end."""
        if for_update:
            begin_write(session, immediate=True)
        row = session.exec(
            _LOCK_EXECUTION_FIELDS if for_update else _EXECUTION_FIELDS,
            params={"execution_job_id": job_id},
        ).first()
        return row is not None and tuple(row) == (epoch, attempt, state)

    # -- status -------------------------------------------------------------

    def update(
        self,
        job_id: str,
        *,
        expected_attempt: int | None = None,
        expected_epoch: str | None = None,
        earlier: Sequence[dict[str, Any]] = (),
        **fields: Any,
    ) -> None:
        """Merge progress into an active Job.

        A terminal Job is immutable: a step still reporting after its Job was
        cancelled (the cancel races the running step) changes nothing.
        ``earlier`` are reports held back since the last write, merged first
        and in order, so several reports cost one transaction.
        """
        self._write(
            job_id,
            None,
            fields,
            expected_attempt=expected_attempt,
            expected_epoch=expected_epoch,
            earlier=earlier,
        )

    def finish(
        self,
        job_id: str,
        outcome: JobOutcome,
        *,
        expected_attempt: int | None = None,
        expected_epoch: str | None = None,
        **fields: Any,
    ) -> None:
        """The single terminal transition for every Job; the first one wins.

        A failure always says why: ``error`` is required with ``FAILED``.
        """
        self._write(
            job_id,
            outcome,
            fields,
            expected_attempt=expected_attempt,
            expected_epoch=expected_epoch,
        )

    def cancel_attempt(
        self,
        job_id: str,
        attempt: int,
        *,
        execution_epoch: str,
        expected_state: JobState,
        withdraw: Callable[[Session, str], None],
    ) -> JobStatus | None:
        """Withdraw intent and cancel atomically; a withdrawal error aborts both."""
        settlement = self._write(
            job_id,
            JobOutcome.CANCELLED,
            {"error": "cancelled_by_user"},
            expected_attempt=attempt,
            expected_epoch=execution_epoch,
            expected_state=expected_state,
            before_transition=withdraw,
        )
        return None if settlement is None else settlement.status

    def settle_attempt(
        self,
        job_id: str,
        attempt: int,
        outcome: JobOutcome,
        *,
        execution_epoch: str,
        on_failure: Callable[[Session, str, str], None],
        error: str | None = None,
        expected_state: JobState | None = None,
        **fields: Any,
    ) -> JobStatus | None:
        """Atomically settle matching engine evidence and its subject failure hook.

        Workers omit expected_state, which excludes a queued retry. Reconciliation
        supplies the state it observed, so evidence for a queued Job is explicit.
        """
        settlement = self.settle(
            job_id,
            attempt,
            outcome,
            execution_epoch=execution_epoch,
            on_failure=on_failure,
            error=error,
            expected_state=expected_state,
            **fields,
        )
        return None if settlement is None else settlement.status

    def settle(
        self,
        job_id: str,
        attempt: int,
        outcome: JobOutcome,
        *,
        execution_epoch: str,
        on_failure: Callable[[Session, str, str], None],
        on_settled: Callable[[Session, str], None] | None = None,
        on_transition: Callable[[Session], None] | None = None,
        error: str | None = None,
        expected_state: JobState | None = None,
        earlier: Sequence[dict[str, Any]] = (),
        **fields: Any,
    ) -> Settlement | None:
        """Settle an attempt and everything owed with it in one transaction.

        The terminal write, the subject's failure hook, the definition's settled
        cleanup (``on_settled``) and whatever the caller records because the Job
        ended (``on_transition``, run only by the write that ends it) commit
        together. Each hook has its own savepoint: a hook that fails is logged
        and undone, and the settlement stands.
        """
        if error is not None:
            fields["error"] = error
            fields.setdefault("retryable", outcome is JobOutcome.FAILED)
        return self._write(
            job_id,
            outcome,
            fields,
            expected_attempt=attempt,
            expected_epoch=execution_epoch,
            expected_state=expected_state,
            failure_hook=on_failure,
            settled_hook=on_settled,
            transition_hook=on_transition,
            earlier=earlier,
        )

    def reconcile_settled_attempt(
        self,
        job_id: str,
        attempt: int,
        hook: Callable[[Session, str], None],
        *,
        execution_epoch: str,
    ) -> None:
        """Replay cleanup only while the same attempt remains terminal.

        Retry takes this Job lock too. The staging hook may reclaim only exact
        receipts and is idempotent; holding the lock keeps its reads and cleanup
        from crossing into a new attempt that reuses this Job's leases.
        """
        with get_session_factory().scoped_session() as session:
            row = self.lock_execution(
                session,
                job_id,
                epoch=execution_epoch,
                attempt=attempt,
                states=TERMINAL_STATES,
            )
            if row is None:
                return
            try:
                hook(session, row.subject_key)
                session.commit()
            except Exception:  # noqa: BLE001 - startup retries exact-receipt cleanup
                session.rollback()
                logger.exception(
                    "job settlement cleanup failed", extra={"job_id": job_id}
                )

    def _write(
        self,
        job_id: str,
        outcome: JobOutcome | None,
        fields: dict[str, Any],
        *,
        expected_attempt: int | None,
        expected_epoch: str | None,
        expected_state: JobState | None = None,
        failure_hook: Callable[[Session, str, str], None] | None = None,
        before_transition: Callable[[Session, str], None] | None = None,
        settled_hook: Callable[[Session, str], None] | None = None,
        transition_hook: Callable[[Session], None] | None = None,
        earlier: Sequence[dict[str, Any]] = (),
    ) -> Settlement | None:
        if outcome is JobOutcome.FAILED:
            error = fields.get("error")
            if not isinstance(error, str) or not error.strip():
                raise ValueError("failed_job_requires_error")
        with get_session_factory().scoped_session() as session:
            if expected_attempt is not None and expected_epoch is None:
                raise ValueError("execution_epoch_required")
            row = self.lock_execution(
                session, job_id, epoch=expected_epoch, attempt=expected_attempt
            )
            if row is None or (
                expected_attempt is not None
                and (
                    (row.state is JobState.QUEUED and expected_state is None)
                    or (expected_state is not None and row.state is not expected_state)
                )
            ):
                return None
            terminal = row.state in TERMINAL_STATES
            if terminal and failure_hook is None:
                return None
            terminal_metrics: tuple[str, float] | None = None
            if not terminal:
                if before_transition is not None:
                    before_transition(session, row.subject_key)
                payload = json.loads(row.status_json)
                for report in earlier:
                    payload = _merge(payload, report)
                payload = _merge(payload, fields)
                now = utcnow()
                if outcome is not None:
                    terminal_metrics = self._apply_terminal(row, payload, outcome, now)
                row.status_json = json.dumps(payload, separators=(",", ":"))
                row.updated_at = now
                session.add(row)
                session.flush()
            status = status_of(row)
            if (
                not terminal
                and failure_hook is not None
                and row.state
                in {
                    JobState.FAILED,
                    JobState.CANCELLED,
                }
            ):
                if status.error is None:
                    raise RuntimeError(f"failed_job_without_error:{job_id}")
                try:
                    with session.begin_nested():
                        failure_hook(session, row.subject_key, status.error)
                except Exception:  # noqa: BLE001 - settlement survives a broken hook
                    logger.exception(
                        "job failure hook failed", extra={"job_id": job_id}
                    )
            cleaned = False
            if settled_hook is not None and row.state in TERMINAL_STATES:
                try:
                    with session.begin_nested():
                        settled_hook(session, row.subject_key)
                    cleaned = True
                except Exception:  # noqa: BLE001 - startup retries exact-receipt cleanup
                    logger.exception(
                        "job settlement cleanup failed", extra={"job_id": job_id}
                    )
            if transition_hook is not None and not terminal and outcome is not None:
                try:
                    with session.begin_nested():
                        transition_hook(session)
                except Exception:  # noqa: BLE001 - settlement survives a broken hook
                    logger.exception(
                        "job transition hook failed", extra={"job_id": job_id}
                    )
            session.commit()
        if terminal_metrics is not None:
            self._record_terminal(status, *terminal_metrics)
        if not terminal:
            self._changed(status)
        return Settlement(status=status, transitioned=not terminal, cleaned=cleaned)

    @staticmethod
    def _apply_terminal(
        row: Job, payload: dict[str, Any], outcome: JobOutcome, now: datetime
    ) -> tuple[str, float]:
        if row.started_at is None:
            # Even a Job that failed before useful work keeps the only valid
            # sequence: queued -> running -> terminal.
            row.started_at = now
        row.state = outcome.state
        row.finished_at = now
        payload["progress"] = 100.0
        payload["stage"] = "completed"
        if outcome is JobOutcome.COMPLETED:
            payload.setdefault(
                "completion",
                "partial"
                if payload.get("failed") or payload.get("skipped")
                else "complete",
            )
            result = payload["completion"]
        else:
            payload.pop("completion", None)
            result = outcome.value
        duration = (ensure_utc(now) - ensure_utc(row.started_at)).total_seconds()
        return result, duration

    @staticmethod
    def _record_terminal(status: JobStatus, result: str, duration: float) -> None:
        from app.core.metrics import record_job_terminal

        record_job_terminal(status.kind, result, duration)
        logger.info(
            "job_terminal job_id=%s kind=%s duration_s=%.3f result=%s",
            status.job_id,
            status.kind.value,
            duration,
            result,
        )

    def get(self, job_id: str) -> Optional[JobStatus]:
        with get_session_factory().scoped_session() as session:
            row = session.get(Job, job_id)
            if row is None:
                return None
            from app.modules.ingestion.staging_views import attach_summaries

            status = status_of(row)
            attach_summaries(session, [status], select(Job.id).where(Job.id == job_id))
            return status

    def row(self, session: Session, job_id: str) -> Job | None:
        return session.get(Job, job_id)

    # -- listing ------------------------------------------------------------

    def list_for_user(
        self,
        user_id: int,
        *,
        is_superuser: bool = False,
        terminal_limit: int = 20,
        tracked_job_ids: tuple[str, ...] = (),
        kinds: Iterable[JobKind] | None = None,
        include_system: bool = False,
    ) -> list[JobStatus]:
        """Active Jobs, the most recent terminal ones, and any tracked by id.

        Each is listed with a review manifest's items left out; the whole
        result is ``get``'s.

        A user sees only Jobs they own. An administrator sees user-owned Jobs
        and scheduled backups in Tasks; other system Jobs (no owner) require
        ``include_system`` so high-volume maintenance does not bury Tasks.
        """
        terminal_limit = max(0, min(100, terminal_limit))
        with get_session_factory().scoped_session() as session:
            scope: list[Any] = []
            if is_superuser and include_system:
                pass
            elif is_superuser:
                scope.append(
                    or_(
                        col(Job.owner_user_id).is_not(None),
                        col(Job.kind) == JobKind.BACKUPS_AUTOMATIC,
                    )
                )
            else:
                scope.append(Job.owner_user_id == user_id)
            if kinds is not None:
                scope.append(col(Job.kind).in_(tuple(kinds)))
            active = session.exec(
                select(Job)
                .where(*scope, col(Job.state).in_(ACTIVE_JOB_STATES))
                .order_by(*_NEWEST_FIRST)
                .limit(1000)
            ).all()
            terminal = session.exec(
                select(Job)
                .where(*scope, col(Job.state).in_(TERMINAL_STATES))
                .order_by(*_NEWEST_FIRST)
                .limit(terminal_limit)
            ).all()
            tracked = (
                session.exec(
                    select(Job).where(*scope, col(Job.id).in_(tracked_job_ids))
                ).all()
                if tracked_job_ids
                else []
            )
            rows = {row.id: row for row in [*active, *terminal, *tracked]}
            ordered = sorted(
                rows.values(), key=lambda r: (r.updated_at, r.id), reverse=True
            )
            from app.modules.ingestion.job_results import listed_result
            from app.modules.ingestion.staging_views import attach_summaries

            statuses = [status_of(row) for row in ordered]
            for status in statuses:
                status.result = listed_result(status.result)
            selected = select(Job.id).where(
                *scope,
                or_(
                    col(Job.state).in_(ACTIVE_JOB_STATES),
                    col(Job.id).in_(
                        select(Job.id)
                        .where(*scope, col(Job.state).in_(TERMINAL_STATES))
                        .order_by(*_NEWEST_FIRST)
                        .limit(terminal_limit)
                    ),
                    col(Job.id).in_(tracked_job_ids),
                ),
            )
            attach_summaries(session, statuses, selected)
            return statuses

    def failed(
        self, *, limit: int = 50, excluded_kinds: Sequence[JobKind] = ()
    ) -> list[WorkFailure]:
        from app.modules.derivatives.kinds import file_id_of, is_derivative
        from app.modules.ingestion.staging_views import attach_summaries

        with get_session_factory().scoped_session() as session:
            query = (
                select(Job)
                .where(
                    Job.state == JobState.FAILED, col(Job.kind).not_in(excluded_kinds)
                )
                .order_by(*_NEWEST_FIRST)
                .limit(limit)
            )
            rows = session.exec(query).all()
            statuses = [status_of(row) for row in rows]
            attach_summaries(
                session,
                statuses,
                select(Job.id).where(col(Job.id).in_([row.id for row in rows])),
            )
            targets: dict[str, int] = {}
            for row in rows:
                if not is_derivative(row.kind):
                    continue
                try:
                    targets[row.id] = file_id_of(row.subject_key)
                except ValueError:
                    # Failed legacy or malformed intents still belong in the list.
                    continue
            artifacts = (
                {
                    file_id: WorkFailureArtifact(
                        model_id=model_id, model_name=model_name, filename=filename
                    )
                    for file_id, model_id, model_name, filename in session.exec(
                        select(
                            File.id, File.model_id, Model.name, File.original_filename
                        )
                        .join(Model, col(Model.id) == col(File.model_id))
                        .where(
                            live(File),
                            live(Model),
                            col(File.id).in_(set(targets.values())),
                        )
                    )
                }
                if targets
                else {}
            )
            return [
                WorkFailure(
                    **status.model_dump(),
                    artifact=artifacts.get(file_id)
                    if (file_id := targets.get(status.job_id)) is not None
                    else None,
                )
                for status in statuses
            ]

    def counts_by_definition(self) -> dict[JobKind, dict[JobState, int]]:
        with get_session_factory().scoped_session() as session:
            rows = session.exec(
                select(Job.kind, Job.state, func.count(col(Job.id))).group_by(
                    Job.kind, Job.state
                )
            ).all()
        counts: dict[JobKind, dict[JobState, int]] = {}
        for kind, state, count in cast(Sequence[tuple[JobKind, JobState, int]], rows):
            counts.setdefault(kind, {})[state] = int(count)
        return counts

    def snapshot_counts(self) -> dict[str, int]:
        """Count Jobs by state, plus a total and the number that look stuck."""
        counts = {state.value: 0 for state in JobState}
        with get_session_factory().scoped_session() as session:
            rows = session.exec(
                select(Job.state, func.count(col(Job.id))).group_by(Job.state)
            ).all()
            for state, count in cast(Sequence[tuple[JobState, int]], rows):
                counts[state.value] = int(count)
            stuck = session.exec(
                select(func.count(col(Job.id))).where(
                    col(Job.state).in_(ACTIVE_JOB_STATES),
                    Job.updated_at
                    < utcnow()
                    - timedelta(seconds=settings.jobs_reconcile_interval_seconds * 3),
                )
            ).one()
        from app.core.metrics import set_stuck_jobs

        set_stuck_jobs(int(stuck))
        counts["total"] = sum(counts[state.value] for state in JobState)
        return counts

    # -- retention ----------------------------------------------------------

    def prune(self, *, now: datetime | None = None) -> int:
        """Drop terminal history only after durable input and scratch custody end.

        User Jobs are kept ``jobs_retention_days`` and capped per user; system
        Jobs (no owner) are high-volume backfill records and keep a day.
        """
        now = now or utcnow()
        user_cutoff = now - timedelta(days=settings.jobs_retention_days)
        system_cutoff = now - timedelta(hours=settings.jobs_system_retention_hours)
        terminal = list(TERMINAL_STATES)
        unleased = ~col(Job.id).in_(
            select(StagingLease.job_id).where(col(StagingLease.job_id).is_not(None))
        )
        # A retry may move the input lease to a new Job while the old actor
        # still reads it. Preserve the origin's subject authority until its
        # exact scratch receipt is retired, even after job_id is detached.
        without_scratch = ~col(Job.id).in_(
            select(IngestionScratchWindow.origin_job_id).where(
                col(IngestionScratchWindow.origin_job_id).is_not(None)
            )
        )
        with get_session_factory().scoped_session() as session:
            removed = affected(
                session,
                delete(Job).where(
                    col(Job.state).in_(terminal),
                    unleased,
                    without_scratch,
                    or_(
                        (col(Job.owner_user_id).is_(None))
                        & (col(Job.finished_at) < system_cutoff),
                        (col(Job.owner_user_id).is_not(None))
                        & (col(Job.finished_at) < user_cutoff),
                    ),
                ),
            )
            owners = session.exec(
                select(Job.owner_user_id)
                .where(col(Job.owner_user_id).is_not(None))
                .group_by(col(Job.owner_user_id))
                .having(func.count(col(Job.id)) > settings.jobs_retention_per_user)
            ).all()
            for owner in owners:
                keep = (
                    select(Job.id)
                    .where(col(Job.owner_user_id) == owner)
                    .order_by(*_NEWEST_FIRST)
                    .limit(settings.jobs_retention_per_user)
                )
                removed += affected(
                    session,
                    delete(Job).where(
                        col(Job.owner_user_id) == owner,
                        col(Job.state).in_(terminal),
                        unleased,
                        without_scratch,
                        ~col(Job.id).in_(keep),
                    ),
                )
            session.commit()
        return removed


jobs = JobStore()
