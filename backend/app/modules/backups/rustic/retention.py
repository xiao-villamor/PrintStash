"""Reviewed removal of old scheduled snapshots, and the separate return of their space.

Nothing here runs on its own. An administrator reviews a preview and confirms each
removal, which acts only while every fact the preview showed still holds.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    StringConstraints,
    ValidationError,
)
from sqlmodel import Session, col, or_, select

from app.core.secrets import secret_digest
from app.core.time import ensure_utc, utcnow
from app.db.models.rustic import (
    RepositoryState,
    RusticRepository,
    RusticSnapshot,
    RusticTask,
    SnapshotAction,
    SnapshotState,
)
from app.db.session import get_session_factory
from app.modules.backups.backup.recovery import restore_journal_pending
from app.runtime.maintenance import exclusive_backup_operation, restore_in_progress
from app.schemas.snapshots import RetentionRequest

from . import bindings, catalog, commands, exports, recovery, tasks
from .cli import Repository, Rustic, RusticError, Snapshot, Storage

REVIEW_LIFETIME = timedelta(minutes=15)
PRUNE_DELAY = timedelta(hours=24)

_SIGNATURE_LABEL = "printstash.snapshot-retention.v1:"


class Refusal(StrEnum):
    """Why nothing was changed. No repository command that writes has run."""

    REQUEST_INVALID = "rustic_retention_request_invalid"
    NOT_OWNER = "rustic_retention_not_owner"
    BUSY = "rustic_retention_busy"
    RESTORE_PENDING = "rustic_retention_restore_pending"
    INVENTORY_INCOMPLETE = "rustic_retention_inventory_incomplete"
    UNVERIFIED = "rustic_retention_unverified"
    TOKEN_INVALID = "rustic_retention_token_invalid"
    TOKEN_EXPIRED = "rustic_retention_token_expired"
    STALE = "rustic_retention_stale"
    NOTHING_TO_REMOVE = "rustic_retention_nothing_to_remove"
    PRUNE_NOT_READY = "rustic_retention_prune_not_ready"


UNCONFIRMED = "rustic_retention_unconfirmed"


class PruneStatus(StrEnum):
    """Whether a prune can be reviewed now, and otherwise what it waits for."""

    READY = "ready"
    WAITING = "waiting"
    NOTHING_REMOVED = "nothing_removed"
    CHECK_REQUIRED = "check_required"


class _Review(BaseModel):
    """The signed content of a preview token."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1] = 1
    repository_id: str
    action: Literal[SnapshotAction.FORGET, SnapshotAction.PRUNE]
    expires_at: AwareDatetime
    plan: Annotated[str, StringConstraints(pattern=r"\A[0-9a-f]{64}\z")]


class _Receipt(BaseModel):
    """What a finished forget or prune proves through the result in its task."""

    model_config = ConfigDict(frozen=True, strict=True)

    removed: int
    completed_at: AwareDatetime


@dataclass(frozen=True)
class _Publication:
    """What this installation recorded when it published one snapshot."""

    run_id: str
    manifest_sha256: str
    scheduled: bool
    source_snapshot_id: str | None

    def describes(self, snapshot: Snapshot, entry: RusticSnapshot) -> bool:
        own_original = {None, snapshot.id}
        expected_original = (
            own_original
            if self.source_snapshot_id is None
            else {self.source_snapshot_id}
        )
        return (
            snapshot.error_count == 0
            and snapshot.original in expected_original
            and sorted(snapshot.tags)
            == sorted(
                catalog.tags(
                    self.run_id, self.manifest_sha256, scheduled=self.scheduled
                )
            )
            and entry.backup_id == self.run_id
            and entry.manifest_sha256 == self.manifest_sha256
            and entry.scheduled == self.scheduled
            and entry.created_at == snapshot.time
        )


@dataclass(frozen=True)
class _Point:
    """One listed snapshot whose publication by this installation is proven."""

    id: str
    created_at: datetime
    manifest_sha256: str
    scheduled: bool
    verified: bool


@dataclass(frozen=True)
class _Records:
    """Everything the database knows that decides a removal, read at one moment."""

    entries: dict[str, RusticSnapshot]
    publications: dict[str, _Publication]
    awaited_sources: frozenset[str]
    export_ids: tuple[str, ...]
    maintenance: _Maintenance


@dataclass(frozen=True)
class _Maintenance:
    """When the last forget or prune that may have written is known to have ended."""

    latest_id: str | None
    ended_at: datetime | None
    has_forgotten: bool

    @property
    def prune_ready_at(self) -> datetime | None:
        return None if self.ended_at is None else self.ended_at + PRUNE_DELAY

    def prune_status(self, now: datetime) -> PruneStatus:
        if not self.has_forgotten:
            return PruneStatus.NOTHING_REMOVED
        if self.prune_ready_at is None:
            return PruneStatus.CHECK_REQUIRED
        if now < self.prune_ready_at:
            return PruneStatus.WAITING
        return PruneStatus.READY


@dataclass(frozen=True)
class _Plan:
    candidates: tuple[_Point, ...]
    survivor: _Point
    listed_ids: frozenset[str]
    prune_status: PruneStatus
    prune_ready_at: datetime | None
    digest: str

    @property
    def candidate_ids(self) -> tuple[str, ...]:
        return tuple(point.id for point in self.candidates)

    def prune_digest(self, storage: Storage) -> str:
        return _digest({"plan": self.digest, "storage": storage.fingerprint})


@exclusive_backup_operation
def execute(
    cli: Rustic, repo: Repository, row: RusticRepository, task: RusticTask
) -> dict[str, object]:
    """Preview a removal, or perform exactly the one an administrator reviewed."""
    request = _request(task)

    def survey() -> _Plan:
        return _survey(cli, repo, row, task, request)

    if task.action is SnapshotAction.PREVIEW:
        return _preview(cli, repo, row, survey())
    review = _open_review(request, row, task.action)
    if task.action is SnapshotAction.FORGET:
        return _forget(cli, repo, review, survey)
    return _prune(cli, repo, review, survey)


def _request(task: RusticTask) -> RetentionRequest:
    if task.retention_json is None:
        raise RusticError(Refusal.REQUEST_INVALID.value)
    try:
        request = RetentionRequest.model_validate_json(task.retention_json)
    except ValidationError as exc:
        raise RusticError(Refusal.REQUEST_INVALID.value) from exc
    if request.action != task.action.value or request.revision != task.revision:
        raise RusticError(Refusal.REQUEST_INVALID.value)
    return request


def _preview(
    cli: Rustic, repo: Repository, row: RusticRepository, plan: _Plan
) -> dict[str, object]:
    _require_readable(cli, repo, plan.survivor)
    storage = _prunable_storage(cli, repo, plan)
    if storage is not None:
        cli.rehearse_prune(repo)
    expires_at = (utcnow() + REVIEW_LIFETIME).replace(microsecond=0)
    return {
        "expires_at": _instant(expires_at),
        "protected_count": len(plan.listed_ids) - len(plan.candidates),
        "forget": {
            "token": _sign(
                _Review(
                    repository_id=row.id,
                    action=SnapshotAction.FORGET,
                    expires_at=expires_at,
                    plan=plan.digest,
                )
            ),
            "candidates": [
                {"snapshot_id": point.id, "created_at": _instant(point.created_at)}
                for point in plan.candidates
            ],
        },
        "prune": (
            _pending_prune(plan)
            if storage is None
            else {
                "status": PruneStatus.READY.value,
                "token": _sign(
                    _Review(
                        repository_id=row.id,
                        action=SnapshotAction.PRUNE,
                        expires_at=expires_at,
                        plan=plan.prune_digest(storage),
                    )
                ),
                "stored_packs": storage.stored_packs,
                "stored_bytes": storage.stored_bytes,
                "marked_packs": storage.marked_packs,
                "marked_bytes": storage.marked_bytes,
            }
        ),
    }


def _prunable_storage(cli: Rustic, repo: Repository, plan: _Plan) -> Storage | None:
    if plan.prune_status is not PruneStatus.READY:
        return None
    return cli.storage(repo)


def _pending_prune(plan: _Plan) -> dict[str, object]:
    pending: dict[str, object] = {"status": plan.prune_status.value}
    if plan.prune_status is PruneStatus.WAITING and plan.prune_ready_at is not None:
        pending["ready_at"] = _instant(plan.prune_ready_at)
    return pending


def _forget(
    cli: Rustic, repo: Repository, review: _Review, survey: Callable[[], _Plan]
) -> dict[str, object]:
    plan = survey()
    _require_reviewed(plan.digest, review)
    if not plan.candidates:
        raise RusticError(Refusal.NOTHING_TO_REMOVE.value)
    cli.check(repo, plan.survivor.id)
    _require_readable(cli, repo, plan.survivor)
    _require_reviewed(survey().digest, review)
    cli.forget(repo, plan.candidate_ids)
    _require_listed(cli, repo, plan.listed_ids - set(plan.candidate_ids))
    return _receipt(removed=len(plan.candidates))


def _prune(
    cli: Rustic, repo: Repository, review: _Review, survey: Callable[[], _Plan]
) -> dict[str, object]:
    def reviewed() -> _Plan:
        plan = survey()
        storage = _prunable_storage(cli, repo, plan)
        if storage is None:
            raise RusticError(Refusal.PRUNE_NOT_READY.value)
        _require_reviewed(plan.prune_digest(storage), review)
        return plan

    plan = reviewed()
    cli.check(repo)
    _require_readable(cli, repo, plan.survivor)
    reviewed()
    cli.prune(repo)
    _require_listed(cli, repo, plan.listed_ids)
    cli.check(repo, plan.survivor.id)
    left = cli.storage(repo)
    return _receipt(removed=0) | {
        "marked_packs": left.marked_packs,
        "marked_bytes": left.marked_bytes,
    }


def _require_reviewed(digest: str, review: _Review) -> None:
    if not hmac.compare_digest(digest, review.plan):
        raise RusticError(Refusal.STALE.value)


def _require_readable(cli: Rustic, repo: Repository, survivor: _Point) -> None:
    recovery.inspect_manifest(cli.manifest(repo, survivor.id), survivor.manifest_sha256)


def _require_listed(cli: Rustic, repo: Repository, expected: frozenset[str]) -> None:
    if {snapshot.id for snapshot in cli.snapshots(repo)} != expected:
        raise RusticError(UNCONFIRMED)


def _receipt(*, removed: int) -> dict[str, object]:
    return {"removed": removed, "completed_at": _instant(utcnow())}


def _instant(moment: datetime) -> str:
    return ensure_utc(moment).isoformat()


def _sign(review: _Review) -> str:
    content = base64.urlsafe_b64encode(review.model_dump_json().encode()).decode()
    return f"{content}.{secret_digest(_SIGNATURE_LABEL + content)}"


def _open_review(
    request: RetentionRequest, row: RusticRepository, action: SnapshotAction
) -> _Review:
    if request.token is None or request.confirmed is not True:
        raise RusticError(Refusal.REQUEST_INVALID.value)
    content, _, signature = request.token.partition(".")
    if not hmac.compare_digest(
        secret_digest(_SIGNATURE_LABEL + content).encode(), signature.encode()
    ):
        raise RusticError(Refusal.TOKEN_INVALID.value)
    try:
        review = _Review.model_validate_json(base64.urlsafe_b64decode(content))
    except (binascii.Error, ValidationError) as exc:
        raise RusticError(Refusal.TOKEN_INVALID.value) from exc
    if review.repository_id != row.id or review.action is not action:
        raise RusticError(Refusal.TOKEN_INVALID.value)
    if not timedelta(0) < review.expires_at - utcnow() <= REVIEW_LIFETIME:
        raise RusticError(Refusal.TOKEN_EXPIRED.value)
    return review


def _survey(
    cli: Rustic,
    repo: Repository,
    row: RusticRepository,
    task: RusticTask,
    request: RetentionRequest,
) -> _Plan:
    """Decide the whole removal again from the repository and the database."""
    if restore_in_progress() or restore_journal_pending():
        raise RusticError(Refusal.RESTORE_PENDING.value)
    if cli.identity(repo) != row.rustic_id:
        raise RusticError("rustic_repository_changed")
    listed = {snapshot.id: snapshot for snapshot in _listing(cli, repo)}
    with get_session_factory().scoped_session() as session:
        _require_current(session, repo, row, task)
        records = _records(session, row, task)
    if not records.entries.keys() <= listed.keys():
        raise RusticError(Refusal.INVENTORY_INCOMPLETE.value)

    points = [
        _Point(
            id=snapshot.id,
            created_at=snapshot.time,
            manifest_sha256=publication.manifest_sha256,
            scheduled=publication.scheduled,
            verified=entry.verified_at is not None,
        )
        for snapshot in listed.values()
        if (entry := records.entries.get(snapshot.id)) is not None
        and (publication := records.publications.get(snapshot.id)) is not None
        and publication.describes(snapshot, entry)
    ]
    points.sort(key=lambda point: (point.created_at, point.id), reverse=True)
    protected = (
        records.awaited_sources
        | _leased_snapshots(records.export_ids)
        | _kept_by_policy(points, request)
    )
    candidates = tuple(
        point for point in points if point.scheduled and point.id not in protected
    )
    removed = {point.id for point in candidates}
    survivor = next(
        (point for point in points if point.verified and point.id not in removed), None
    )
    if survivor is None:
        raise RusticError(Refusal.UNVERIFIED.value)
    return _Plan(
        candidates=candidates,
        survivor=survivor,
        listed_ids=frozenset(listed),
        prune_status=records.maintenance.prune_status(utcnow()),
        prune_ready_at=records.maintenance.prune_ready_at,
        digest=_digest(
            {
                "repository": [row.id, row.rustic_id, row.target, row.revision],
                "policy": [request.daily, request.weekly, request.monthly],
                "listed": sorted(listed),
                "owned": [point.id for point in points],
                "candidates": [point.id for point in candidates],
                "survivor": survivor.id,
                "maintenance": records.maintenance.latest_id,
            }
        ),
    )


def _digest(facts: dict[str, object]) -> str:
    content = json.dumps(facts, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(content.encode()).hexdigest()


def _listing(cli: Rustic, repo: Repository) -> list[Snapshot]:
    snapshots = cli.snapshots(repo)
    if len({snapshot.id for snapshot in snapshots}) != len(snapshots):
        raise RusticError("rustic_ambiguous_snapshot")
    return snapshots


def _kept_by_policy(
    points: Sequence[_Point], request: RetentionRequest
) -> frozenset[str]:
    """The newest scheduled snapshot of each recent day, ISO week and month."""
    scheduled = [point for point in points if point.scheduled]
    return frozenset(
        [
            *_newest_of_each(
                scheduled, request.daily, lambda moment: moment.timetuple()[:3]
            ),
            *_newest_of_each(
                scheduled, request.weekly, lambda moment: moment.isocalendar()[:2]
            ),
            *_newest_of_each(
                scheduled, request.monthly, lambda moment: (moment.year, moment.month)
            ),
        ]
    )


def _newest_of_each(
    newest_first: Iterable[_Point],
    limit: int,
    period: Callable[[datetime], tuple[int, ...]],
) -> list[str]:
    kept: dict[tuple[int, ...], str] = {}
    for point in newest_first:
        kept.setdefault(period(point.created_at), point.id)
        if len(kept) == limit:
            break
    return list(kept.values())


def _leased_snapshots(export_ids: Iterable[str]) -> frozenset[str]:
    now = utcnow()
    leased = set()
    for export_id in export_ids:
        try:
            export = exports.load(export_id)
        except RusticError as exc:
            if exc.code != "rustic_export_not_found":
                raise
            continue
        if not export.expired(now) or export.downloading(now):
            leased.add(export.snapshot_id)
    return frozenset(leased)


def _require_current(
    session: Session, repo: Repository, row: RusticRepository, task: RusticTask
) -> None:
    current = session.get(RusticRepository, row.id)
    if (
        current is None
        or task.repository_id != row.id
        or current.rustic_id != row.rustic_id
        or not current.revision == row.revision == task.revision
        or not current.target == row.target == task.target == bindings.target(repo)
    ):
        raise RusticError("rustic_repository_changed")
    if current.state is not RepositoryState.READY:
        raise RusticError("rustic_repository_not_ready")
    if not current.enabled:
        raise RusticError("rustic_read_only")
    initialized = session.exec(
        select(RusticTask.id)
        .where(
            RusticTask.repository_id == row.id,
            RusticTask.target == row.target,
            RusticTask.action == SnapshotAction.INITIALIZE,
            RusticTask.state == SnapshotState.COMPLETED,
        )
        .limit(1)
    ).first()
    if initialized is None:
        raise RusticError(Refusal.NOT_OWNER.value)
    pending = session.exec(
        select(RusticTask.id)
        .where(
            or_(RusticTask.repository_id == row.id, RusticTask.source_id == row.id),
            col(RusticTask.state).in_(tasks.ACTIVE),
            RusticTask.id != task.id,
        )
        .limit(1)
    ).first()
    if pending is not None:
        raise RusticError(Refusal.BUSY.value)


def _records(session: Session, row: RusticRepository, task: RusticTask) -> _Records:
    entries = session.exec(
        select(RusticSnapshot).where(RusticSnapshot.repository_id == row.id)
    ).all()
    export_ids = session.exec(
        select(RusticTask.export_id).where(
            RusticTask.repository_id == row.id, col(RusticTask.export_id).is_not(None)
        )
    ).all()
    return _Records(
        entries={entry.snapshot_id: entry for entry in entries},
        publications=_publications(session, row),
        awaited_sources=_awaited_sources(session, row),
        export_ids=tuple(key for key in export_ids if key is not None),
        maintenance=_maintenance(session, row, task),
    )


def _publications(session: Session, row: RusticRepository) -> dict[str, _Publication]:
    """Prove who published each snapshot; two records of one snapshot prove nothing.

    A copy is proven through the run that created its source, because an initialized
    or retried replica records a run of its own.
    """
    created = _created(session, row.id, row.target)
    if row.primary_id is None:
        return created
    origins = _created(session, row.primary_id, None)
    copies = session.exec(
        select(
            RusticTask.snapshot_id,
            RusticTask.source_snapshot_id,
            RusticTask.manifest_sha256,
            RusticTask.scheduled,
        ).where(
            RusticTask.repository_id == row.id,
            RusticTask.target == row.target,
            RusticTask.state == SnapshotState.COMPLETED,
            RusticTask.source_id == row.primary_id,
            col(RusticTask.action).in_(
                (SnapshotAction.COPY, SnapshotAction.INITIALIZE)
            ),
        )
    )
    return _unambiguous(
        (
            snapshot_id,
            _Publication(origin.run_id, digest, scheduled, source_snapshot_id),
        )
        for snapshot_id, source_snapshot_id, digest, scheduled in copies
        if source_snapshot_id is not None
        and digest is not None
        and (origin := origins.get(source_snapshot_id)) is not None
        and origin.manifest_sha256 == digest
        and origin.scheduled == scheduled
    )


def _created(
    session: Session, repository_id: str, target: str | None
) -> dict[str, _Publication]:
    statement = select(
        RusticTask.snapshot_id,
        RusticTask.run_id,
        RusticTask.manifest_sha256,
        RusticTask.scheduled,
    ).where(
        RusticTask.repository_id == repository_id,
        RusticTask.state == SnapshotState.COMPLETED,
        RusticTask.action == SnapshotAction.CREATE,
    )
    if target is not None:
        statement = statement.where(RusticTask.target == target)
    return _unambiguous(
        (snapshot_id, _Publication(run_id, digest, scheduled, None))
        for snapshot_id, run_id, digest, scheduled in session.exec(statement)
        if digest is not None
    )


def _unambiguous(
    records: Iterable[tuple[str | None, _Publication]],
) -> dict[str, _Publication]:
    proven: dict[str, _Publication] = {}
    repeated: set[str] = set()
    for snapshot_id, publication in records:
        if snapshot_id is None:
            continue
        if snapshot_id in proven:
            repeated.add(snapshot_id)
        proven[snapshot_id] = publication
    return {key: value for key, value in proven.items() if key not in repeated}


def _awaited_sources(session: Session, row: RusticRepository) -> frozenset[str]:
    """Snapshots that a replica can still ask for, because its last copy failed."""
    replicas = session.exec(
        select(RusticRepository.id).where(RusticRepository.primary_id == row.id)
    ).all()
    awaited = set()
    for replica_id in replicas:
        last = commands.latest_copy(session, replica_id, row.id)
        if last and last.state != SnapshotState.COMPLETED and last.source_snapshot_id:
            awaited.add(last.source_snapshot_id)
    return frozenset(awaited)


def _maintenance(
    session: Session, row: RusticRepository, task: RusticTask
) -> _Maintenance:
    """Find the last removal that may have written, and evidence that it ended.

    A run without a receipt of its own has no known end. Only a complete check that
    was requested later supplies one, since no request is accepted during a run.
    """
    recorded = (
        RusticTask.repository_id == row.id,
        RusticTask.target == row.target,
        RusticTask.id != task.id,
    )
    latest = session.exec(
        select(
            RusticTask.id,
            RusticTask.state,
            RusticTask.created_at,
            RusticTask.retention_json,
        )
        .where(
            *recorded,
            col(RusticTask.action).in_((SnapshotAction.FORGET, SnapshotAction.PRUNE)),
            or_(
                col(RusticTask.error_code).is_(None),
                col(RusticTask.error_code).not_in(tuple(Refusal)),
            ),
        )
        .order_by(col(RusticTask.created_at).desc(), col(RusticTask.id).desc())
        .limit(1)
    ).first()
    if latest is None:
        return _Maintenance(latest_id=None, ended_at=None, has_forgotten=False)
    task_id, state, created_at, result = latest
    ended_at = _completion(result) if state is SnapshotState.COMPLETED else None
    if ended_at is None:
        checked_at = session.exec(
            select(RusticTask.created_at)
            .where(
                *recorded,
                RusticTask.action == SnapshotAction.CHECK,
                RusticTask.state == SnapshotState.COMPLETED,
                col(RusticTask.created_at) > created_at,
            )
            .order_by(col(RusticTask.created_at))
            .limit(1)
        ).first()
        ended_at = None if checked_at is None else ensure_utc(checked_at)
    forgotten = session.exec(
        select(RusticTask.id)
        .where(
            *recorded,
            RusticTask.action == SnapshotAction.FORGET,
            RusticTask.state == SnapshotState.COMPLETED,
        )
        .limit(1)
    ).first()
    return _Maintenance(task_id, ended_at, forgotten is not None)


def _completion(result: str | None) -> datetime | None:
    if result is None:
        return None
    try:
        receipt = _Receipt.model_validate_json(result)
    except ValidationError:
        return None
    return receipt.completed_at
