"""Entering a missing password keeps the repository, and proves it is the same one.

Disconnecting and opening again creates a new record, which loses the right to clean up
and the link to every second copy. These tests hold the record that recovery must keep.
"""

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlmodel import Session, select

from app.core.config import _overlay
from app.core.errors import OperationError
from app.db.models.rustic import (
    RepositoryState,
    RusticRepository,
    RusticSnapshot,
    RusticTask,
    SnapshotAction,
    SnapshotState,
)
from app.modules.backups.rustic import bindings, commands, jobs
from app.modules.backups.rustic.cli import Rustic, RusticError
from app.schemas.snapshots import Enrollment, RepositoryUpdate
from tests.factories.credentials import build_rustic_repository
from tests.factories.ops import build_storage_connection
from tests.factories.vault_migrations import build_vault_migration
from tests.integration._backup_harness import BackupEnv, backup_admin_headers
from tests.integration.api.v1._ingest_assertions import drain_work

REPOS = "/api/v1/snapshots/repositories"
PASSWORD = "saved-away-from-the-server"
IDENTITY = "e" * 64
SNAPSHOT = "a" * 64
DIGEST = "d" * 64


@pytest.fixture
def admin(backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    monkeypatch.setitem(_overlay, "data_root", backup_env.root)
    monkeypatch.setitem(_overlay, "rustic_root", backup_env.root / "repositories")
    monkeypatch.setattr(Rustic, "snapshots", lambda self, repo: [])
    return backup_admin_headers(backup_env)


@pytest.fixture
def locked(backup_env: BackupEnv, admin: dict[str, str]) -> str:
    """The primary of one second copy, as a restore without its key leaves it."""
    folder = backup_env.root / "repositories" / "primary"
    folder.mkdir(parents=True)
    (folder / "config").write_text("repository")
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
            password_secret=None,
            state=RepositoryState.LOCKED,
            enabled=False,
        )
        build_rustic_repository(session, "Second copy", primary_id=row.id)
        return row.id


def _unlock(client: TestClient, headers: dict[str, str], key: str, **body: object):
    return client.post(
        f"{REPOS}/{key}/unlock",
        headers=headers,
        json={"revision": 1, "password": PASSWORD} | body,
    )


def _job(client: TestClient, headers: dict[str, str], response) -> dict:
    assert response.status_code == 202, response.text
    drain_work()
    result = client.get("/api/v1/jobs/" + response.json()["job_id"], headers=headers)
    assert result.status_code == 200, result.text
    return result.json()


def _identify(monkeypatch: pytest.MonkeyPatch, identity: str) -> None:
    monkeypatch.setattr(Rustic, "identity", lambda self, repo: identity)


@pytest.fixture
def primary(backup_env: BackupEnv, locked: str) -> str:
    """The same repository once it is open and accepts snapshots."""
    with backup_env.new_session() as session:
        session.get_one(RusticRepository, locked).sqlmodel_update(
            {
                "state": RepositoryState.READY,
                "password_secret": PASSWORD,
                "enabled": True,
            }
        )
        session.commit()
    return locked


def _replica(session: Session, primary: str) -> RusticRepository:
    return session.exec(
        select(RusticRepository).where(RusticRepository.primary_id == primary)
    ).one()


def _add_task(session: Session, row: RusticRepository, **values: object) -> None:
    session.add(
        RusticTask(
            **{
                "id": "1" * 32,
                "run_id": "1" * 32,
                "repository_id": row.id,
                "target": row.target,
                "revision": row.revision,
                "action": SnapshotAction.REFRESH,
            }
            | values
        )
    )
    session.commit()


def _add_snapshot(session: Session, repository_id: str) -> None:
    row = session.get_one(RusticRepository, repository_id)
    session.add(
        RusticSnapshot(
            repository_id=repository_id,
            snapshot_id=SNAPSHOT,
            backup_id="b" * 32,
            manifest_sha256=DIGEST,
            created_at=row.created_at,
            size_bytes=10,
            added_bytes=1,
        )
    )
    session.commit()


def _refusal(act: Callable[[], object]) -> str:
    with pytest.raises(OperationError) as refused:
        act()
    return refused.value.code


class TestUnlock:
    def test_opens_the_same_repository_read_only(
        self, client, admin, locked, backup_env, monkeypatch
    ) -> None:
        _identify(monkeypatch, IDENTITY)

        job = _job(client, admin, _unlock(client, admin, locked))

        assert job["state"] == "completed", job
        with backup_env.new_session() as session:
            row = session.get(RusticRepository, locked)
            assert row
            assert (row.state, row.enabled, row.automatic) == (
                RepositoryState.READY,
                False,
                False,
            )
            assert row.password_secret == PASSWORD
            assert row.rustic_id == IDENTITY

    def test_keeps_the_link_to_its_second_copies(
        self, client, admin, locked, backup_env, monkeypatch
    ) -> None:
        _identify(monkeypatch, IDENTITY)

        _job(client, admin, _unlock(client, admin, locked))

        response = client.get("/api/v1/snapshots", headers=admin)
        assert {
            row["name"]: row["primary_id"] for row in response.json()["repositories"]
        } == {"Daily": None, "Second copy": locked}

    def test_makes_an_edit_from_before_it_stale(
        self, client, admin, locked, monkeypatch
    ) -> None:
        _identify(monkeypatch, IDENTITY)
        _job(client, admin, _unlock(client, admin, locked))

        response = client.patch(
            f"{REPOS}/{locked}",
            headers=admin,
            json={
                "revision": 1,
                "enabled": True,
                "automatic": False,
                "time_utc": "02:00",
            },
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "rustic_revision_changed"

    def test_stores_the_password_encrypted(
        self, client, admin, locked, backup_env
    ) -> None:
        response = _unlock(client, admin, locked)

        assert PASSWORD not in response.text
        with backup_env.new_session() as session:
            raw = (
                session.connection()
                .execute(
                    text(
                        "select password_secret from rustic_repositories where id=:id"
                    ),
                    {"id": locked},
                )
                .scalar_one()
            )
        assert raw.startswith("enc:v1:")
        assert PASSWORD not in raw

    @pytest.mark.parametrize(
        ("identity", "code"),
        [
            pytest.param(
                "f" * 64, "rustic_repository_changed", id="another-repository"
            ),
            pytest.param(None, "rustic_password_rejected", id="wrong-password"),
        ],
    )
    def test_locks_again_when_the_repository_does_not_open(
        self, client, admin, locked, backup_env, monkeypatch, identity, code
    ) -> None:
        def answer(cli, repo):
            if identity is None:
                raise RusticError("rustic_password_rejected")
            return identity

        monkeypatch.setattr(Rustic, "identity", answer)

        job = _job(client, admin, _unlock(client, admin, locked))

        assert (job["state"], job["error"]) == ("failed", code)
        with backup_env.new_session() as session:
            row = session.get(RusticRepository, locked)
            assert row
            assert row.state == RepositoryState.LOCKED
            assert row.password_secret is None
            assert row.rustic_id == IDENTITY
            assert row.revision == 1

    def test_locks_again_when_the_task_is_cancelled(
        self, client, admin, locked, backup_env
    ) -> None:
        assert _unlock(client, admin, locked).status_code == 202

        with backup_env.new_session() as session:
            jobs._settle(session, f"snapshot/{locked}")
            session.commit()

        with backup_env.new_session() as session:
            row = session.get(RusticRepository, locked)
            assert row
            assert (row.state, row.password_secret) == (RepositoryState.LOCKED, None)

    @pytest.mark.parametrize(
        ("changes", "code"),
        [
            pytest.param(
                {"state": RepositoryState.READY, "password_secret": "known"},
                "rustic_repository_not_locked",
                id="already-open",
            ),
            pytest.param(
                {"rustic_id": None},
                "rustic_repository_not_locked",
                id="never-identified",
            ),
            pytest.param({"revision": 2}, "rustic_revision_changed", id="stale"),
            pytest.param({"target": "9" * 64}, "rustic_target_changed", id="moved"),
        ],
    )
    def test_refuses_without_storing_the_password(
        self, client, admin, locked, backup_env, changes, code
    ) -> None:
        with backup_env.new_session() as session:
            row = session.get(RusticRepository, locked)
            assert row
            row.sqlmodel_update(changes)
            session.commit()

        response = _unlock(client, admin, locked)

        assert (response.status_code, response.json()["detail"]) == (409, code)
        with backup_env.new_session() as session:
            row = session.get(RusticRepository, locked)
            assert row
            assert row.password_secret != PASSWORD
            assert row.latest_job_id is None

    @pytest.mark.parametrize("password", ["", "   ", "enc:v1:forged", "x" * 1025])
    def test_refuses_a_password_no_repository_can_have(
        self, client, admin, locked, password
    ) -> None:
        response = _unlock(client, admin, locked, password=password)

        assert (response.status_code, response.json()["detail"]) == (
            409,
            "rustic_password_invalid",
        )


class TestUpdate:
    @staticmethod
    def _pause(session: Session, key: str) -> object:
        return commands.update(
            session,
            key,
            RepositoryUpdate(
                revision=1, enabled=False, automatic=False, time_utc="02:00"
            ),
        )

    def test_waits_for_the_work_in_progress(self, primary, backup_env) -> None:
        with backup_env.new_session() as session:
            _add_task(session, session.get_one(RusticRepository, primary))

            assert _refusal(lambda: self._pause(session, primary)) == "rustic_busy"

    def test_refuses_a_repository_that_is_not_open(self, locked, backup_env) -> None:
        with backup_env.new_session() as session:
            assert (
                _refusal(lambda: self._pause(session, locked))
                == "rustic_repository_not_ready"
            )


class TestDisconnect:
    def test_keeps_a_repository_that_second_copies_need(
        self, primary, backup_env
    ) -> None:
        with backup_env.new_session() as session:
            assert (
                _refusal(lambda: commands.disconnect(session, primary, 1))
                == "rustic_has_replicas"
            )
            session.rollback()
            assert session.get(RusticRepository, primary)


class TestEnroll:
    @staticmethod
    def _body(**values: object) -> Enrollment:
        return Enrollment.model_validate(
            {
                "mode": "create",
                "name": "Another copy",
                "location": "another",
                "password": SecretStr(PASSWORD),
                "confirmed": True,
            }
            | values
        )

    def test_never_opens_an_existing_repository_as_a_copy(
        self, primary, backup_env
    ) -> None:
        body = self._body(mode="open", primary_id=primary)
        with backup_env.new_session() as session:
            assert (
                _refusal(lambda: commands.enroll(session, body, None))
                == "rustic_replica_requires_create"
            )

    def test_waits_for_a_running_storage_migration(self, admin, backup_env) -> None:
        with backup_env.new_session() as session:
            connection = build_storage_connection(session)
            build_vault_migration(session)
            body = self._body(connection_id=connection.id)

            assert (
                _refusal(lambda: commands.enroll(session, body, None))
                == "migration_already_running"
            )

    @pytest.mark.parametrize(
        ("enabled", "code"),
        [
            pytest.param(False, "rustic_primary_unavailable", id="paused"),
            pytest.param(True, "rustic_snapshot_missing", id="without-snapshots"),
        ],
    )
    def test_a_copy_needs_a_primary_with_something_to_copy(
        self, primary, backup_env, enabled, code
    ) -> None:
        body = self._body(primary_id=primary)
        with backup_env.new_session() as session:
            session.get_one(RusticRepository, primary).enabled = enabled
            session.commit()

            assert _refusal(lambda: commands.enroll(session, body, None)) == code


class TestQueue:
    @pytest.mark.parametrize(
        ("snapshot_id", "code"),
        [
            pytest.param(None, "rustic_snapshot_id_invalid", id="unnamed"),
            pytest.param(SNAPSHOT, "rustic_snapshot_missing", id="unknown"),
        ],
    )
    def test_verifies_only_a_snapshot_it_knows(
        self, primary, backup_env, snapshot_id, code
    ) -> None:
        with backup_env.new_session() as session:
            row = session.get_one(RusticRepository, primary)

            assert (
                _refusal(
                    lambda: commands.queue(
                        session,
                        row,
                        SnapshotAction.VERIFY,
                        None,
                        snapshot_id=snapshot_id,
                    )
                )
                == code
            )

    def test_does_nothing_on_a_locked_repository(self, locked, backup_env) -> None:
        with backup_env.new_session() as session:
            row = session.get_one(RusticRepository, locked)

            assert (
                _refusal(
                    lambda: commands.queue(session, row, SnapshotAction.REFRESH, None)
                )
                == "rustic_repository_not_ready"
            )

    def test_never_takes_a_snapshot_into_a_second_copy(
        self, primary, backup_env
    ) -> None:
        with backup_env.new_session() as session:
            row = _replica(session, primary)

            assert (
                _refusal(
                    lambda: commands.queue(session, row, SnapshotAction.CREATE, None)
                )
                == "rustic_replica_read_only"
            )

    def test_a_snapshot_waits_for_its_busy_second_copy(
        self, primary, backup_env
    ) -> None:
        with backup_env.new_session() as session:
            _add_task(session, _replica(session, primary))
            row = session.get_one(RusticRepository, primary)

            assert (
                _refusal(
                    lambda: commands.queue(session, row, SnapshotAction.CREATE, None)
                )
                == "rustic_busy"
            )

    def test_a_primary_has_no_copy_to_retry(self, primary, backup_env) -> None:
        with backup_env.new_session() as session:
            row = session.get_one(RusticRepository, primary)

            assert (
                _refusal(
                    lambda: commands.queue(session, row, SnapshotAction.COPY, None)
                )
                == "rustic_retry_unavailable"
            )

    def test_a_copy_that_never_failed_has_nothing_to_retry(
        self, primary, backup_env
    ) -> None:
        with backup_env.new_session() as session:
            row = _replica(session, primary)

            assert (
                _refusal(
                    lambda: commands.queue(session, row, SnapshotAction.COPY, None)
                )
                == "rustic_retry_unavailable"
            )

    @pytest.mark.parametrize(
        ("enabled", "code"),
        [
            pytest.param(False, "rustic_primary_unavailable", id="paused-primary"),
            pytest.param(True, "rustic_snapshot_missing", id="snapshot-removed"),
        ],
    )
    def test_a_failed_copy_needs_its_source(
        self, primary, backup_env, enabled, code
    ) -> None:
        with backup_env.new_session() as session:
            session.get_one(RusticRepository, primary).enabled = enabled
            row = _replica(session, primary)
            _add_task(
                session,
                row,
                action=SnapshotAction.COPY,
                state=SnapshotState.FAILED,
                source_id=primary,
                source_snapshot_id=SNAPSHOT,
                manifest_sha256=DIGEST,
            )

            assert (
                _refusal(
                    lambda: commands.queue(session, row, SnapshotAction.COPY, None)
                )
                == code
            )

    def test_retries_the_failed_copy_after_a_run_with_nothing_to_copy(
        self, client, admin, locked, backup_env, monkeypatch
    ) -> None:
        _identify(monkeypatch, IDENTITY)
        _job(client, admin, _unlock(client, admin, locked))
        with backup_env.new_session() as session:
            primary = session.get(RusticRepository, locked)
            assert primary
            primary.enabled = True
            replica = build_rustic_repository(session, "Third", primary_id=locked)
            _add_snapshot(session, locked)
            for index, source, state in (
                (1, SNAPSHOT, SnapshotState.FAILED),
                (2, None, SnapshotState.CANCELLED),
            ):
                session.add(
                    RusticTask(
                        id=str(index) * 32,
                        run_id=str(index) * 32,
                        repository_id=replica.id,
                        target=replica.target,
                        revision=1,
                        action=SnapshotAction.COPY,
                        state=state,
                        created_at=primary.created_at.replace(microsecond=index),
                        source_id=locked,
                        source_snapshot_id=source,
                        manifest_sha256=DIGEST if source else None,
                    )
                )
            session.commit()

            key = commands.queue(session, replica, SnapshotAction.COPY, None)

            task = session.get(RusticTask, key)
            assert task
            assert task.source_snapshot_id == SNAPSHOT
