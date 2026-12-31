"""Reconcile a lost acknowledgement against the original sealed capture."""

from datetime import datetime

import pytest
from sqlmodel import select

from app.core.config import _overlay
from app.db.models.rustic import (
    RepositoryState,
    RusticRepository,
    RusticSnapshot,
    RusticTask,
    SnapshotAction,
    SnapshotState,
)
from app.modules.backups.rustic import (
    bindings,
    catalog,
    commands,
    jobs,
    recovery,
    tasks,
)
from app.modules.backups.rustic.cli import Rustic, RusticError, Snapshot
from tests.factories.ops import build_job_context
from tests.integration._backup_harness import BackupEnv

DIGEST = "d" * 64
SNAPSHOT = "a" * 64
IDENTITY = "e" * 64


@pytest.fixture
def interrupted(backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch) -> str:
    root = backup_env.root / "repositories"
    monkeypatch.setitem(_overlay, "rustic_root", root)
    location = root / "primary"
    location.mkdir(parents=True)
    (location / "config").write_text("repository")
    monkeypatch.setattr(Rustic, "identity", lambda self, repo: IDENTITY)
    with backup_env.new_session() as session:
        row = RusticRepository(
            name="Daily",
            location="primary",
            target="",
            state=RepositoryState.READY,
            enabled=True,
            rustic_id=IDENTITY,
            password_secret="operational",
        )
        row.target = bindings.target(bindings.resolve(session, row))
        session.add(row)
        key = commands.queue(session, row, SnapshotAction.CREATE, None)
        task = session.get(RusticTask, key)
        assert task
        task.state = SnapshotState.PUBLISHING
        task.manifest_sha256 = DIGEST
        session.commit()
        return key


def _published(key: str, identifier: str = SNAPSHOT, *, errors: int = 0) -> Snapshot:
    return Snapshot(
        identifier,
        datetime(2026, 1, 1),
        catalog.tags(key, DIGEST, scheduled=False),
        identifier,
        1000,
        100,
        errors,
    )


class TestSnapshotJobs:
    def test_redelivery_recovers_exactly_one_verified_snapshot(
        self, backup_env: BackupEnv, interrupted: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        verified = []
        monkeypatch.setattr(
            Rustic, "snapshots", lambda self, repo: [_published(interrupted)]
        )

        def verify(cli, repo, snapshot_id, digest, *, keep):
            verified.append((snapshot_id, digest, keep))

        monkeypatch.setattr(recovery, "prepare_export", verify)
        ctx = build_job_context(interrupted)
        receipt = jobs._execute(ctx)
        assert jobs._execute(ctx) == receipt
        assert receipt["snapshot_id"] == SNAPSHOT
        assert verified == [(SNAPSHOT, DIGEST, False)]
        with backup_env.new_session() as session:
            entry = session.exec(select(RusticSnapshot)).one()
            assert entry.verified_at
            assert entry.backup_id == interrupted

    @pytest.mark.parametrize("reason", ["missing", "incomplete", "ambiguous"])
    def test_redelivery_never_recreates_an_uncertain_publication(
        self,
        backup_env: BackupEnv,
        interrupted: str,
        monkeypatch: pytest.MonkeyPatch,
        reason: str,
    ) -> None:
        listed = {
            "missing": [],
            "incomplete": [_published(interrupted, errors=1)],
            "ambiguous": [_published(interrupted), _published(interrupted, "f" * 64)],
        }
        monkeypatch.setattr(Rustic, "snapshots", lambda self, repo: listed[reason])
        ctx = build_job_context(interrupted)
        with pytest.raises(
            RusticError,
            match="rustic_ambiguous_snapshot"
            if reason == "ambiguous"
            else "rustic_snapshot_missing",
        ):
            jobs._execute(ctx)
        with backup_env.new_session() as session:
            assert session.exec(select(RusticSnapshot)).first() is None
            assert (
                session.exec(select(RusticTask)).one().state == SnapshotState.PUBLISHING
            )

    def test_transient_catalog_failure_keeps_publication_recoverable(
        self, backup_env: BackupEnv, interrupted: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def unavailable(self, repo):
            raise RusticError("rustic_listing_failed")

        monkeypatch.setattr(Rustic, "snapshots", unavailable)
        with pytest.raises(jobs.BackupBusy):
            jobs._run(build_job_context(interrupted))
        with backup_env.new_session() as session:
            assert (
                session.exec(select(RusticTask)).one().state == SnapshotState.PUBLISHING
            )

    def test_refresh_validates_an_abandoned_publication(
        self, backup_env: BackupEnv, interrupted: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with backup_env.new_session() as session:
            abandoned = session.exec(select(RusticTask)).one()
            tasks.abort(session, abandoned, SnapshotState.CANCELLED, "rustic_cancelled")
            row = session.exec(select(RusticRepository)).one()
            from app.db.models import Job, JobState

            first = session.get(Job, interrupted)
            assert first
            first.state = JobState.CANCELLED
            session.flush()
            request = commands._new_task(row, SnapshotAction.REFRESH)
            commands.submit(session, row, request, None)
            session.commit()
            key = request.id
        monkeypatch.setattr(
            Rustic, "snapshots", lambda self, repo: [_published(interrupted)]
        )
        verified = []
        monkeypatch.setattr(
            recovery,
            "prepare_export",
            lambda cli, repo, snapshot_id, digest, *, keep: verified.append(
                (snapshot_id, digest)
            ),
        )
        jobs._execute(build_job_context(key))
        assert verified == [(SNAPSHOT, DIGEST)]
        with backup_env.new_session() as session:
            task = session.get(RusticTask, interrupted)
            assert task and task.state == SnapshotState.COMPLETED
            assert task.snapshot_id == SNAPSHOT
            assert session.exec(select(RusticSnapshot)).one().verified_at

    def test_cleanup_contention_retries_with_a_fixed_delay(
        self, interrupted: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.core.errors import ErrorKind, OperationError

        def busy(ctx):
            raise OperationError("storage_cleanup_in_progress", kind=ErrorKind.BUSY)

        monkeypatch.setattr(jobs, "_execute", busy)
        with pytest.raises(jobs.BackupBusy):
            jobs._run(build_job_context(interrupted))
        assert jobs.definitions()[0].steps[0].retry.backoff_rate == 1

    def test_exports_expire_even_without_daily_snapshots(
        self, backup_env: BackupEnv, interrupted: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = []
        monkeypatch.setattr(jobs, "utcnow", lambda: datetime(2026, 1, 2, 1, 0))
        monkeypatch.setattr(recovery, "expire_exports", lambda: calls.append(True))
        with backup_env.new_session() as session:
            assert jobs._cron(session) == "0 * * * *"
        jobs._tick(build_job_context(interrupted))
        assert calls == [True]
