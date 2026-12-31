"""Every retained date survives a reviewed cleanup of a real encrypted repository.

Snapshots share packs, so a cleanup that is wrong about one date can damage others.
Only the pinned executable can prove that it does not.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from random import Random
from uuid import uuid4

import pytest
from sqlmodel import select

from app.core.time import utcnow
from app.db.models import File, Model
from app.db.models.rustic import (
    RusticRepository,
    RusticTask,
    SnapshotAction,
    SnapshotState,
)
from app.modules.backups.rustic import bindings, catalog, recovery, retention
from app.modules.backups.rustic.capture import capture
from app.modules.backups.rustic.cli import Repository, Rustic, RusticError
from tests.factories.credentials import build_rustic_repository
from tests.integration._backup_harness import BackupEnv, seed_model_with_blob

PASSWORD = "disposable-repository"
FILE_BYTES = 3_000_000


def _never() -> bool:
    return False


@dataclass
class Cleanup:
    """A real repository of three dates, and the requests that clean it."""

    env: BackupEnv
    cli: Rustic
    repo: Repository
    row: RusticRepository
    digests: dict[str, str]
    removable: str
    manual: str
    newest: str

    def record(self, action: SnapshotAction, **values: object) -> RusticTask:
        key = uuid4().hex
        defaults = {
            "id": key,
            "run_id": key,
            "repository_id": self.row.id,
            "target": self.row.target,
            "revision": self.row.revision,
            "state": SnapshotState.COMPLETED,
        }
        task = RusticTask(action=action, **(defaults | values))
        with self.env.new_session() as session:
            session.add(task)
            session.commit()
            session.refresh(task)
        return task

    def finish(
        self, task: RusticTask, state: SnapshotState, result: dict | None, code=None
    ) -> None:
        with self.env.new_session() as session:
            stored = session.get(RusticTask, task.id)
            assert stored is not None
            stored.state = state
            stored.error_code = code
            stored.retention_json = json.dumps(result)
            catalog.replace(
                session,
                self.row.id,
                catalog.inventory(self.row.id, self.cli.snapshots(self.repo)),
            )
            session.commit()

    def run(self, action: SnapshotAction, token: str | None = None) -> dict:
        request = {
            "revision": self.row.revision,
            "action": action.value,
            "daily": 1,
            "weekly": 1,
            "monthly": 1,
            "token": token,
            "confirmed": None if token is None else True,
        }
        task = self.record(
            action,
            state=SnapshotState.PUBLISHING,
            retention_json=json.dumps(request),
        )
        try:
            result = retention.execute(self.cli, self.repo, self.row, task)
        except RusticError as error:
            self.finish(task, SnapshotState.FAILED, None, error.code)
            raise
        self.finish(task, SnapshotState.COMPLETED, result)
        return result

    def forget(self) -> None:
        token = self.run(SnapshotAction.PREVIEW)["forget"]["token"]
        self.run(SnapshotAction.FORGET, token)

    def let_a_day_pass(self) -> None:
        """Move the recorded end of every earlier removal two days back."""
        with self.env.new_session() as session:
            for stored in session.exec(select(RusticTask)).all():
                stored.created_at -= timedelta(days=2)
                if stored.action in (SnapshotAction.FORGET, SnapshotAction.PRUNE):
                    result = json.loads(stored.retention_json)
                    if result is not None:
                        ended = datetime.fromisoformat(result["completed_at"])
                        result["completed_at"] = (ended - timedelta(days=2)).isoformat()
                        stored.retention_json = json.dumps(result)
            session.commit()

    def restorable(self) -> set[str]:
        """Export every listed date, comparing each byte with its manifest."""
        listed = {item.id for item in self.cli.snapshots(self.repo)}
        for snapshot_id in listed:
            recovery.prepare_export(
                self.cli, self.repo, snapshot_id, self.digests[snapshot_id], keep=False
            )
        return listed

    def stored_bytes(self) -> int:
        data = Path(self.repo.location) / "data"
        return sum(path.stat().st_size for path in data.rglob("*") if path.is_file())


@pytest.fixture
def cleanup(backup_env: BackupEnv) -> Iterator[Cleanup]:
    cli = Rustic()
    repo = Repository(str(backup_env.root / "repository"), PASSWORD, {})
    random = Random(1)
    with backup_env.new_session() as session:
        row = build_rustic_repository(
            session, rustic_id=cli.init(repo), target=bindings.target(repo)
        )
        session.expunge(row)
    digests: dict[str, str] = {}
    cleanup = Cleanup(backup_env, cli, repo, row, digests, "", "", "")
    cleanup.record(SnapshotAction.INITIALIZE)
    published = []
    seed_model_with_blob(
        backup_env, name="Shared", content=random.randbytes(FILE_BYTES)
    )
    for number, scheduled in enumerate((False, True, True)):
        _, key = seed_model_with_blob(
            backup_env,
            name=f"Changing {number}",
            content=random.randbytes(FILE_BYTES),
        )
        run_id = uuid4().hex
        with capture(run_id, utcnow(), _never) as sealed:
            digest = sealed.manifest_sha256
            snapshot_id = cli.backup(
                repo, sealed.path, catalog.tags(run_id, digest, scheduled=scheduled)
            )
        cleanup.record(
            SnapshotAction.CREATE,
            run_id=run_id,
            snapshot_id=snapshot_id,
            manifest_sha256=digest,
            scheduled=scheduled,
        )
        digests[snapshot_id] = digest
        published.append(snapshot_id)
        discard_model(backup_env, key)
    cleanup.manual, cleanup.removable, cleanup.newest = published
    with backup_env.new_session() as session:
        entries = catalog.inventory(row.id, cli.snapshots(repo))
        for entry in entries:
            entry.verified_at = utcnow()
        catalog.replace(session, row.id, entries)
        session.commit()
    yield cleanup


def discard_model(env: BackupEnv, key: str) -> None:
    """Drop the changing file, so the next date holds other bytes."""
    with env.new_session() as session:
        file = session.exec(select(File).where(File.path == key)).one()
        model = session.get(Model, file.model_id)
        session.delete(file)
        session.flush()
        session.delete(model)
        session.commit()


class TestExecute:
    def test_restores_every_retained_date_after_the_whole_cleanup(
        self, cleanup: Cleanup
    ) -> None:
        before = cleanup.stored_bytes()

        cleanup.forget()
        cleanup.let_a_day_pass()
        first = cleanup.run(SnapshotAction.PREVIEW)["prune"]
        marking = cleanup.run(SnapshotAction.PRUNE, first["token"])
        stored = cleanup.stored_bytes()
        cleanup.let_a_day_pass()
        second = cleanup.run(SnapshotAction.PREVIEW)["prune"]
        delete_marked_packs(cleanup.repo)

        assert first["marked_bytes"] == 0
        assert first["stored_bytes"] == before
        assert stored >= before
        assert second["marked_bytes"] == marking["marked_bytes"] > FILE_BYTES // 2
        assert cleanup.stored_bytes() < before - FILE_BYTES // 2
        cleanup.cli.check(cleanup.repo)
        assert cleanup.restorable() == {cleanup.manual, cleanup.newest}

    def test_keeps_every_retained_date_when_a_prune_breaks_off(
        self, cleanup: Cleanup
    ) -> None:
        cleanup.forget()
        cleanup.let_a_day_pass()
        token = cleanup.run(SnapshotAction.PREVIEW)["prune"]["token"]
        index = Path(cleanup.repo.location) / "index"
        index.chmod(0o500)

        with pytest.raises(RusticError) as failed:
            cleanup.run(SnapshotAction.PRUNE, token)

        index.chmod(0o700)
        assert failed.value.code == "rustic_prune_failed"
        assert cleanup.run(SnapshotAction.PREVIEW)["prune"] == {
            "status": "check_required"
        }
        cleanup.cli.check(cleanup.repo)
        assert cleanup.restorable() == {cleanup.manual, cleanup.newest}

    def test_refuses_to_forget_when_the_survivor_lost_its_data(
        self, cleanup: Cleanup
    ) -> None:
        token = cleanup.run(SnapshotAction.PREVIEW)["forget"]["token"]
        data = Path(cleanup.repo.location) / "data"
        largest = max(
            (path for path in data.rglob("*") if path.is_file()),
            key=lambda path: path.stat().st_mtime_ns,
        )
        largest.chmod(0o600)
        largest.write_bytes(bytes(largest.stat().st_size))

        with pytest.raises(RusticError):
            cleanup.run(SnapshotAction.FORGET, token)

        assert cleanup.removable in {
            item.id for item in cleanup.cli.snapshots(cleanup.repo)
        }


def delete_marked_packs(repo: Repository) -> None:
    """Prune as Rustic does once its own waiting period for marked packs is over."""
    subprocess.run(
        [
            "rustic",
            "--no-cache",
            f"--repository={repo.location}",
            f"--password={repo.password}",
            "prune",
            "--keep-marked=0s",
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
