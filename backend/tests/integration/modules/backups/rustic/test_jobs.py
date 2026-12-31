"""Reconcile a lost acknowledgement against the original sealed capture."""

from datetime import datetime

import pytest
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlmodel import select

from app.core.config import _overlay
from app.core.errors import ErrorKind, OperationError
from app.db.models import Job, JobState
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
    operations,
    recovery,
    tasks,
)
from app.modules.backups.rustic.cli import Rustic, RusticError, Snapshot
from tests.factories.credentials import build_rustic_repository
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

    def test_refresh_offers_the_missed_copies_of_a_recovered_snapshot(
        self, backup_env: BackupEnv, interrupted: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with backup_env.new_session() as session:
            row = session.exec(select(RusticRepository)).one()
            replica = build_rustic_repository(
                session, "Second copy", primary_id=row.id, enabled=False
            )
            session.add(
                RusticTask(
                    id="c" * 32,
                    run_id=interrupted,
                    repository_id=replica.id,
                    target=replica.target,
                    revision=1,
                    action=SnapshotAction.COPY,
                    source_id=row.id,
                )
            )
            session.flush()
            tasks.abort(
                session,
                session.get_one(RusticTask, interrupted),
                SnapshotState.FAILED,
                "rustic_interrupted",
            )
            session.add_all(catalog.inventory(row.id, [_published(interrupted)]))
            session.get_one(Job, interrupted).state = JobState.FAILED
            session.flush()
            key = commands.queue(session, row, SnapshotAction.REFRESH, None)
            session.commit()
        monkeypatch.setattr(
            Rustic, "snapshots", lambda self, repo: [_published(interrupted)]
        )
        monkeypatch.setattr(recovery, "prepare_export", lambda *_args, **_options: None)

        jobs._execute(build_job_context(key))

        with backup_env.new_session() as session:
            copy = session.get_one(RusticTask, "c" * 32)
            assert (copy.source_snapshot_id, copy.manifest_sha256, copy.error_code) == (
                SNAPSHOT,
                DIGEST,
                "rustic_interrupted",
            )
            assert session.exec(select(RusticSnapshot)).one().verified_at

    @pytest.mark.parametrize(
        ("row", "task", "identity", "code"),
        [
            pytest.param(
                {},
                {"state": SnapshotState.CANCELLED},
                IDENTITY,
                "rustic_cancelled",
                id="cancelled",
            ),
            pytest.param(
                {"revision": 2}, {}, IDENTITY, "rustic_target_changed", id="edited"
            ),
            pytest.param(
                {}, {}, "f" * 64, "rustic_repository_changed", id="another-repository"
            ),
        ],
    )
    def test_a_late_result_changes_nothing(
        self,
        backup_env: BackupEnv,
        interrupted: str,
        row: dict,
        task: dict,
        identity: str,
        code: str,
    ) -> None:
        with backup_env.new_session() as session:
            session.exec(select(RusticRepository)).one().sqlmodel_update(row)
            session.get_one(RusticTask, interrupted).sqlmodel_update(task)
            session.commit()
            before = session.get_one(RusticTask, interrupted).state

        with pytest.raises(RusticError, match=code):
            jobs._complete(interrupted, operations.Result(identity))

        with backup_env.new_session() as session:
            assert session.get_one(RusticTask, interrupted).state == before

    def test_a_recovered_snapshot_must_belong_to_a_failed_request(
        self, backup_env: BackupEnv, interrupted: str
    ) -> None:
        with backup_env.new_session() as session:
            row = session.exec(select(RusticRepository)).one()
            [stranger] = catalog.inventory(row.id, [_published("9" * 32)])

        with pytest.raises(RusticError, match="rustic_catalog_conflict"):
            jobs._complete(
                interrupted, operations.Result(IDENTITY, reconciled=(stranger,))
            )

        with backup_env.new_session() as session:
            assert session.exec(select(RusticSnapshot)).first() is None

    def test_a_request_already_cancelled_never_reaches_the_repository(
        self, backup_env: BackupEnv, interrupted: str
    ) -> None:
        with backup_env.new_session() as session:
            session.get_one(RusticTask, interrupted).state = SnapshotState.CANCELLED
            session.commit()

        with pytest.raises(RusticError, match="rustic_cancelled"):
            jobs._execute(build_job_context(interrupted))

    def test_a_request_without_its_record_is_refused(
        self, backup_env: BackupEnv, interrupted: str
    ) -> None:
        with backup_env.new_session() as session:
            session.delete(session.get_one(RusticTask, interrupted))
            session.commit()

        with pytest.raises(RusticError, match="rustic_task_missing"):
            jobs._execute(build_job_context(interrupted))

    @pytest.mark.parametrize(
        ("error", "code"),
        [
            pytest.param(
                OperationError("rustic_refused", kind=ErrorKind.CONFLICT),
                "rustic_refused",
                id="refused",
            ),
            pytest.param(
                IntegrityError("insert", {}, Exception()),
                "rustic_repository_conflict",
                id="already-recorded",
            ),
        ],
    )
    def test_a_lasting_error_ends_the_request_with_its_reason(
        self,
        backup_env: BackupEnv,
        interrupted: str,
        monkeypatch: pytest.MonkeyPatch,
        error: Exception,
        code: str,
    ) -> None:
        def fail(ctx):
            raise error

        monkeypatch.setattr(jobs, "_execute", fail)
        ctx = build_job_context(interrupted)

        jobs._run(ctx)

        with backup_env.new_session() as session:
            task = session.get_one(RusticTask, interrupted)
            assert (task.state, task.error_code) == (SnapshotState.FAILED, code)
            assert session.exec(select(RusticRepository)).one().error_code == code

    def test_a_locked_database_is_tried_again(
        self, backup_env: BackupEnv, interrupted: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def locked(ctx):
            raise OperationalError("select", {}, Exception())

        monkeypatch.setattr(jobs, "_execute", locked)

        with pytest.raises(jobs.BackupBusy):
            jobs._run(build_job_context(interrupted))

        with backup_env.new_session() as session:
            task = session.get_one(RusticTask, interrupted)
            assert task.state == SnapshotState.PUBLISHING


class TestSchedule:
    @pytest.fixture
    def finished(self, backup_env: BackupEnv, interrupted: str) -> str:
        """A repository with a daily snapshot at 02:00 and no work in progress."""
        with backup_env.new_session() as session:
            session.exec(select(RusticRepository)).one().automatic = True
            session.get_one(RusticTask, interrupted).state = SnapshotState.COMPLETED
            session.get_one(Job, interrupted).state = JobState.COMPLETED
            session.commit()
        return interrupted

    @staticmethod
    def _tick(
        key: str, now: datetime, env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> list[tuple[SnapshotAction, bool]]:
        """What the schedule asks for at ``now``."""
        monkeypatch.setattr(jobs, "utcnow", lambda: now)
        with env.new_session() as session:
            known = set(session.exec(select(RusticTask.id)))
        jobs._tick(build_job_context(key))
        with env.new_session() as session:
            return [
                (task.action, task.scheduled)
                for task in session.exec(select(RusticTask))
                if task.id not in known
            ]

    @pytest.mark.parametrize(
        ("now", "asked"),
        [
            pytest.param(datetime(2026, 1, 2, 1, 59), [], id="before"),
            pytest.param(
                datetime(2026, 1, 2, 2, 0), [(SnapshotAction.CREATE, True)], id="at"
            ),
        ],
    )
    def test_takes_the_daily_snapshot_at_its_time(
        self,
        backup_env: BackupEnv,
        finished: str,
        monkeypatch: pytest.MonkeyPatch,
        now: datetime,
        asked: list,
    ) -> None:
        assert self._tick(finished, now, backup_env, monkeypatch) == asked

    @pytest.mark.parametrize(
        ("checked", "asked"),
        [
            pytest.param(None, [(SnapshotAction.CHECK, False)], id="never"),
            pytest.param(
                datetime(2025, 12, 26, 2, 59),
                [(SnapshotAction.CHECK, False)],
                id="over-a-week-ago",
            ),
            pytest.param(datetime(2025, 12, 26, 3, 1), [], id="this-week"),
        ],
    )
    def test_checks_the_repository_once_a_week(
        self,
        backup_env: BackupEnv,
        finished: str,
        monkeypatch: pytest.MonkeyPatch,
        checked: datetime | None,
        asked: list,
    ) -> None:
        with backup_env.new_session() as session:
            row = session.exec(select(RusticRepository)).one()
            row.last_attempt_at = datetime(2026, 1, 2, 2, 0)
            if checked:
                session.add(
                    RusticTask(
                        id="c" * 32,
                        run_id="c" * 32,
                        repository_id=row.id,
                        target=row.target,
                        revision=1,
                        action=SnapshotAction.CHECK,
                        state=SnapshotState.COMPLETED,
                        created_at=checked,
                    )
                )
            session.commit()

        now = datetime(2026, 1, 2, 3, 0)

        assert self._tick(finished, now, backup_env, monkeypatch) == asked

    def test_one_closed_repository_does_not_stop_the_others(
        self, backup_env: BackupEnv, finished: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with backup_env.new_session() as session:
            build_rustic_repository(
                session,
                "Closed",
                id="0" * 32,
                state=RepositoryState.LOCKED,
                automatic=True,
            )

        asked = self._tick(
            finished, datetime(2026, 1, 2, 2, 0), backup_env, monkeypatch
        )

        assert asked == [(SnapshotAction.CREATE, True)]

    def test_a_check_records_when_it_ended(
        self, backup_env: BackupEnv, finished: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(Rustic, "check", lambda self, repo: None)
        monkeypatch.setattr(jobs, "utcnow", lambda: datetime(2026, 1, 2, 3, 0))
        with backup_env.new_session() as session:
            row = session.exec(select(RusticRepository)).one()
            key = commands.queue(session, row, SnapshotAction.CHECK, None)
            session.commit()

        jobs._run(build_job_context(key))

        with backup_env.new_session() as session:
            row = session.exec(select(RusticRepository)).one()
            assert row.checked_at == datetime(2026, 1, 2, 3, 0)
