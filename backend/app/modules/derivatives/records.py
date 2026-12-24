"""The lifecycle of ``artifact_derivatives`` rows.

A row exists once a derivation was attempted at a recipe. Its absence at the
current recipe is what "pending" means, so every state here answers one
question for the source: is this kind satisfied for now, or does it need work?

- ``ready`` / ``skipped``: satisfied, unless an administrator regenerated the
  kind after the row was written.
- ``cancelled``: satisfied until a retry or a recipe bump; cancelling withdraws
  intent, so the source must not bring it back.
- ``failed``: waiting out its backoff, then pending again, until the attempts
  are exhausted; then satisfied (terminal) until a retry or a recipe bump.
- ``queued`` / ``running``: in flight. A row left in flight by a lost execution
  for longer than ``STALE_IN_FLIGHT`` is pending again.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import and_, delete, func, or_, update
from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.time import ensure_utc, utcnow
from app.db.affected import affected
from app.db.models import (
    ArtifactDerivative,
    DerivativeGroupRegeneration,
    DerivativeKind,
    DerivativeRegeneration,
    DerivativeState,
    File,
    FileType,
    JobKind,
    JobState,
    Model,
)
from app.db.scopes import live
from app.db.transactions import begin_write
from app.modules.work.contracts import JobExecution
from app.schemas.jobs import DerivativeRead, DerivativeStatus

from . import policy
from .kinds import group, groups_for, recipes_for

STALE_IN_FLIGHT = timedelta(hours=1)
_SATISFIED = {DerivativeState.READY, DerivativeState.SKIPPED}


def regenerations(
    session: Session, *, definitions: Sequence[JobKind] = ()
) -> dict[DerivativeKind, datetime]:
    # Kind-wide and group requests in one statement: callers ask per claim.
    kind_wide = select(
        col(DerivativeRegeneration.kind), col(DerivativeRegeneration.requested_at)
    )
    requests = (
        kind_wide.union_all(
            select(
                col(DerivativeGroupRegeneration.kind),
                col(DerivativeGroupRegeneration.requested_at),
            ).where(col(DerivativeGroupRegeneration.definition).in_(definitions))
        )
        if definitions
        else kind_wide
    )
    result: dict[DerivativeKind, datetime] = {}
    for kind, requested_at in session.execute(requests).tuples():
        requested = ensure_utc(requested_at)
        if kind not in result or requested > result[kind]:
            result[kind] = requested
    return result


def satisfied(
    row: ArtifactDerivative | None,
    *,
    now: datetime,
    regenerated_at: datetime | None = None,
) -> bool:
    """The Python mirror of the source's SQL predicate, for one row."""
    if row is None:
        return False
    state = row.state
    updated = ensure_utc(row.updated_at)
    if state in _SATISFIED:
        return regenerated_at is None or updated >= regenerated_at
    if state is DerivativeState.CANCELLED:
        return True
    if state is DerivativeState.FAILED:
        if row.attempts >= settings.derivative_max_attempts:
            return True
        return row.next_attempt_at is not None and ensure_utc(row.next_attempt_at) > now
    return (
        regenerated_at is None or updated >= regenerated_at
    ) and now - updated < STALE_IN_FLIGHT


def model_revision(session: Session, model_id: int) -> str:
    """An opaque value that differs whenever a derivative of the Model changed.

    A reader that holds a Model snapshot and a later observer of the same Model
    compare their revisions: equal means no derivative of its live Artifacts was
    created, removed or moved to another state in between. It orders nothing.
    """
    count, latest = session.exec(
        select(
            func.count(col(ArtifactDerivative.id)),
            func.max(col(ArtifactDerivative.updated_at)),
        )
        .join(File, col(File.id) == col(ArtifactDerivative.file_id))
        .where(col(File.model_id) == model_id, live(File))
    ).one()
    if latest is None:
        return "0"
    return f"{count}:{ensure_utc(latest).timestamp():.6f}"


def rows_for(session: Session, file: File) -> dict[DerivativeKind, ArtifactDerivative]:
    """This Artifact's rows at the current recipe of each applicable kind."""
    return _rows_at(session, file, recipes_for(file))


def _rows_at(
    session: Session, file: File, recipes: dict[DerivativeKind, int]
) -> dict[DerivativeKind, ArtifactDerivative]:
    assert file.id is not None
    rows = session.exec(
        select(ArtifactDerivative).where(ArtifactDerivative.file_id == file.id)
    ).all()
    return {
        row.kind: row
        for row in rows
        if row.kind in recipes and row.recipe_version == recipes[row.kind]
    }


def needed(
    session: Session, file: File, kinds: dict[DerivativeKind, int], *, now: datetime
) -> set[DerivativeKind]:
    """Which of ``kinds`` still need deriving for ``file`` right now."""
    current = rows_for(session, file)
    regen = regenerations(session, definitions=[g.definition for g in groups_for(file)])
    return {
        kind
        for kind in kinds
        if not satisfied(current.get(kind), now=now, regenerated_at=regen.get(kind))
    }


def begin(
    session: Session, file: File, kind: DerivativeKind, recipe: int, *, now: datetime
) -> ArtifactDerivative:
    row, _ = begin_reversible(session, file, kind, recipe, now=now)
    return row


def _start(session: Session, row: ArtifactDerivative, *, now: datetime) -> None:
    row.state = DerivativeState.RUNNING
    row.attempt_token = str(uuid4())
    row.attempts += 1
    row.next_attempt_at = None
    row.failure_reason = None
    row.updated_at = now
    session.add(row)


@dataclass(frozen=True)
class PriorClaim:
    """What ``begin`` overwrote on an existing row, so a claim can be undone."""

    state: DerivativeState
    attempt_token: str | None
    attempts: int
    next_attempt_at: datetime | None
    failure_reason: str | None
    updated_at: datetime


def begin_reversible(
    session: Session, file: File, kind: DerivativeKind, recipe: int, *, now: datetime
) -> tuple[ArtifactDerivative, PriorClaim | None]:
    """``begin``, keeping what it replaced; None when the row is new."""
    assert file.id is not None
    existing = session.exec(
        select(ArtifactDerivative).where(
            ArtifactDerivative.file_id == file.id,
            ArtifactDerivative.kind == kind,
            ArtifactDerivative.recipe_version == recipe,
        )
    ).first()
    prior = (
        None
        if existing is None
        else PriorClaim(
            existing.state,
            existing.attempt_token,
            existing.attempts,
            existing.next_attempt_at,
            existing.failure_reason,
            existing.updated_at,
        )
    )
    row = existing or ArtifactDerivative(
        file_id=file.id, kind=kind, recipe_version=recipe
    )
    _start(session, row, now=now)
    session.flush()
    return row, prior


def release(
    session: Session, attempt: "DerivativeAttempt", prior: PriorClaim | None
) -> None:
    """Undo a claim that never started its work, exactly as it found the row.

    The owner gives the output back to whoever finds it next, without spending
    an attempt or waiting out a retry backoff.
    """
    _, row = claim_running(session, attempt)
    if prior is None:
        session.delete(row)
        return
    row.state = prior.state
    row.attempt_token = prior.attempt_token
    row.attempts = prior.attempts
    row.next_attempt_at = prior.next_attempt_at
    row.failure_reason = prior.failure_reason
    row.updated_at = prior.updated_at
    session.add(row)


@dataclass(frozen=True)
class ArtifactSource:
    sha256: str
    file_type: FileType
    original_filename: str
    is_external: bool
    path: str
    size_bytes: int
    model_id: int
    external_library_id: int | None
    source_key: str | None
    source_mtime: float | None
    source_etag: str | None
    source_version_id: str | None

    @classmethod
    def of(cls, file: File) -> ArtifactSource:
        return cls(
            sha256=file.sha256,
            file_type=file.file_type,
            original_filename=file.original_filename,
            is_external=file.is_external,
            path=file.path,
            size_bytes=file.size_bytes,
            model_id=file.model_id,
            external_library_id=file.external_library_id,
            source_key=file.source_key,
            source_mtime=file.source_mtime,
            source_etag=file.source_etag,
            source_version_id=file.source_version_id,
        )


def require_execution(session: Session, execution: JobExecution) -> None:
    from app.modules.work.jobs import jobs

    if not jobs.owns_execution(
        session,
        execution.job_id,
        epoch=execution.execution_epoch,
        attempt=execution.attempt,
        state=JobState.RUNNING,
        for_update=True,
    ):
        raise AttemptSuperseded()


@dataclass(frozen=True)
class DerivativeAttempt:
    file_id: int
    kind: DerivativeKind
    recipe: int
    token: str
    source: ArtifactSource
    regenerated_at: datetime | None
    execution: JobExecution | None
    # Another producer may use the same inspection to prove its input absent.
    # Retain the generations already read under admission, never wall time.
    other_generations: tuple[tuple[DerivativeKind, datetime], ...] = ()


class AttemptSuperseded(Exception):
    """The execution no longer owns this Artifact's derivative output."""


def attempt(
    session: Session,
    file: File,
    row: ArtifactDerivative,
    *,
    execution: JobExecution | None = None,
) -> DerivativeAttempt:
    """Capture immutable publication authority immediately after ``begin``."""
    regen = regenerations(session, definitions=[g.definition for g in groups_for(file)])
    return _capture(file, row, regen, execution)


def _capture(
    file: File,
    row: ArtifactDerivative,
    generations: dict[DerivativeKind, datetime],
    execution: JobExecution | None,
) -> DerivativeAttempt:
    if (
        file.id is None
        or row.attempt_token is None
        or row.state is not DerivativeState.RUNNING
    ):
        raise ValueError("derivative_attempt_not_running")
    return DerivativeAttempt(
        file.id,
        row.kind,
        row.recipe_version,
        row.attempt_token,
        ArtifactSource.of(file),
        generations.get(row.kind),
        execution,
        tuple((kind, value) for kind, value in generations.items() if kind != row.kind),
    )


def begin_group(
    session: Session,
    file: File,
    definition: JobKind,
    *,
    now: datetime,
    execution: JobExecution | None,
) -> dict[DerivativeKind, DerivativeAttempt]:
    """Claim the outputs still owed under the producer's admission lock.

    The lock also serializes regeneration. The same generation that made an
    output eligible must be the one its publication will check.

    Replaying a Job after process death fences its stranded token, even while
    that attempt still counts as recent.
    """
    assert file.id is not None
    recipes = group(definition).recipes_for(file.file_type)
    current = _rows_at(session, file, recipes)
    regen = regenerations(session, definitions=[g.definition for g in groups_for(file)])
    attempts = {}
    for kind, recipe in recipes.items():
        row = current.get(kind)
        replay = (
            execution is not None
            and row is not None
            and row.state is DerivativeState.RUNNING
        )
        if not replay and satisfied(row, now=now, regenerated_at=regen.get(kind)):
            continue
        if row is None:
            row = ArtifactDerivative(file_id=file.id, kind=kind, recipe_version=recipe)
        _start(session, row, now=now)
        attempts[kind] = _capture(file, row, regen, execution)
    session.flush()
    return attempts


def require_context(session: Session, attempt: DerivativeAttempt) -> File:
    """Fence current execution and source independently of a completed basic output.

    Lock order is Job -> generation -> Model -> File -> derivative. PostgreSQL shares
    the generation lock across publishers; regenerate-all takes it exclusively.
    SQLite reserves its writer before reading. Locks last until caller commit.
    A rejected publication leaves its durable PENDING storage receipt for the
    ownership sweep; it must never delete bytes by pathname.
    """
    begin_write(session, immediate=True)
    with session.no_autoflush:
        if attempt.execution is not None:
            require_execution(session, attempt.execution)
        policy.lock_generation(session)
        model_id = session.exec(
            select(Model.id)
            .where(Model.id == attempt.source.model_id, live(Model))
            .with_for_update()
        ).first()
        file = session.exec(
            select(File)
            .where(File.id == attempt.file_id, live(File))
            .with_for_update()
            .execution_options(populate_existing=True)
        ).first()
        if (
            model_id is None
            or file is None
            or ArtifactSource.of(file) != attempt.source
        ):
            raise AttemptSuperseded()
        regen = regenerations(
            session, definitions=[g.definition for g in groups_for(file)]
        )
        if (
            regen.get(attempt.kind) != attempt.regenerated_at
            or recipes_for(file).get(attempt.kind) != attempt.recipe
        ):
            raise AttemptSuperseded()
    return file


def claim_running(
    session: Session, attempt: DerivativeAttempt
) -> tuple[File, ArtifactDerivative]:
    """Require current input authority and the exact RUNNING derivative token."""
    file = require_context(session, attempt)
    with session.no_autoflush:
        # Return the row protected by the conditional write, including any
        # changes since it was loaded in this session's identity map.
        row = session.execute(
            update(ArtifactDerivative)
            .where(
                col(ArtifactDerivative.file_id) == attempt.file_id,
                col(ArtifactDerivative.kind) == attempt.kind,
                col(ArtifactDerivative.recipe_version) == attempt.recipe,
                col(ArtifactDerivative.state) == DerivativeState.RUNNING,
                col(ArtifactDerivative.attempt_token) == attempt.token,
            )
            .values(attempt_token=attempt.token)
            .returning(ArtifactDerivative)
            .execution_options(synchronize_session=False, populate_existing=True)
        ).scalar_one_or_none()
        if row is None:
            raise AttemptSuperseded()
    return file, row


def mark_ready(
    session: Session,
    attempt: DerivativeAttempt,
    *,
    now: datetime,
    storage_key: str | None = None,
    output: dict[str, Any] | None = None,
    has_embedded_3mf_preview: bool | None = None,
    duration_ms: int | None = None,
    peak_rss_bytes: int | None = None,
) -> File:
    file, row = claim_running(session, attempt)
    row.attempt_token = None
    row.state = DerivativeState.READY
    row.storage_key = storage_key if storage_key is not None else row.storage_key
    row.output_json = json.dumps(output or {}, separators=(",", ":"), default=str)
    row.has_embedded_3mf_preview = has_embedded_3mf_preview
    row.failure_reason = None
    row.next_attempt_at = None
    row.duration_ms = duration_ms
    row.peak_rss_bytes = peak_rss_bytes
    row.updated_at = now
    session.add(row)
    return file


def mark_skipped(
    session: Session, attempt: DerivativeAttempt, reason: str, *, now: datetime
) -> None:
    """Nothing to produce for these bytes (G-code without an embedded image)."""
    _, row = claim_running(session, attempt)
    row.attempt_token = None
    row.state = DerivativeState.SKIPPED
    row.failure_reason = reason
    row.next_attempt_at = None
    row.updated_at = now
    session.add(row)


def mark_failed(
    session: Session,
    attempt: DerivativeAttempt,
    reason: str,
    *,
    now: datetime,
    deterministic: bool,
    duration_ms: int | None = None,
    peak_rss_bytes: int | None = None,
) -> None:
    _, row = claim_running(session, attempt)
    _mark_failed(
        session,
        row,
        reason,
        now=now,
        deterministic=deterministic,
        duration_ms=duration_ms,
        peak_rss_bytes=peak_rss_bytes,
    )


def _mark_failed(
    session: Session,
    row: ArtifactDerivative,
    reason: str,
    *,
    now: datetime,
    deterministic: bool,
    duration_ms: int | None = None,
    peak_rss_bytes: int | None = None,
) -> None:
    """Record a failure; a deterministic one exhausts the attempts at once."""
    row.attempt_token = None
    row.state = DerivativeState.FAILED
    row.failure_reason = reason
    row.duration_ms = duration_ms
    row.peak_rss_bytes = peak_rss_bytes
    if deterministic:
        row.attempts = max(row.attempts, settings.derivative_max_attempts)
    if row.attempts >= settings.derivative_max_attempts:
        row.next_attempt_at = None
    else:
        backoff = settings.derivative_backoff_seconds * 2 ** max(row.attempts - 1, 0)
        row.next_attempt_at = now + timedelta(seconds=min(backoff, 86400))
    row.updated_at = now
    session.add(row)


def fail_in_flight(
    session: Session,
    file_id: int,
    reason: str,
    *,
    now: datetime,
    kinds: dict[DerivativeKind, int] | None = None,
) -> int:
    """The job's failure hook: in-flight rows of ``file_id`` become failures."""
    rows = session.exec(
        select(ArtifactDerivative)
        .where(
            ArtifactDerivative.file_id == file_id,
            col(ArtifactDerivative.state).in_(
                [DerivativeState.QUEUED, DerivativeState.RUNNING]
            ),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    changed = 0
    for row in rows:
        if kinds is not None and (
            row.kind not in kinds or row.recipe_version != kinds[row.kind]
        ):
            continue
        _mark_failed(session, row, reason, now=now, deterministic=False)
        changed += 1
    return changed


def fail_unfinished(
    session: Session,
    file: File,
    reason: str,
    *,
    now: datetime,
    kinds: dict[DerivativeKind, int],
) -> None:
    """Persist the group's failure even when its producer failed before begin.

    Missing rows are discoverable intent. Leaving them absent after an early
    exception bypasses backoff and the attempt limit, creating a new Job each
    time the source runs. Preserve completed/cancelled outputs and already
    settled failures; only this group's unfinished current recipes failed.
    """
    if not kinds:
        return
    assert file.id is not None
    begin_write(session, immediate=True)
    current = {
        row.kind: row
        for row in session.exec(
            select(ArtifactDerivative)
            .where(
                ArtifactDerivative.file_id == file.id,
                or_(
                    *(
                        and_(
                            col(ArtifactDerivative.kind) == kind,
                            col(ArtifactDerivative.recipe_version) == recipe,
                        )
                        for kind, recipe in kinds.items()
                    )
                ),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }
    regen = regenerations(session, definitions=[g.definition for g in groups_for(file)])
    for kind, recipe in kinds.items():
        row = current.get(kind)
        in_flight = row is not None and row.state in {
            DerivativeState.QUEUED,
            DerivativeState.RUNNING,
        }
        if not in_flight and satisfied(row, now=now, regenerated_at=regen.get(kind)):
            continue
        if row is None:
            row = ArtifactDerivative(file_id=file.id, kind=kind, recipe_version=recipe)
        row.attempts = max(1, row.attempts) if in_flight else row.attempts + 1
        _mark_failed(session, row, reason, now=now, deterministic=False)


def cancel(
    session: Session, file: File, kinds: dict[DerivativeKind, int], *, now: datetime
) -> None:
    """Withdraw intent: every kind of the group is cancelled at its recipe."""
    begin_write(session, immediate=True)
    assert file.id is not None
    current = {
        row.kind: row
        for row in session.exec(
            select(ArtifactDerivative)
            .where(ArtifactDerivative.file_id == file.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
        if row.kind in kinds and row.recipe_version == kinds[row.kind]
    }
    for kind, recipe in kinds.items():
        row = current.get(kind) or ArtifactDerivative(
            file_id=file.id, kind=kind, recipe_version=recipe
        )
        if row.state in {DerivativeState.READY, DerivativeState.SKIPPED}:
            continue
        row.attempt_token = None
        row.state = DerivativeState.CANCELLED
        row.failure_reason = None
        row.next_attempt_at = None
        row.updated_at = now
        session.add(row)


def _retain_preview_output(
    session: Session, file_id: int, recipe: int, *, failed_only: bool
) -> bool:
    """Retry intent must not retire the last readable bundle."""
    predicate = [
        col(ArtifactDerivative.file_id) == file_id,
        col(ArtifactDerivative.kind) == DerivativeKind.PREVIEWS,
        col(ArtifactDerivative.recipe_version) == recipe,
        col(ArtifactDerivative.storage_key).is_not(None),
    ]
    if failed_only:
        predicate.append(
            col(ArtifactDerivative.state).in_(
                (DerivativeState.FAILED, DerivativeState.CANCELLED)
            )
        )
    return (
        affected(
            session,
            update(ArtifactDerivative)
            .where(*predicate)
            .values(
                state=DerivativeState.QUEUED,
                attempt_token=None,
                attempts=0,
                failure_reason=None,
                next_attempt_at=None,
                updated_at=utcnow() - STALE_IN_FLIGHT,
            ),
        )
        == 1
    )


def reset(
    session: Session, file: File, kinds: dict[DerivativeKind, int] | None = None
) -> int:
    """Make failed or cancelled kinds pending again (a retry)."""
    assert file.id is not None
    recipes = recipes_for(file)
    wanted = recipes if kinds is None else kinds
    removed = 0
    for kind, recipe in wanted.items():
        if kind is DerivativeKind.PREVIEWS and _retain_preview_output(
            session, file.id, recipe, failed_only=True
        ):
            removed += 1
            continue

        removed += affected(
            session,
            delete(ArtifactDerivative).where(
                col(ArtifactDerivative.file_id) == file.id,
                col(ArtifactDerivative.kind) == kind,
                col(ArtifactDerivative.recipe_version) == recipe,
                col(ArtifactDerivative.state).in_(
                    [DerivativeState.FAILED, DerivativeState.CANCELLED]
                ),
            ),
        )
    return removed


def invalidate(session: Session, file: File, kinds: list[DerivativeKind]) -> int:
    """Forget ``kinds`` at their current recipe, whatever their state.

    Used when an output is known to be broken despite its row (an audit found
    the thumbnail object missing): the kind becomes pending again, and the old
    output stays in place until its replacement is published.
    """
    assert file.id is not None
    recipes = recipes_for(file)
    removed = 0
    for kind in kinds:
        if kind not in recipes:
            raise ValueError(f"derivative_not_applicable:{kind}")
        if kind is DerivativeKind.PREVIEWS and _retain_preview_output(
            session, file.id, recipes[kind], failed_only=False
        ):
            removed += 1
            continue
        removed += affected(
            session,
            delete(ArtifactDerivative).where(
                col(ArtifactDerivative.file_id) == file.id,
                col(ArtifactDerivative.kind) == kind,
                col(ArtifactDerivative.recipe_version) == recipes[kind],
            ),
        )
    return removed


def read(
    session: Session,
    file: File,
    *,
    now: datetime | None = None,
    current_rows: dict[DerivativeKind, ArtifactDerivative] | None = None,
) -> list[DerivativeRead]:
    """Every applicable kind of ``file`` at its current recipe, pending included."""
    now = now or utcnow()
    current = rows_for(session, file) if current_rows is None else current_rows
    regen = regenerations(session, definitions=[g.definition for g in groups_for(file)])
    controls = policy.resolve(session)
    enabled = {
        kind: controls[g.definition].enabled
        for g in groups_for(file)
        for kind in g.kinds
    }
    final_failures = {
        kind: g.final_failures for g in groups_for(file) for kind in g.kinds
    }
    reads: list[DerivativeRead] = []
    for kind, recipe in sorted(recipes_for(file).items()):
        row = current.get(kind)
        if not enabled[kind] and (
            row is None
            or row.state
            not in {
                DerivativeState.READY,
                DerivativeState.SKIPPED,
                DerivativeState.RUNNING,
            }
        ):
            reads.append(
                DerivativeRead(
                    kind=kind, recipe_version=recipe, state=DerivativeStatus.DISABLED
                )
            )
            continue
        if row is None:
            reads.append(
                DerivativeRead(
                    kind=kind, recipe_version=recipe, state=DerivativeStatus.PENDING
                )
            )
            continue
        state = DerivativeStatus(row.state.value)
        stale = (
            enabled[kind]
            and row.state in _SATISFIED
            and kind in regen
            and ensure_utc(row.updated_at) < regen[kind]
        )
        reads.append(
            DerivativeRead(
                kind=kind,
                recipe_version=recipe,
                state=DerivativeStatus.PENDING if stale else state,
                attempts=row.attempts,
                failure_reason=row.failure_reason,
                updated_at=row.updated_at,
                retryable=enabled[kind]
                and row.state in {DerivativeState.FAILED, DerivativeState.CANCELLED}
                and row.failure_reason not in final_failures[kind],
            )
        )
    return reads
