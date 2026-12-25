"""Durable bounded scans: normalized scopes, a fenced writer and checkpoints.

A run is the intent (scope, settings snapshot) and its resumable progress.
Which process advances it, and when, is the job engine's business: each run
is the subject of ``similarity.analyze`` Jobs, one execution at a time.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Sequence
from datetime import timedelta
from typing import Literal

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import NotNullable, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, or_, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import (
    Collection,
    CollectionRole,
    ExternalLibrary,
    File,
    FileType,
    Model,
    SimilarityRun,
    User,
)
from app.db.scopes import live
from app.modules.identity.rbac import accessible_collection_ids_stmt
from app.modules.media.fingerprints import ALGORITHM_VERSION
from app.modules.similarity import pairs
from app.modules.similarity.configuration import read_settings
from app.modules.similarity.fingerprints import encode_json, live_source_predicates
from app.modules.similarity.retrieval import editable_models

Scope = Literal["library", "collections", "models", "sources"]
_SCOPE: TypeAdapter[Scope] = TypeAdapter(Scope)
TERMINAL = ("completed", "cancelled", "failed")
REUSE_ATTEMPTS = 3
MAX_SCOPE_IDS = 1000


def _checked_scope(value: str, ids: object) -> tuple[Scope, tuple[int, ...]]:
    try:
        scope = _SCOPE.validate_python(value)
    except ValidationError as exc:
        raise OperationError("similarity_scope_invalid") from exc
    if (
        not isinstance(ids, list)
        or len(ids) > MAX_SCOPE_IDS
        or any(type(item) is not int or not 1 <= item < 2**63 for item in ids)
    ):
        raise OperationError("similarity_scope_invalid")
    if scope == "library":
        if ids:
            raise OperationError("similarity_scope_invalid")
    elif not ids:
        raise OperationError("similarity_scope_empty")
    return scope, tuple(sorted(set(ids)))


def _stored_scope(run: SimilarityRun) -> tuple[Scope, tuple[int, ...]]:
    try:
        ids = json.loads(run.scope_ids_json)
    except ValueError as exc:
        raise OperationError("similarity_scope_invalid") from exc
    return _checked_scope(run.scope, ids)


def revalidate_scope(session: Session, actor: User, run: SimilarityRun) -> None:
    _require_access(session, actor, *_stored_scope(run))


def normalize_scope(
    session: Session, actor: User, scope: Scope, ids: list[int]
) -> tuple[int, ...]:
    scope, normalized = _checked_scope(scope, ids)
    _require_access(session, actor, scope, normalized)
    return normalized


def _scope_allowed(actor: User, scope: Scope) -> bool:
    return actor.is_superuser or scope in ("models", "collections")


def _permitted_ids(
    session: Session, actor: User, scope: Scope, requested: set[int]
) -> set[int]:
    if scope == "library":
        return set()
    if scope == "sources":
        key = col(ExternalLibrary.id)
        query = select(NotNullable(key))
    elif scope == "models":
        key = col(Model.id)
        query = select(NotNullable(key)).where(
            live(Model), editable_models(session, actor)
        )
    else:
        key = col(Collection.id)
        query = accessible_collection_ids_stmt(session, actor, CollectionRole.EDIT)
    return set(session.exec(query.where(key.in_(sorted(requested)))))


def _require_access(
    session: Session, actor: User, scope: Scope, normalized: tuple[int, ...]
) -> None:
    if not _scope_allowed(actor, scope):
        raise OperationError("admin_required", kind=ErrorKind.FORBIDDEN)
    requested = set(normalized)
    if requested != _permitted_ids(session, actor, scope, requested):
        raise OperationError("similarity_scope_unavailable", kind=ErrorKind.NOT_FOUND)


type _HistoryScopes = dict[int, tuple[int, ...]]


def _history_batches(
    entries: _HistoryScopes,
) -> Iterator[tuple[set[int], _HistoryScopes]]:
    targets: set[int] = set()
    batch: _HistoryScopes = {}
    for position, ids in entries.items():
        if len(targets.union(ids)) > MAX_SCOPE_IDS:
            yield targets, batch
            targets, batch = set(), {}
        targets.update(ids)
        batch[position] = ids
    if batch:
        yield targets, batch


def visible_history(
    session: Session, actor: User, page: Sequence[SimilarityRun]
) -> list[SimilarityRun]:
    scopes: dict[Scope, _HistoryScopes] = {}
    for position, row in enumerate(page):
        if not actor.is_superuser and row.actor_id != actor.id:
            continue
        try:
            scope, ids = _stored_scope(row)
        except OperationError:
            continue
        if _scope_allowed(actor, scope):
            scopes.setdefault(scope, {})[position] = ids

    visible: set[int] = set()
    for scope, entries in scopes.items():
        for targets, batch in _history_batches(entries):
            permitted = _permitted_ids(session, actor, scope, targets)
            visible.update(
                position for position, ids in batch.items() if permitted.issuperset(ids)
            )
    return [row for position, row in enumerate(page) if position in visible]


def active_scope_key(actor: User, scope: Scope, normalized: tuple[int, ...]) -> str:
    """Identify the one active run an actor may have for a scope and algorithm.

    Actor-specific progress must not leak through another editor's conflicts.
    Fingerprint leases still coalesce work between overlapping actors/scopes.
    """
    return hashlib.sha256(
        encode_json([actor.id, scope, normalized, ALGORITHM_VERSION]).encode()
    ).hexdigest()


def start_in_transaction(
    session: Session,
    actor: User,
    *,
    scope: Scope = "library",
    ids: list[int] | None = None,
    trigger: str = "manual",
) -> SimilarityRun:
    normalized = normalize_scope(session, actor, scope, ids or [])
    config = read_settings(session)
    if not config.enabled:
        raise OperationError("similarity_disabled", kind=ErrorKind.CONFLICT)
    run = SimilarityRun(
        actor_id=actor.id,
        scope=scope,
        scope_ids_json=encode_json(normalized),
        active_scope_key=active_scope_key(actor, scope, normalized),
        algorithm_version=ALGORITHM_VERSION,
        settings_json=config.model_dump_json(),
        trigger=trigger,
    )
    try:
        with session.begin_nested():
            session.add(run)
            session.flush()
    except IntegrityError as exc:
        raise OperationError("similarity_run_active", kind=ErrorKind.CONFLICT) from exc
    return run


def start(
    session: Session,
    actor: User,
    *,
    scope: Scope = "library",
    ids: list[int] | None = None,
    trigger: str = "manual",
) -> SimilarityRun:
    try:
        run = start_in_transaction(
            session, actor, scope=scope, ids=ids, trigger=trigger
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(run)
    return run


def start_or_reuse(
    session: Session,
    actor: User,
    *,
    scope: Scope = "library",
    ids: list[int] | None = None,
) -> SimilarityRun:
    """Start the scope's run, or return the one that already holds it.

    The holder may finish between the conflict and the read; its scope is then
    free and the start is tried again, a bounded number of times.
    """
    attempt = 1
    while True:
        try:
            return start(session, actor, scope=scope, ids=ids)
        except OperationError as exc:
            if exc.code != "similarity_run_active":
                raise
            normalized = normalize_scope(session, actor, scope, ids or [])
            active = session.exec(
                select(SimilarityRun).where(
                    SimilarityRun.active_scope_key
                    == active_scope_key(actor, scope, normalized)
                )
            ).one_or_none()
            if active is not None:
                return active
            if attempt == REUSE_ATTEMPTS:
                raise
            attempt += 1


def require(session: Session, actor: User, run_id: int) -> SimilarityRun:
    run = session.get(SimilarityRun, run_id)
    if run is None or not (actor.is_superuser or run.actor_id == actor.id):
        raise OperationError("similarity_run_not_found", kind=ErrorKind.NOT_FOUND)
    revalidate_scope(session, actor, run)
    return run


def cancel(session: Session, actor: User, run_id: int) -> SimilarityRun:
    run = require(session, actor, run_id)
    if run.state not in TERMINAL:
        session.connection().execute(
            update(SimilarityRun)
            .where(
                col(SimilarityRun.id) == run_id,
                col(SimilarityRun.state).not_in(TERMINAL),
            )
            .values(cancel_requested=True, state="cancelling")
        )
        session.commit()
        session.refresh(run)
    return run


def take(session: Session, run_id: int, writer: str) -> SimilarityRun | None:
    """Make ``writer`` the execution that may publish for this run.

    The engine already runs one execution per run at a time, so this never
    competes: it only moves the write fence to the current attempt, which
    retires any earlier attempt that is somehow still alive.
    """
    changed = session.connection().execute(
        update(SimilarityRun)
        .where(
            col(SimilarityRun.id) == run_id, col(SimilarityRun.state).not_in(TERMINAL)
        )
        .values(writer=writer)
    )
    session.commit()
    if changed.rowcount != 1:
        return None
    run = session.get(SimilarityRun, run_id)
    assert run is not None
    session.refresh(run)
    return run


def checkpoint(
    session: Session,
    run: SimilarityRun,
    token: str,
    *,
    progress: dict | None = None,
    counters: dict | None = None,
    phase: str | None = None,
    state: str = "running",
    failure_code: str | None = None,
) -> bool:
    """Commit a bounded unit only while ``token`` is the run's writer; cancellation wins."""
    now = utcnow()
    cancelling = session.exec(
        select(SimilarityRun.cancel_requested).where(col(SimilarityRun.id) == run.id)
    ).first()
    if cancelling:
        state = "cancelled"
    values = dict(
        state=state,
        phase=phase or run.phase,
        checkpoint_json=encode_json(
            progress if progress is not None else json.loads(run.checkpoint_json)
        ),
        counters_json=encode_json(
            counters if counters is not None else json.loads(run.counters_json)
        ),
        failure_code=failure_code,
        started_at=run.started_at or now,
    )
    if state in TERMINAL:
        values.update(finished_at=now, active_scope_key=None, writer=None)
    changed = session.connection().execute(
        update(SimilarityRun)
        .where(
            col(SimilarityRun.id) == run.id,
            col(SimilarityRun.writer) == token,
            col(SimilarityRun.state).not_in(TERMINAL),
        )
        .values(**values)
    )
    if changed.rowcount == 1 and state in TERMINAL:
        assert run.id is not None
        # Outcomes were counted into ``counters`` by the caller already.
        pairs.discard(session, run.id)
    session.commit()
    return changed.rowcount == 1


def source_query(session: Session, run: SimilarityRun, actor: User):
    """A cutoff and stable id cursor exclude new arrivals until the next run."""
    scope, ids = _stored_scope(run)
    query = (
        select(File)
        .join(Model, col(Model.id) == File.model_id)
        .where(
            *live_source_predicates(),
            File.uploaded_at <= run.cutoff,
            col(File.file_type).in_(
                (
                    FileType.STL,
                    FileType.OBJ,
                    FileType.GLB,
                    FileType.PLY,
                    FileType.GLTF,
                    FileType.THREE_DM,
                    FileType.FBX,
                    FileType.THREE_MF,
                    FileType.STEP,
                )
            ),
            editable_models(session, actor),
        )
    )
    if scope == "models":
        query = query.where(col(Model.id).in_(ids))
    elif scope == "sources":
        query = query.where(col(File.external_library_id).in_(ids))
    elif scope == "collections":
        paths = session.exec(
            select(Collection.path).where(col(Collection.id).in_(ids), live(Collection))
        ).all()
        if len(paths) != len(ids):
            raise OperationError(
                "similarity_scope_unavailable", kind=ErrorKind.NOT_FOUND
            )
        clauses = []
        for path in paths:
            escaped = path.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clauses.extend(
                (
                    col(Collection.path) == path,
                    col(Collection.path).like(escaped + "/%", escape="\\"),
                )
            )
        query = query.join(Collection, col(Collection.id) == Model.collection_id).where(
            or_(*clauses)
        )
    return query.order_by(col(File.id))


def system_actor(session: Session) -> User | None:
    """The account a run no user asked for runs as: the first active admin.

    Scheduled and derivative-triggered runs have no requesting user. Running
    them as an administrator lets them see the whole library; what each
    viewer sees of the resulting candidates is still filtered by their own
    permissions when they read them.
    """
    return session.exec(
        select(User)
        .where(col(User.is_superuser).is_(True), col(User.is_active).is_(True))
        .order_by(col(User.id))
        .limit(1)
    ).first()


def schedule_due(session: Session) -> SimilarityRun | None:
    """Opt-in local cadence; the durable active-scope constraint deduplicates it."""
    from app.core.time import ensure_utc

    config = read_settings(session)
    if not config.enabled or config.schedule_hours == 0:
        return None
    latest = session.exec(
        select(SimilarityRun.created_at)
        .where(SimilarityRun.trigger == "schedule")
        .order_by(col(SimilarityRun.created_at).desc())
        .limit(1)
    ).first()
    if latest is not None and utcnow() < ensure_utc(latest) + timedelta(
        hours=config.schedule_hours
    ):
        return None
    actor = system_actor(session)
    if actor is None:
        return None
    try:
        return start(session, actor, trigger="schedule")
    except OperationError as exc:
        if exc.code == "similarity_run_active":
            return None
        raise
