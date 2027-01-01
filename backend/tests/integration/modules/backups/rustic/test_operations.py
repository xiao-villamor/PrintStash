"""A snapshot request that no longer fits its repository stops before writing to it.

The request was accepted earlier, and the repository, its settings or the request
itself can change before the work starts.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import pytest

from app.core.config import _overlay
from app.db.models.rustic import (
    RepositoryState,
    RusticRepository,
    RusticTask,
    SnapshotAction,
    SnapshotState,
)
from app.modules.backups.rustic import bindings, catalog, commands, operations
from app.modules.backups.rustic.cli import Repository, Rustic, RusticError, Snapshot
from app.modules.work.contracts import JobContext
from tests.factories.credentials import build_rustic_repository
from tests.factories.ops import build_job_context
from tests.integration._backup_harness import BackupEnv

IDENTITY = "e" * 64
SNAPSHOT = "a" * 64
DIGEST = "d" * 64


@dataclass
class Request:
    """One accepted request, with the rows its worker read before it began."""

    env: BackupEnv
    ctx: JobContext
    row: RusticRepository
    repo: Repository
    task: RusticTask

    def perform(self) -> operations.Result:
        return operations.perform(self.ctx, self.task, self.row, self.repo)

    def refusal(self) -> str:
        with pytest.raises(RusticError) as refused:
            self.perform()
        return refused.value.code

    def record(self, **changes: object) -> None:
        with self.env.new_session() as session:
            stored = session.get_one(RusticTask, self.task.id)
            stored.sqlmodel_update(changes)
            session.commit()


@pytest.fixture
def work(backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch) -> Request:
    root = backup_env.root / "repositories"
    monkeypatch.setitem(_overlay, "rustic_root", root)
    (root / "primary").mkdir(parents=True)
    (root / "primary" / "config").write_text("repository")
    monkeypatch.setattr(Rustic, "identity", lambda self, repo: IDENTITY)
    monkeypatch.setattr(Rustic, "snapshots", lambda self, repo: [])
    with backup_env.new_session() as session:
        probe = RusticRepository(
            name="Daily", location="primary", target="", password_secret="probe"
        )
        row = build_rustic_repository(
            session,
            "Daily",
            location="primary",
            target=bindings.target(bindings.resolve(session, probe)),
            rustic_id=IDENTITY,
        )
        key = commands.queue(session, row, SnapshotAction.CREATE, None)
        session.commit()
        task = session.get_one(RusticTask, key)
        session.refresh(row)
        session.refresh(task)
        repo = bindings.resolve(session, row)
        session.expunge_all()
    return Request(backup_env, build_job_context(key), row, repo, task)


class TestPerform:
    @pytest.mark.parametrize(
        ("row", "task", "code"),
        [
            pytest.param({"revision": 2}, {}, "rustic_target_changed", id="edited"),
            pytest.param(
                {},
                {"action": SnapshotAction.OPEN},
                "rustic_repository_changed",
                id="opened-twice",
            ),
            pytest.param(
                {"state": RepositoryState.PENDING},
                {
                    "action": SnapshotAction.INITIALIZE,
                    "state": SnapshotState.PUBLISHING,
                },
                "rustic_open_existing_required",
                id="creation-interrupted",
            ),
            pytest.param(
                {"state": RepositoryState.LOCKED},
                {"action": SnapshotAction.REFRESH},
                "rustic_repository_not_ready",
                id="locked",
            ),
            pytest.param({"enabled": False}, {}, "rustic_read_only", id="paused"),
            pytest.param(
                {},
                {"action": SnapshotAction.FORGET, "state": SnapshotState.PUBLISHING},
                "rustic_review_required",
                id="cleanup-interrupted",
            ),
            pytest.param(
                {},
                {"action": SnapshotAction.COPY},
                "rustic_retry_unavailable",
                id="copy-without-a-source",
            ),
            pytest.param(
                {},
                {"action": SnapshotAction.VERIFY},
                "rustic_snapshot_id_invalid",
                id="nothing-to-verify",
            ),
        ],
    )
    def test_refuses_a_request_that_no_longer_fits(
        self, work: Request, row: dict, task: dict, code: str
    ) -> None:
        work.row.sqlmodel_update(row)
        work.task.sqlmodel_update(task)

        assert work.refusal() == code

    def test_checks_the_whole_repository(
        self, work: Request, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        checked = []
        monkeypatch.setattr(
            Rustic, "check", lambda self, repo: checked.append(repo.location)
        )
        work.task.action = SnapshotAction.CHECK

        assert work.perform() == operations.Result(IDENTITY)
        assert checked == [work.repo.location]


class TestCreate:
    def test_a_request_cancelled_during_the_capture_writes_nothing(
        self, work: Request, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        written = []
        monkeypatch.setattr(
            Rustic, "backup", lambda self, repo, path, tags: written.append(tags)
        )
        work.record(state=SnapshotState.CANCELLED)

        assert work.refusal() == "rustic_cancelled"
        assert written == []

    def test_a_request_cancelled_during_the_upload_is_not_published(
        self, work: Request, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def cancelled(self, repo, path, tags) -> str:
            work.record(state=SnapshotState.CANCELLED)
            return SNAPSHOT

        monkeypatch.setattr(Rustic, "backup", cancelled)

        assert work.refusal() == "rustic_cancelled"
        with work.env.new_session() as session:
            stored = session.get_one(RusticTask, work.task.id)
            assert (stored.state, stored.snapshot_id) == (SnapshotState.CANCELLED, None)

    def test_does_not_adopt_a_snapshot_other_than_the_one_it_wrote(
        self, work: Request, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        listed = Snapshot(
            SNAPSHOT,
            datetime(2026, 1, 1),
            catalog.tags(work.task.run_id, DIGEST, scheduled=False),
            SNAPSHOT,
            1000,
            100,
            0,
        )
        monkeypatch.setattr(Rustic, "snapshots", lambda self, repo: [listed])
        work.task.sqlmodel_update(
            {
                "state": SnapshotState.PUBLISHING,
                "manifest_sha256": DIGEST,
                "snapshot_id": "f" * 64,
            }
        )

        assert work.refusal() == "rustic_catalog_conflict"

    def test_refuses_a_vault_that_is_not_on_a_local_disk(
        self, work: Request, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(operations, "get_backend", object)

        assert work.refusal() == "rustic_source_unsupported"


class TestCopy:
    def test_refuses_to_read_from_a_paused_primary(self, work: Request) -> None:
        with work.env.new_session() as session:
            session.get_one(RusticRepository, work.row.id).enabled = False
            session.commit()
            replica = build_rustic_repository(
                session, "Second copy", primary_id=work.row.id
            )
            session.expunge(replica)
        work.task.sqlmodel_update(
            {
                "action": SnapshotAction.COPY,
                "target": replica.target,
                "source_id": work.row.id,
                "source_snapshot_id": SNAPSHOT,
            }
        )
        work.row = replica
        replica.rustic_id = IDENTITY

        assert work.refusal() == "rustic_primary_unavailable"


class TestRefresh:
    def test_an_interrupted_upload_that_never_arrived_stays_failed(
        self, work: Request
    ) -> None:
        work.record(state=SnapshotState.FAILED, manifest_sha256=DIGEST)
        work.task.action = SnapshotAction.REFRESH

        result = work.perform()

        assert (result.entries, result.reconciled) == ([], ())
