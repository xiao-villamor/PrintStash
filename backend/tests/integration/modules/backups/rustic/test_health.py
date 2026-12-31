"""A failure stays visible until the same kind of work succeeds.

One status taken from the latest task let a harmless refresh hide a failed backup, a
missing copy or damaged data, so an administrator trusted a repository that needed help.
"""

from datetime import datetime, timedelta

import pytest
from sqlmodel import Session

from app.db.models.rustic import (
    RusticRepository,
    RusticSnapshot,
    RusticTask,
    SnapshotAction,
    SnapshotState,
)
from app.modules.backups.rustic import queries
from tests._statements import StatementLog
from tests.factories.credentials import build_rustic_repository

START = datetime(2026, 1, 1)
SNAPSHOT = "a" * 64
DIGEST = "d" * 64
COMPLETED = SnapshotState.COMPLETED
FAILED = SnapshotState.FAILED
CANCELLED = SnapshotState.CANCELLED


@pytest.fixture
def repository(db_session: Session) -> RusticRepository:
    return build_rustic_repository(db_session)


def _task(
    session: Session,
    row: RusticRepository,
    day: int,
    action: SnapshotAction,
    state: SnapshotState,
    code: str | None = None,
    *,
    source: str | None = None,
    snapshot: str | None = None,
) -> None:
    key = f"{len(row.id)}{day:04}{action.value}{row.id}"[:64]
    session.add(
        RusticTask(
            id=key,
            run_id=key,
            repository_id=row.id,
            target=row.target,
            revision=row.revision,
            action=action,
            state=state,
            created_at=START + timedelta(days=day),
            error_code=code,
            source_snapshot_id=source,
            snapshot_id=snapshot,
        )
    )
    row.latest_job_id = key
    session.commit()


def _snapshot(
    session: Session,
    row: RusticRepository,
    identifier: str = SNAPSHOT,
    *,
    day: int = 0,
    verified_day: int | None = None,
) -> None:
    session.add(
        RusticSnapshot(
            repository_id=row.id,
            snapshot_id=identifier,
            backup_id="b" * 32,
            manifest_sha256=DIGEST,
            created_at=START + timedelta(days=day),
            verified_at=None
            if verified_day is None
            else START + timedelta(days=verified_day),
            size_bytes=10,
            added_bytes=1,
        )
    )
    session.commit()


def _problems(
    session: Session, row: RusticRepository
) -> list[tuple[str, str, datetime]]:
    return [
        (problem.kind.value, problem.code, problem.at)
        for problem in queries.view(session, row).problems
    ]


class TestProblems:
    @pytest.mark.parametrize(
        ("action", "code", "source", "kind"),
        [
            pytest.param(
                SnapshotAction.CREATE,
                "rustic_storage_full",
                None,
                "snapshot",
                id="backup",
            ),
            pytest.param(
                SnapshotAction.COPY, "rustic_timeout", SNAPSHOT, "copy", id="copy"
            ),
            pytest.param(
                SnapshotAction.CHECK,
                "rustic_timeout",
                None,
                "check",
                id="unfinished-check",
            ),
            pytest.param(
                SnapshotAction.CHECK,
                "rustic_repository_damaged",
                None,
                "damage",
                id="corruption",
            ),
        ],
    )
    def test_keeps_a_failure_after_unrelated_work_succeeds(
        self, db_session: Session, repository, action, code, source, kind
    ) -> None:
        _task(db_session, repository, 1, action, FAILED, code, source=source)

        _task(db_session, repository, 2, SnapshotAction.REFRESH, COMPLETED)

        assert _problems(db_session, repository) == [
            (kind, code, START + timedelta(days=1))
        ]
        assert queries.view(db_session, repository).latest_outcome == COMPLETED

    @pytest.mark.parametrize(
        ("failed", "code", "source", "resolved"),
        [
            pytest.param(
                SnapshotAction.CREATE,
                "rustic_storage_full",
                None,
                SnapshotAction.CREATE,
                id="backup",
            ),
            pytest.param(
                SnapshotAction.COPY,
                "rustic_timeout",
                SNAPSHOT,
                SnapshotAction.COPY,
                id="copy",
            ),
            pytest.param(
                SnapshotAction.CHECK,
                "rustic_timeout",
                None,
                SnapshotAction.CHECK,
                id="unfinished-check",
            ),
            pytest.param(
                SnapshotAction.CREATE,
                "rustic_repository_damaged",
                None,
                SnapshotAction.CHECK,
                id="corruption",
            ),
        ],
    )
    def test_clears_a_failure_once_the_same_work_succeeds(
        self, db_session: Session, repository, failed, code, source, resolved
    ) -> None:
        _task(db_session, repository, 1, failed, FAILED, code, source=source)
        before = {kind for kind, *_ in _problems(db_session, repository)}

        _task(db_session, repository, 2, resolved, COMPLETED, source=source)

        after = {kind for kind, *_ in _problems(db_session, repository)}
        assert len(before - after) == 1

    def test_keeps_damage_when_the_next_check_could_not_finish(
        self, db_session: Session, repository
    ) -> None:
        check = SnapshotAction.CHECK
        _task(db_session, repository, 1, check, FAILED, "rustic_repository_damaged")

        _task(db_session, repository, 2, check, FAILED, "rustic_timeout")

        assert _problems(db_session, repository) == [
            ("check", "rustic_timeout", START + timedelta(days=2)),
            ("damage", "rustic_repository_damaged", START + timedelta(days=1)),
        ]

    def test_reports_the_newest_of_several_failures(
        self, db_session: Session, repository
    ) -> None:
        create = SnapshotAction.CREATE
        _task(db_session, repository, 1, create, FAILED, "rustic_storage_full")

        _task(db_session, repository, 2, create, FAILED, "rustic_source_changed")

        assert _problems(db_session, repository) == [
            ("snapshot", "rustic_source_changed", START + timedelta(days=2))
        ]

    def test_a_cancelled_snapshot_does_not_hide_the_failed_one(
        self, db_session: Session, repository
    ) -> None:
        create = SnapshotAction.CREATE
        _task(db_session, repository, 1, create, FAILED, "rustic_storage_full")

        _task(db_session, repository, 2, create, CANCELLED, "rustic_cancelled")

        assert _problems(db_session, repository) == [
            ("snapshot", "rustic_storage_full", START + timedelta(days=1))
        ]

    def test_reports_a_cancelled_copy_that_left_the_replica_behind(
        self, db_session: Session, repository
    ) -> None:
        copy = SnapshotAction.COPY

        _task(
            db_session,
            repository,
            1,
            copy,
            CANCELLED,
            "rustic_cancelled",
            source=SNAPSHOT,
        )

        assert _problems(db_session, repository) == [
            ("copy", "rustic_cancelled", START + timedelta(days=1))
        ]

    def test_ignores_a_copy_that_had_nothing_to_copy(
        self, db_session: Session, repository
    ) -> None:
        copy = SnapshotAction.COPY
        _task(db_session, repository, 1, copy, COMPLETED, source=SNAPSHOT)

        _task(db_session, repository, 2, copy, CANCELLED, "rustic_primary_failed")

        assert _problems(db_session, repository) == []

    def test_leaves_other_repositories_alone(
        self, db_session: Session, repository
    ) -> None:
        other = build_rustic_repository(db_session, "Second disk")

        _task(
            db_session,
            other,
            1,
            SnapshotAction.CREATE,
            FAILED,
            "rustic_storage_full",
        )

        assert _problems(db_session, repository) == []

    @pytest.mark.parametrize("action", [SnapshotAction.VERIFY, SnapshotAction.EXPORT])
    def test_reports_a_snapshot_whose_contents_failed(
        self, db_session: Session, repository, action
    ) -> None:
        _snapshot(db_session, repository, verified_day=0)

        _task(
            db_session,
            repository,
            1,
            action,
            FAILED,
            "rustic_export_invalid",
            snapshot=SNAPSHOT,
        )

        assert _problems(db_session, repository) == [
            ("contents", "rustic_export_invalid", START + timedelta(days=1))
        ]

    def test_clears_failed_contents_once_the_snapshot_passes(
        self, db_session: Session, repository
    ) -> None:
        _task(
            db_session,
            repository,
            1,
            SnapshotAction.VERIFY,
            FAILED,
            "rustic_export_invalid",
            snapshot=SNAPSHOT,
        )

        _snapshot(db_session, repository, verified_day=2)

        assert _problems(db_session, repository) == []

    def test_forgets_failed_contents_with_their_snapshot(
        self, db_session: Session, repository
    ) -> None:
        _task(
            db_session,
            repository,
            1,
            SnapshotAction.VERIFY,
            FAILED,
            "rustic_export_invalid",
            snapshot=SNAPSHOT,
        )

        assert _problems(db_session, repository) == []

    def test_reads_every_repository_with_a_fixed_number_of_statements(
        self, db_session: Session, repository, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(queries.Rustic, "version", lambda self: "0.12.1")
        log = StatementLog()
        with log.recording():
            queries.overview(db_session)
        alone = log.count
        for index in range(12):
            row = build_rustic_repository(db_session, f"Disk {index}")
            _task(
                db_session,
                row,
                index,
                SnapshotAction.CREATE,
                FAILED,
                "rustic_storage_full",
            )

        with log.recording():
            overview = queries.overview(db_session)

        assert sum(len(row.problems) for row in overview.repositories) == 12
        assert log.count == alone


class TestLastSnapshots:
    def test_reports_the_newest_snapshot_in_the_catalog(
        self, db_session: Session, repository
    ) -> None:
        _snapshot(db_session, repository, "1" * 64, day=5)
        _snapshot(db_session, repository, "2" * 64, day=3)

        assert queries.view(db_session, repository).last_snapshot_at == (
            START + timedelta(days=5)
        )

    def test_reports_no_date_for_an_empty_repository(
        self, db_session: Session, repository
    ) -> None:
        assert queries.view(db_session, repository).last_snapshot_at is None


class TestFailedChecks:
    def test_marks_only_the_snapshot_that_failed(
        self, db_session: Session, repository
    ) -> None:
        other = "e" * 64
        _snapshot(db_session, repository, day=1, verified_day=1)
        _snapshot(db_session, repository, other, day=0, verified_day=0)

        _task(
            db_session,
            repository,
            2,
            SnapshotAction.VERIFY,
            FAILED,
            "rustic_manifest_mismatch",
            snapshot=SNAPSHOT,
        )

        page = queries.page(db_session, repository.id, 0, 25)
        assert {item.snapshot_id: item.failed_check_at for item in page.items} == {
            SNAPSHOT: START + timedelta(days=2),
            other: None,
        }
