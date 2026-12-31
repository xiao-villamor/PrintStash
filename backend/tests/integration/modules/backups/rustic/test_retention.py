"""Retention removes only what an administrator reviewed and this vault published.

A wrong answer here deletes recovery points, so every doubt has to end in a refusal
that leaves the repository as it was.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from app.core.config import _overlay
from app.db.models.rustic import (
    RepositoryState,
    RusticRepository,
    RusticSnapshot,
    RusticTask,
    SnapshotAction,
    SnapshotState,
)
from app.modules.backups.backup import members
from app.modules.backups.rustic import bindings, catalog, exports, retention
from app.modules.backups.rustic.cli import Repository, RusticError, Snapshot, Storage
from tests.factories.credentials import build_rustic_repository

NOW = datetime(2026, 6, 15, 12, tzinfo=UTC)
OLD = datetime(2026, 5, 1, 2)
RECENT = datetime(2026, 6, 14, 2)
LATEST = datetime(2026, 6, 15, 2)
NEWEST_ONLY = (1, 1, 1)
RUSTIC_ID = "e" * 64
FOREIGN_ID = "f" * 64
UNUSED = Storage(
    stored_packs=9,
    stored_bytes=9_000,
    marked_packs=0,
    marked_bytes=0,
    fingerprint="1" * 64,
)
MARKED = replace(UNUSED, marked_packs=3, marked_bytes=3_000, fingerprint="2" * 64)


class Clock:
    now = NOW

    def __call__(self) -> datetime:
        return self.now


@dataclass
class FakeRustic:
    """One repository held in memory, with the faults a test asks for."""

    content: bytes
    listed: dict[str, Snapshot] = field(default_factory=dict)
    rustic_id: str = RUSTIC_ID
    stored: Storage = UNUSED
    prunes: int = 0
    checks: list[str | None] = field(default_factory=list)
    on_check: Callable[[], None] = lambda: None
    on_forget: Callable[[], None] = lambda: None
    on_prune: Callable[[], None] = lambda: None
    on_rehearsal: Callable[[], None] = lambda: None

    def identity(self, repo: Repository) -> str:
        return self.rustic_id

    def snapshots(self, repo: Repository) -> list[Snapshot]:
        return list(self.listed.values())

    def manifest(self, repo: Repository, snapshot_id: str) -> bytes:
        return self.content

    def check(self, repo: Repository, snapshot_id: str | None = None) -> None:
        self.checks.append(snapshot_id)
        self.on_check()

    def forget(self, repo: Repository, snapshot_ids: tuple[str, ...]) -> None:
        self.on_forget()
        for snapshot_id in snapshot_ids:
            del self.listed[snapshot_id]

    def storage(self, repo: Repository) -> Storage:
        return self.stored

    def rehearse_prune(self, repo: Repository) -> None:
        self.on_rehearsal()

    def prune(self, repo: Repository) -> None:
        self.on_prune()
        self.prunes += 1


@dataclass
class Workshop:
    """A vault with one enrolled repository, recording work as its Jobs do."""

    session: Session
    clock: Clock
    cli: FakeRustic
    repo: Repository
    row: RusticRepository

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.cli.content).hexdigest()

    def task(
        self,
        action: SnapshotAction,
        state: SnapshotState = SnapshotState.COMPLETED,
        *,
        ago: timedelta = timedelta(0),
        **values: object,
    ) -> RusticTask:
        key = uuid4().hex
        defaults: dict[str, object] = {
            "id": key,
            "run_id": key,
            "repository_id": self.row.id,
            "target": self.row.target,
            "revision": self.row.revision,
            "created_at": self.clock.now - ago,
        }
        task = RusticTask(action=action, state=state, **(defaults | values))
        self.session.add(task)
        self.session.commit()
        self.session.refresh(task)
        return task

    def list(self, taken: datetime, task: RusticTask, **changes: object) -> Snapshot:
        """Add the snapshot that ``task`` published, and its catalogue row."""
        assert task.snapshot_id is not None and task.manifest_sha256 is not None
        snapshot = replace(
            Snapshot(
                id=task.snapshot_id,
                time=taken,
                tags=catalog.tags(
                    task.run_id, task.manifest_sha256, scheduled=task.scheduled
                ),
                original=task.snapshot_id,
                size_bytes=10,
                added_bytes=1,
                error_count=0,
            ),
            **changes,
        )
        self.cli.listed[snapshot.id] = snapshot
        for entry in catalog.inventory(self.row.id, [snapshot]):
            self.session.add(entry)
        self.session.commit()
        return snapshot

    def publish(
        self,
        taken: datetime,
        *,
        scheduled: bool = True,
        verified: bool = False,
        **changes: object,
    ) -> str:
        number = len(self.session.exec(select(RusticTask.id)).all())
        task = self.task(
            SnapshotAction.CREATE,
            ago=timedelta(days=90),
            snapshot_id=f"{number:064x}",
            manifest_sha256=self.digest,
            scheduled=scheduled,
        )
        snapshot = self.list(taken, task, **changes)
        if verified:
            self.verify(snapshot.id)
        return snapshot.id

    def verify(self, snapshot_id: str) -> None:
        self.entry(snapshot_id).verified_at = self.clock.now
        self.session.commit()

    def entry(self, snapshot_id: str) -> RusticSnapshot:
        return self.session.exec(
            select(RusticSnapshot).where(RusticSnapshot.snapshot_id == snapshot_id)
        ).one()

    def created(self, snapshot_id: str) -> RusticTask:
        return self.session.exec(
            select(RusticTask).where(RusticTask.snapshot_id == snapshot_id)
        ).one()

    def set(self, record: RusticRepository | RusticSnapshot | RusticTask, **values):
        for name, value in values.items():
            setattr(record, name, value)
        self.session.commit()

    def run(
        self,
        action: SnapshotAction,
        /,
        *,
        keep: tuple[int, int, int] = NEWEST_ONLY,
        token: str | None = None,
        **changes: object,
    ) -> dict:
        """Run one request to its end, leaving the task its Job would leave."""
        daily, weekly, monthly = keep
        request = {
            "revision": self.row.revision,
            "action": action.value,
            "daily": daily,
            "weekly": weekly,
            "monthly": monthly,
            "token": token,
            "confirmed": None if action is SnapshotAction.PREVIEW else True,
        } | changes
        task = self.task(
            action, SnapshotState.PUBLISHING, retention_json=json.dumps(request)
        )
        try:
            result = retention.execute(self.cli, self.repo, self.row, task)
        except RusticError as error:
            self.set(task, state=SnapshotState.FAILED, error_code=error.code)
            raise
        self.set(task, state=SnapshotState.COMPLETED, retention_json=json.dumps(result))
        for entry in self.session.exec(select(RusticSnapshot)).all():
            if entry.snapshot_id not in self.cli.listed:
                self.session.delete(entry)
        self.session.commit()
        return result

    def preview(self, keep: tuple[int, int, int] = NEWEST_ONLY) -> dict:
        return self.run(SnapshotAction.PREVIEW, keep=keep)

    def token(self, action: SnapshotAction) -> str:
        return self.preview()[action.value]["token"]

    def candidates(self, keep: tuple[int, int, int] = NEWEST_ONLY) -> set[str]:
        removal = self.preview(keep)["forget"]
        return {item["snapshot_id"] for item in removal["candidates"]}

    def refusal(self, action: SnapshotAction, /, **values: object) -> str:
        with pytest.raises(RusticError) as refused:
            self.run(action, **values)
        return refused.value.code

    def finished(self, action: SnapshotAction, ago: timedelta) -> RusticTask:
        ended = (self.clock.now - ago).isoformat()
        return self.task(
            action,
            ago=ago,
            retention_json=json.dumps({"removed": 0, "completed_at": ended}),
        )


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(retention, "utcnow", clock)
    monkeypatch.setattr(exports, "utcnow", clock)
    return clock


@pytest.fixture
def workshop(db_session: Session, clock: Clock, tmp_path: Path) -> Workshop:
    _overlay["backup_dir"] = tmp_path / "backups"
    _overlay["backup_dir"].mkdir()
    database = tmp_path / "db.sqlite3"
    database.write_bytes(b"database")
    manifest = members.compose_manifest(
        created_at=OLD, database=database, entries=[], ledger=None
    )
    repo = Repository(str(tmp_path / "repository"), "repository-password", {})
    row = build_rustic_repository(
        db_session, rustic_id=RUSTIC_ID, target=bindings.target(repo)
    )
    vault = Workshop(db_session, clock, FakeRustic(manifest.content), repo, row)
    vault.task(SnapshotAction.INITIALIZE, ago=timedelta(days=100))
    return vault


@pytest.fixture
def old(workshop: Workshop) -> str:
    """The one removable snapshot of a repository that also has a verified newer one."""
    snapshot_id = workshop.publish(OLD)
    workshop.publish(LATEST, verified=True)
    return snapshot_id


@pytest.fixture
def replica(workshop: Workshop) -> Workshop:
    """The same vault seen from a second repository that copies the first."""
    location = str(Path(workshop.repo.location).with_name("replica"))
    repo = Repository(location, "replica-password", {})
    row = build_rustic_repository(
        workshop.session,
        rustic_id=FOREIGN_ID,
        target=bindings.target(repo),
        primary_id=workshop.row.id,
    )
    return Workshop(
        workshop.session,
        workshop.clock,
        FakeRustic(workshop.cli.content, rustic_id=FOREIGN_ID),
        repo,
        row,
    )


def copy_of(
    replica: Workshop, source: RusticTask, taken: datetime, action: SnapshotAction
) -> str:
    """Publish a copy under a run of its own, as enrolment and retries do."""
    task = replica.task(
        action,
        source_id=source.repository_id,
        source_snapshot_id=source.snapshot_id,
        snapshot_id=hashlib.sha256(source.snapshot_id.encode()).hexdigest(),
        manifest_sha256=source.manifest_sha256,
        scheduled=source.scheduled,
    )
    replica.list(
        taken,
        task,
        tags=catalog.tags(
            source.run_id, source.manifest_sha256, scheduled=source.scheduled
        ),
        original=source.snapshot_id,
    )
    return task.snapshot_id


def export_of(snapshot_id: str) -> str:
    with exports.workspace() as workspace:
        workspace.archive.write_bytes(b"archive")
        return workspace.publish(
            snapshot_id=snapshot_id, manifest_sha256="a" * 64, captured_at=OLD
        ).id


def raising(code: str) -> Callable[[], None]:
    def fail() -> None:
        raise RusticError(code)

    return fail


class TestPreview:
    def test_describes_the_removal(self, workshop: Workshop, old: str) -> None:
        workshop.publish(RECENT, scheduled=False)

        preview = workshop.preview()

        assert preview["forget"].pop("token")
        assert preview == {
            "expires_at": "2026-06-15T12:15:00+00:00",
            "protected_count": 2,
            "forget": {
                "candidates": [
                    {"snapshot_id": old, "created_at": "2026-05-01T02:00:00+00:00"}
                ],
            },
            "prune": {"status": "nothing_removed"},
        }

    def test_describes_the_storage_a_prune_can_act_on(
        self, workshop: Workshop, old: str
    ) -> None:
        workshop.finished(SnapshotAction.FORGET, timedelta(days=2))
        workshop.cli.stored = MARKED

        prune = workshop.preview()["prune"]

        assert prune.pop("token")
        assert prune == {
            "status": "ready",
            "stored_packs": 9,
            "stored_bytes": 9_000,
            "marked_packs": 3,
            "marked_bytes": 3_000,
        }

    def test_offers_no_prune_that_rustic_cannot_carry_out(
        self, workshop: Workshop, old: str
    ) -> None:
        workshop.finished(SnapshotAction.FORGET, timedelta(days=2))
        workshop.cli.on_rehearsal = raising("rustic_prune_preview_failed")

        code = workshop.refusal(SnapshotAction.PREVIEW)

        assert code == "rustic_prune_preview_failed"

    def test_removes_nothing(self, workshop: Workshop, old: str) -> None:
        before = dict(workshop.cli.listed)

        workshop.preview()

        assert workshop.cli.listed == before

    @pytest.mark.parametrize(
        ("keep", "taken", "removed"),
        [
            pytest.param(
                (2, 1, 1),
                ["2026-06-15T09", "2026-06-15T02", "2026-06-10T02", "2026-06-09T02"],
                ["2026-06-15T02", "2026-06-09T02"],
                id="newest-of-each-day-with-snapshots",
            ),
            pytest.param(
                (1, 2, 1),
                ["2027-01-04T02", "2027-01-03T02", "2026-12-28T02", "2026-12-27T02"],
                ["2026-12-28T02", "2026-12-27T02"],
                id="iso-week-across-years",
            ),
            pytest.param(
                (1, 1, 2),
                ["2026-06-01T02", "2026-05-31T02", "2026-05-01T02", "2026-04-30T02"],
                ["2026-05-01T02", "2026-04-30T02"],
                id="newest-of-each-month",
            ),
            pytest.param(
                (1, 1, 2),
                ["2026-05-20T02", "2025-05-20T02", "2024-05-20T02"],
                ["2024-05-20T02"],
                id="same-month-of-other-years",
            ),
            pytest.param(
                (3, 3, 3),
                ["2026-06-15T02", "2026-06-14T02", "2026-06-13T02"],
                [],
                id="fewer-than-the-policy",
            ),
        ],
    )
    def test_keeps_the_newest_of_each_period(
        self,
        workshop: Workshop,
        keep: tuple[int, int, int],
        taken: list[str],
        removed: list[str],
    ) -> None:
        published = {
            moment: workshop.publish(datetime.fromisoformat(moment), verified=True)
            for moment in reversed(taken)
        }

        assert workshop.candidates(keep) == {published[moment] for moment in removed}

    def test_keeps_the_greater_id_of_simultaneous_snapshots(
        self, workshop: Workshop
    ) -> None:
        lesser = workshop.publish(LATEST, verified=True)
        workshop.publish(LATEST, verified=True)

        assert workshop.candidates() == {lesser}

    def test_manual_snapshots_take_no_place_of_the_policy(
        self, workshop: Workshop
    ) -> None:
        workshop.publish(OLD, verified=True)
        workshop.publish(LATEST, scheduled=False)

        assert workshop.candidates() == set()

    @pytest.mark.parametrize(
        "changes",
        [
            pytest.param({"scheduled": False}, id="manual"),
            pytest.param({"tags": ()}, id="untagged"),
            pytest.param({"error_count": 1}, id="incomplete"),
            pytest.param({"original": FOREIGN_ID}, id="copied-from-elsewhere"),
        ],
    )
    def test_protects_a_snapshot_this_schedule_did_not_make(
        self, workshop: Workshop, changes: dict[str, object]
    ) -> None:
        workshop.publish(OLD, **changes)
        workshop.publish(LATEST, verified=True)

        assert workshop.candidates() == set()

    @pytest.mark.parametrize(
        "marker",
        [
            pytest.param("manual", id="contradictory"),
            pytest.param("keep", id="added-by-hand"),
        ],
    )
    def test_protects_a_snapshot_with_another_tag(
        self, workshop: Workshop, old: str, marker: str
    ) -> None:
        listed = workshop.cli.listed[old]
        workshop.cli.listed[old] = replace(listed, tags=(*listed.tags, marker))

        assert workshop.candidates() == set()

    @pytest.mark.parametrize(
        "changes",
        [
            pytest.param({"state": SnapshotState.FAILED}, id="failed"),
            pytest.param({"target": FOREIGN_ID}, id="another-destination"),
            pytest.param({"manifest_sha256": FOREIGN_ID}, id="another-manifest"),
            pytest.param({"run_id": "a" * 32}, id="another-run"),
            pytest.param({"scheduled": False}, id="manual-run"),
            pytest.param({"snapshot_id": FOREIGN_ID}, id="another-snapshot"),
            pytest.param({"action": SnapshotAction.VERIFY}, id="not-a-publication"),
        ],
    )
    def test_protects_a_snapshot_whose_publication_is_not_proven(
        self, workshop: Workshop, old: str, changes: dict[str, object]
    ) -> None:
        workshop.set(workshop.created(old), **changes)

        assert workshop.candidates() == set()

    def test_protects_a_snapshot_claimed_by_two_publications(
        self, workshop: Workshop, old: str
    ) -> None:
        workshop.task(
            SnapshotAction.CREATE,
            snapshot_id=old,
            manifest_sha256=workshop.digest,
            scheduled=True,
        )

        assert workshop.candidates() == set()

    @pytest.mark.parametrize(
        "changes",
        [
            pytest.param({"manifest_sha256": FOREIGN_ID}, id="manifest"),
            pytest.param({"backup_id": "a" * 32}, id="run"),
            pytest.param({"scheduled": False}, id="trigger"),
            pytest.param({"created_at": RECENT}, id="date"),
        ],
    )
    def test_protects_a_snapshot_its_catalogue_contradicts(
        self, workshop: Workshop, old: str, changes: dict[str, object]
    ) -> None:
        workshop.set(workshop.entry(old), **changes)

        assert workshop.candidates() == set()

    def test_protects_a_snapshot_missing_from_the_catalogue(
        self, workshop: Workshop, old: str
    ) -> None:
        workshop.session.delete(workshop.entry(old))
        workshop.session.commit()

        assert workshop.candidates() == set()

    @pytest.mark.parametrize(
        ("age", "leased"),
        [
            pytest.param(timedelta(hours=24, seconds=-1), True, id="valid"),
            pytest.param(timedelta(hours=24), False, id="expired"),
        ],
    )
    def test_protects_a_snapshot_while_its_export_is_valid(
        self, workshop: Workshop, old: str, age: timedelta, leased: bool
    ) -> None:
        workshop.clock.now = NOW - age
        export_id = export_of(old)
        workshop.clock.now = NOW
        workshop.task(SnapshotAction.EXPORT, export_id=export_id)

        assert (old not in workshop.candidates()) is leased

    @pytest.mark.parametrize(
        ("age", "leased"),
        [
            pytest.param(timedelta(hours=6, seconds=-1), True, id="downloading"),
            pytest.param(timedelta(hours=6), False, id="downloaded"),
        ],
    )
    def test_protects_a_snapshot_while_its_expired_export_is_downloading(
        self, workshop: Workshop, old: str, age: timedelta, leased: bool
    ) -> None:
        workshop.clock.now = NOW - timedelta(hours=25)
        export_id = export_of(old)
        workshop.clock.now = NOW - timedelta(hours=1, minutes=1)
        exports.lease_download(export_id)
        workshop.clock.now += age
        workshop.task(SnapshotAction.EXPORT, export_id=export_id)

        assert (old not in workshop.candidates()) is leased

    def test_ignores_an_export_that_is_gone(self, workshop: Workshop, old: str) -> None:
        workshop.task(SnapshotAction.EXPORT, export_id="a" * 32)

        assert workshop.candidates() == {old}

    @pytest.mark.parametrize(
        "state", [SnapshotState.FAILED, SnapshotState.CANCELLED], ids=str
    )
    def test_protects_the_source_of_a_failed_copy(
        self, workshop: Workshop, replica: Workshop, old: str, state: SnapshotState
    ) -> None:
        replica.task(
            SnapshotAction.COPY,
            state,
            source_id=workshop.row.id,
            source_snapshot_id=old,
        )

        assert workshop.candidates() == set()

    def test_cancelled_placeholder_preserves_the_previous_failed_source(
        self, workshop: Workshop, replica: Workshop, old: str
    ) -> None:
        replica.task(
            SnapshotAction.COPY,
            SnapshotState.FAILED,
            ago=timedelta(days=1),
            source_id=workshop.row.id,
            source_snapshot_id=old,
        )
        replica.task(
            SnapshotAction.COPY, SnapshotState.CANCELLED, source_id=workshop.row.id
        )
        assert workshop.candidates() == set()

    def test_releases_the_source_once_a_later_copy_completes(
        self, workshop: Workshop, replica: Workshop, old: str
    ) -> None:
        source = {"source_id": workshop.row.id, "source_snapshot_id": old}
        replica.task(
            SnapshotAction.COPY,
            SnapshotState.FAILED,
            ago=timedelta(hours=1),
            **source,
        )
        replica.task(SnapshotAction.COPY, **source)

        assert workshop.candidates() == {old}

    @pytest.mark.parametrize(
        "action", [SnapshotAction.COPY, SnapshotAction.INITIALIZE], ids=str
    )
    def test_proposes_copies_of_snapshots_created_here(
        self, workshop: Workshop, replica: Workshop, old: str, action: SnapshotAction
    ) -> None:
        replica.task(SnapshotAction.INITIALIZE)
        latest = workshop.created(workshop.publish(LATEST))
        copied = copy_of(replica, workshop.created(old), OLD, action)
        replica.verify(copy_of(replica, latest, LATEST, SnapshotAction.COPY))

        assert replica.candidates() == {copied}

    def test_protects_copies_of_snapshots_created_elsewhere(
        self, workshop: Workshop, replica: Workshop, old: str
    ) -> None:
        replica.task(SnapshotAction.INITIALIZE)
        latest = workshop.created(workshop.publish(LATEST))
        copy_of(replica, workshop.created(old), OLD, SnapshotAction.COPY)
        replica.verify(copy_of(replica, latest, LATEST, SnapshotAction.COPY))
        workshop.session.delete(workshop.created(old))
        workshop.session.commit()

        assert replica.candidates() == set()

    def test_refuses_a_repository_that_was_not_initialized_here(
        self, workshop: Workshop, old: str
    ) -> None:
        created = workshop.session.exec(
            select(RusticTask).where(RusticTask.action == SnapshotAction.INITIALIZE)
        ).one()
        workshop.set(created, action=SnapshotAction.OPEN)

        assert workshop.refusal(SnapshotAction.PREVIEW) == "rustic_retention_not_owner"

    @pytest.mark.parametrize(
        ("changes", "code"),
        [
            pytest.param({"enabled": False}, "rustic_read_only", id="paused"),
            pytest.param(
                {"state": RepositoryState.FAILED},
                "rustic_repository_not_ready",
                id="failed",
            ),
        ],
    )
    def test_refuses_a_repository_that_accepts_no_writes(
        self, workshop: Workshop, old: str, changes: dict[str, object], code: str
    ) -> None:
        workshop.set(workshop.row, **changes)

        assert workshop.refusal(SnapshotAction.PREVIEW) == code

    def test_refuses_another_repository_at_the_same_place(
        self, workshop: Workshop, old: str
    ) -> None:
        workshop.cli.rustic_id = FOREIGN_ID

        assert workshop.refusal(SnapshotAction.PREVIEW) == "rustic_repository_changed"

    def test_refuses_a_resolved_location_other_than_the_recorded_one(
        self, workshop: Workshop, old: str
    ) -> None:
        workshop.repo = Repository("/elsewhere", "repository-password", {})

        assert workshop.refusal(SnapshotAction.PREVIEW) == "rustic_repository_changed"

    @pytest.mark.parametrize(
        "state", [SnapshotState.QUEUED, SnapshotState.PUBLISHING], ids=str
    )
    def test_refuses_while_other_work_is_pending(
        self, workshop: Workshop, old: str, state: SnapshotState
    ) -> None:
        workshop.task(SnapshotAction.CREATE, state)

        assert workshop.refusal(SnapshotAction.PREVIEW) == "rustic_retention_busy"

    def test_refuses_while_a_replica_still_has_to_copy(
        self, workshop: Workshop, replica: Workshop, old: str
    ) -> None:
        replica.task(
            SnapshotAction.COPY, SnapshotState.QUEUED, source_id=workshop.row.id
        )

        assert workshop.refusal(SnapshotAction.PREVIEW) == "rustic_retention_busy"

    def test_refuses_during_an_unresolved_restore(
        self, workshop: Workshop, old: str
    ) -> None:
        journal = _overlay["backup_dir"] / ".restore-abcdef012345.journal"
        journal.write_text('{"event":"started"}\n')

        assert (
            workshop.refusal(SnapshotAction.PREVIEW)
            == "rustic_retention_restore_pending"
        )

    def test_refuses_a_listing_that_lacks_a_catalogued_snapshot(
        self, workshop: Workshop, old: str
    ) -> None:
        del workshop.cli.listed[old]

        assert (
            workshop.refusal(SnapshotAction.PREVIEW)
            == "rustic_retention_inventory_incomplete"
        )

    def test_refuses_when_only_a_removable_snapshot_is_verified(
        self, workshop: Workshop
    ) -> None:
        workshop.publish(OLD, verified=True)
        workshop.publish(LATEST)

        assert workshop.refusal(SnapshotAction.PREVIEW) == "rustic_retention_unverified"

    def test_refuses_a_survivor_with_another_manifest(
        self, workshop: Workshop, old: str
    ) -> None:
        workshop.cli.content = b"{}"

        assert workshop.refusal(SnapshotAction.PREVIEW) == "rustic_manifest_mismatch"

    @pytest.mark.parametrize(
        "changes",
        [
            pytest.param({"action": "forget"}, id="another-action"),
            pytest.param({"revision": 9}, id="another-revision"),
            pytest.param({"daily": 0}, id="below-the-minimum"),
            pytest.param({"monthly": 101}, id="above-the-maximum"),
            pytest.param({"weekly": "4"}, id="wrong-type"),
        ],
    )
    def test_refuses_a_malformed_request(
        self, workshop: Workshop, old: str, changes: dict[str, object]
    ) -> None:
        code = workshop.refusal(SnapshotAction.PREVIEW, **changes)

        assert code == "rustic_retention_request_invalid"

    def test_refuses_a_task_without_a_request(
        self, workshop: Workshop, old: str
    ) -> None:
        task = workshop.task(SnapshotAction.PREVIEW, SnapshotState.QUEUED)

        with pytest.raises(RusticError) as refused:
            retention.execute(workshop.cli, workshop.repo, workshop.row, task)

        assert refused.value.code == "rustic_retention_request_invalid"


class TestPruneReadiness:
    @pytest.mark.parametrize(
        ("ago", "status"),
        [
            pytest.param(timedelta(hours=24, seconds=-1), "waiting", id="too-soon"),
            pytest.param(timedelta(hours=24), "ready", id="elapsed"),
            pytest.param(timedelta(hours=-48), "waiting", id="clock-moved-back"),
        ],
    )
    @pytest.mark.parametrize("latest", ["forget", "prune"])
    def test_waits_after_the_last_removal(
        self, workshop: Workshop, old: str, latest: str, ago: timedelta, status: str
    ) -> None:
        workshop.finished(SnapshotAction.FORGET, max(ago, timedelta(days=3)))
        workshop.finished(SnapshotAction(latest), ago)

        assert workshop.preview()["prune"]["status"] == status

    def test_tells_when_a_prune_becomes_available(
        self, workshop: Workshop, old: str
    ) -> None:
        workshop.finished(SnapshotAction.FORGET, timedelta(hours=1))

        assert workshop.preview()["prune"] == {
            "status": "waiting",
            "ready_at": "2026-06-16T11:00:00+00:00",
        }

    def test_needs_a_completed_forget(self, workshop: Workshop, old: str) -> None:
        workshop.finished(SnapshotAction.PRUNE, timedelta(days=9))

        assert workshop.preview()["prune"] == {"status": "nothing_removed"}

    @pytest.mark.parametrize(
        ("state", "receipt"),
        [
            pytest.param(SnapshotState.FAILED, None, id="failed"),
            pytest.param(SnapshotState.CANCELLED, None, id="cancelled"),
            pytest.param(SnapshotState.COMPLETED, None, id="no-receipt"),
            pytest.param(SnapshotState.COMPLETED, '{"removed":0}', id="undated"),
        ],
    )
    @pytest.mark.parametrize(
        ("checked", "status"),
        [
            pytest.param(timedelta(days=6), "check_required", id="checked-before"),
            pytest.param(timedelta(days=4), "ready", id="checked-after"),
            pytest.param(timedelta(hours=23), "waiting", id="just-checked"),
        ],
    )
    def test_needs_a_later_check_after_an_unfinished_prune(
        self,
        workshop: Workshop,
        old: str,
        state: SnapshotState,
        receipt: str | None,
        checked: timedelta,
        status: str,
    ) -> None:
        workshop.finished(SnapshotAction.FORGET, timedelta(days=9))
        workshop.task(
            SnapshotAction.PRUNE,
            state,
            ago=timedelta(days=5),
            retention_json=receipt,
            error_code="rustic_interrupted",
        )
        workshop.task(SnapshotAction.CHECK, ago=checked)

        assert workshop.preview()["prune"]["status"] == status

    def test_ignores_a_check_that_failed(self, workshop: Workshop, old: str) -> None:
        workshop.finished(SnapshotAction.FORGET, timedelta(days=9))
        workshop.task(SnapshotAction.PRUNE, SnapshotState.FAILED, ago=timedelta(days=5))
        workshop.task(SnapshotAction.CHECK, SnapshotState.FAILED, ago=timedelta(days=4))

        assert workshop.preview()["prune"] == {"status": "check_required"}

    def test_is_not_postponed_by_a_run_that_was_refused(
        self, workshop: Workshop, old: str
    ) -> None:
        workshop.finished(SnapshotAction.FORGET, timedelta(days=9))
        workshop.task(
            SnapshotAction.PRUNE,
            SnapshotState.FAILED,
            error_code="rustic_retention_stale",
        )

        assert workshop.preview()["prune"]["status"] == "ready"


class TestForget:
    def test_removes_exactly_the_reviewed_snapshots(
        self, workshop: Workshop, old: str
    ) -> None:
        workshop.publish(RECENT, scheduled=False)
        kept = set(workshop.cli.listed) - {old}
        token = workshop.token(SnapshotAction.FORGET)

        result = workshop.run(SnapshotAction.FORGET, token=token)

        assert set(workshop.cli.listed) == kept
        assert result == {
            "removed": 1,
            "completed_at": "2026-06-15T12:00:00+00:00",
        }

    def test_does_not_prune(self, workshop: Workshop, old: str) -> None:
        workshop.run(SnapshotAction.FORGET, token=workshop.token(SnapshotAction.FORGET))

        assert workshop.cli.prunes == 0

    def test_reads_the_survivor_before_removing(
        self, workshop: Workshop, old: str
    ) -> None:
        listed_at_check: list[set[str]] = []
        workshop.cli.on_check = lambda: listed_at_check.append(set(workshop.cli.listed))
        before = set(workshop.cli.listed)

        workshop.run(SnapshotAction.FORGET, token=workshop.token(SnapshotAction.FORGET))

        assert workshop.cli.checks == [f"{2:064x}"]
        assert listed_at_check == [before]

    def test_accepts_a_preview_until_its_last_instant(
        self, workshop: Workshop, old: str
    ) -> None:
        token = workshop.token(SnapshotAction.FORGET)
        workshop.clock.now = NOW + timedelta(minutes=14, seconds=59)

        workshop.run(SnapshotAction.FORGET, token=token)

        assert old not in workshop.cli.listed

    @pytest.mark.parametrize(
        "waited",
        [
            pytest.param(timedelta(minutes=15), id="expired"),
            pytest.param(timedelta(seconds=-1), id="clock-moved-back"),
        ],
    )
    def test_refuses_a_preview_outside_its_lifetime(
        self, workshop: Workshop, old: str, waited: timedelta
    ) -> None:
        token = workshop.token(SnapshotAction.FORGET)
        workshop.clock.now = NOW + waited

        code = workshop.refusal(SnapshotAction.FORGET, token=token)

        assert code == "rustic_retention_token_expired"
        assert old in workshop.cli.listed

    @pytest.mark.parametrize(
        "forge",
        [
            pytest.param(lambda token: token.split(".")[0], id="unsigned"),
            pytest.param(lambda token: token[:-1], id="cut-signature"),
            pytest.param(lambda token: token + "é", id="not-ascii"),
            pytest.param(lambda token: "x", id="nonsense"),
            pytest.param(
                lambda token: (
                    token.split(".")[0]
                    + "."
                    + hashlib.sha256(token.split(".")[0].encode()).hexdigest()
                ),
                id="signed-without-the-key",
            ),
            pytest.param(
                lambda token: (
                    base64.urlsafe_b64encode(
                        base64.urlsafe_b64decode(token.split(".")[0]).replace(
                            b"2026", b"2036"
                        )
                    ).decode()
                    + "."
                    + token.split(".")[1]
                ),
                id="extended",
            ),
        ],
    )
    def test_refuses_a_token_it_did_not_issue(
        self, workshop: Workshop, old: str, forge: Callable[[str], str]
    ) -> None:
        token = forge(workshop.token(SnapshotAction.FORGET))

        code = workshop.refusal(SnapshotAction.FORGET, token=token)

        assert code == "rustic_retention_token_invalid"
        assert old in workshop.cli.listed

    def test_refuses_the_review_of_a_prune(self, workshop: Workshop, old: str) -> None:
        workshop.finished(SnapshotAction.FORGET, timedelta(days=2))
        token = workshop.token(SnapshotAction.PRUNE)

        code = workshop.refusal(SnapshotAction.FORGET, token=token)

        assert code == "rustic_retention_token_invalid"
        assert old in workshop.cli.listed

    def test_accepts_a_preview_after_a_prune_became_available(
        self, workshop: Workshop, old: str
    ) -> None:
        workshop.finished(SnapshotAction.FORGET, timedelta(hours=23, minutes=55))
        token = workshop.token(SnapshotAction.FORGET)
        workshop.clock.now += timedelta(minutes=10)

        workshop.run(SnapshotAction.FORGET, token=token)

        assert old not in workshop.cli.listed

    def test_refuses_the_token_of_another_repository(
        self, workshop: Workshop, replica: Workshop, old: str
    ) -> None:
        token = workshop.token(SnapshotAction.FORGET)

        code = replica.refusal(SnapshotAction.FORGET, token=token)

        assert code == "rustic_retention_token_invalid"

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param(
                lambda v, old: v.publish(RECENT, scheduled=False), id="new-snapshot"
            ),
            pytest.param(
                lambda v, old: v.cli.listed.update(
                    {FOREIGN_ID: replace(v.cli.listed[old], id=FOREIGN_ID, tags=())}
                ),
                id="unknown-snapshot",
            ),
            pytest.param(
                lambda v, old: v.task(SnapshotAction.EXPORT, export_id=export_of(old)),
                id="new-lease",
            ),
            pytest.param(
                lambda v, old: v.set(v.created(old), scheduled=False),
                id="lost-ownership",
            ),
            pytest.param(
                lambda v, old: v.finished(SnapshotAction.PRUNE, timedelta(0)),
                id="other-maintenance",
            ),
        ],
    )
    def test_refuses_a_preview_of_another_state(
        self, workshop: Workshop, old: str, change: Callable[[Workshop, str], object]
    ) -> None:
        token = workshop.token(SnapshotAction.FORGET)
        change(workshop, old)

        code = workshop.refusal(SnapshotAction.FORGET, token=token)

        assert code == "rustic_retention_stale"
        assert old in workshop.cli.listed

    def test_refuses_another_policy_than_the_reviewed_one(
        self, workshop: Workshop, old: str
    ) -> None:
        token = workshop.token(SnapshotAction.FORGET)

        code = workshop.refusal(SnapshotAction.FORGET, token=token, keep=(1, 1, 2))

        assert code == "rustic_retention_stale"

    def test_refuses_a_preview_of_an_earlier_revision(
        self, workshop: Workshop, old: str
    ) -> None:
        token = workshop.token(SnapshotAction.FORGET)
        workshop.set(workshop.row, revision=2)

        code = workshop.refusal(SnapshotAction.FORGET, token=token)

        assert code == "rustic_retention_stale"

    def test_refuses_a_preview_that_was_already_used(
        self, workshop: Workshop, old: str
    ) -> None:
        token = workshop.token(SnapshotAction.FORGET)
        workshop.run(SnapshotAction.FORGET, token=token)

        code = workshop.refusal(SnapshotAction.FORGET, token=token)

        assert code == "rustic_retention_stale"

    def test_refuses_when_nothing_is_removable(self, workshop: Workshop) -> None:
        workshop.publish(LATEST, verified=True)
        token = workshop.token(SnapshotAction.FORGET)

        code = workshop.refusal(SnapshotAction.FORGET, token=token)

        assert code == "rustic_retention_nothing_to_remove"

    @pytest.mark.parametrize(
        "changes",
        [
            pytest.param({"confirmed": None}, id="unconfirmed"),
            pytest.param({"confirmed": False}, id="declined"),
            pytest.param({"token": None}, id="without-preview"),
        ],
    )
    def test_refuses_without_an_explicit_confirmation(
        self, workshop: Workshop, old: str, changes: dict[str, object]
    ) -> None:
        request = {"token": workshop.token(SnapshotAction.FORGET)} | changes

        code = workshop.refusal(SnapshotAction.FORGET, **request)

        assert code == "rustic_retention_request_invalid"
        assert old in workshop.cli.listed

    def test_keeps_everything_when_the_survivor_is_damaged(
        self, workshop: Workshop, old: str
    ) -> None:
        token = workshop.token(SnapshotAction.FORGET)
        workshop.cli.on_check = raising("rustic_repository_damaged")

        code = workshop.refusal(SnapshotAction.FORGET, token=token)

        assert code == "rustic_repository_damaged"
        assert old in workshop.cli.listed

    @pytest.mark.parametrize(
        ("interfere", "outcome"),
        [
            pytest.param(
                lambda v: v.publish(RECENT, scheduled=False),
                "rustic_retention_stale",
                id="second-writer",
            ),
            pytest.param(
                lambda v: v.set(v.row, enabled=False), "rustic_read_only", id="paused"
            ),
            pytest.param(
                lambda v: v.task(SnapshotAction.EXPORT, SnapshotState.QUEUED),
                "rustic_retention_busy",
                id="new-request",
            ),
        ],
    )
    def test_keeps_everything_when_the_repository_changes_during_the_check(
        self,
        workshop: Workshop,
        old: str,
        interfere: Callable[[Workshop], object],
        outcome: str,
    ) -> None:
        token = workshop.token(SnapshotAction.FORGET)
        workshop.cli.on_check = lambda: interfere(workshop)

        code = workshop.refusal(SnapshotAction.FORGET, token=token)

        assert code == outcome
        assert old in workshop.cli.listed

    def test_reports_a_result_other_than_the_reviewed_one(
        self, workshop: Workshop, old: str
    ) -> None:
        token = workshop.token(SnapshotAction.FORGET)
        workshop.cli.on_forget = lambda: workshop.cli.listed.pop(f"{2:064x}")

        code = workshop.refusal(SnapshotAction.FORGET, token=token)

        assert code == "rustic_retention_unconfirmed"


class TestPrune:
    @pytest.fixture
    def token(self, workshop: Workshop, old: str) -> str:
        workshop.finished(SnapshotAction.FORGET, timedelta(days=2))
        return workshop.token(SnapshotAction.PRUNE)

    def test_keeps_every_snapshot(self, workshop: Workshop, token: str) -> None:
        before = dict(workshop.cli.listed)

        result = workshop.run(SnapshotAction.PRUNE, token=token)

        assert workshop.cli.prunes == 1
        assert workshop.cli.listed == before
        assert result == {
            "removed": 0,
            "completed_at": "2026-06-15T12:00:00+00:00",
            "marked_packs": 0,
            "marked_bytes": 0,
        }

    def test_reports_what_still_waits_for_deletion(
        self, workshop: Workshop, token: str
    ) -> None:
        workshop.cli.on_prune = lambda: setattr(workshop.cli, "stored", MARKED)

        result = workshop.run(SnapshotAction.PRUNE, token=token)

        assert (result["marked_packs"], result["marked_bytes"]) == (3, 3_000)

    def test_refuses_the_review_of_a_forget(
        self, workshop: Workshop, token: str
    ) -> None:
        code = workshop.refusal(
            SnapshotAction.PRUNE, token=workshop.token(SnapshotAction.FORGET)
        )

        assert code == "rustic_retention_token_invalid"
        assert workshop.cli.prunes == 0

    def test_refuses_storage_other_than_the_reviewed_one(
        self, workshop: Workshop, token: str
    ) -> None:
        workshop.cli.stored = MARKED

        code = workshop.refusal(SnapshotAction.PRUNE, token=token)

        assert code == "rustic_retention_stale"
        assert workshop.cli.prunes == 0

    def test_does_not_start_when_the_storage_changes_during_the_check(
        self, workshop: Workshop, token: str
    ) -> None:
        workshop.cli.on_check = lambda: setattr(workshop.cli, "stored", MARKED)

        code = workshop.refusal(SnapshotAction.PRUNE, token=token)

        assert code == "rustic_retention_stale"
        assert workshop.cli.prunes == 0

    def test_checks_integrity_across_pruning(
        self, workshop: Workshop, token: str
    ) -> None:
        prunes_at_check: list[int] = []
        workshop.cli.on_check = lambda: prunes_at_check.append(workshop.cli.prunes)

        workshop.run(SnapshotAction.PRUNE, token=token)

        assert workshop.cli.checks == [None, f"{2:064x}"]
        assert prunes_at_check == [0, 1]

    def test_waits_again_after_a_later_forget(
        self, workshop: Workshop, token: str
    ) -> None:
        forget = workshop.token(SnapshotAction.FORGET)
        workshop.run(SnapshotAction.FORGET, token=forget)

        code = workshop.refusal(SnapshotAction.PRUNE, token=token)

        assert code == "rustic_retention_prune_not_ready"
        assert workshop.cli.prunes == 0

    def test_does_not_start_on_a_damaged_repository(
        self, workshop: Workshop, token: str
    ) -> None:
        workshop.cli.on_check = raising("rustic_repository_damaged")

        code = workshop.refusal(SnapshotAction.PRUNE, token=token)

        assert code == "rustic_repository_damaged"
        assert workshop.cli.prunes == 0

    def test_does_not_start_after_a_second_writer(
        self, workshop: Workshop, token: str
    ) -> None:
        workshop.cli.on_check = lambda: workshop.publish(RECENT, scheduled=False)

        code = workshop.refusal(SnapshotAction.PRUNE, token=token)

        assert code == "rustic_retention_stale"
        assert workshop.cli.prunes == 0

    def test_reports_a_snapshot_lost_during_the_prune(
        self, workshop: Workshop, token: str
    ) -> None:
        workshop.cli.on_prune = lambda: workshop.cli.listed.pop(f"{2:064x}")

        code = workshop.refusal(SnapshotAction.PRUNE, token=token)

        assert code == "rustic_retention_unconfirmed"

    def test_reports_a_survivor_damaged_by_the_prune(
        self, workshop: Workshop, token: str
    ) -> None:
        def damage() -> None:
            workshop.cli.on_check = raising("rustic_repository_damaged")

        workshop.cli.on_prune = damage

        code = workshop.refusal(SnapshotAction.PRUNE, token=token)

        assert code == "rustic_repository_damaged"
