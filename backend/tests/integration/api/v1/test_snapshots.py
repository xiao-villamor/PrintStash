"""Only administrators can change a repository or recover its contents."""

from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import select

from app.core.config import _overlay
from app.db.models.rustic import (
    RusticRepository,
    RusticTask,
    SnapshotAction,
    SnapshotState,
)
from app.modules.backups.backup import creation, snapshot
from app.modules.backups.backup.recovery import inspect_restore_recovery
from app.modules.backups.rustic import exports, jobs, recovery, tasks
from app.modules.backups.rustic.cli import Rustic
from app.runtime import maintenance
from tests.integration._backup_harness import (
    BackupEnv,
    backup_admin_headers,
    read_model_names,
    seed_model_with_blob,
    user_headers_in_env,
)
from tests.integration.api.v1._ingest_assertions import drain_work

ROOT = "/api/v1/snapshots"
REPOS = ROOT + "/repositories"
PASSWORD = "randomized-separate-repository-password"


@pytest.fixture
def admin(backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    monkeypatch.setitem(_overlay, "data_root", backup_env.root)
    monkeypatch.setitem(_overlay, "rustic_root", backup_env.root / "repositories")
    return backup_admin_headers(backup_env)


def _enroll(client: TestClient, headers: dict[str, str], mode: str = "create"):
    return client.post(
        REPOS,
        headers=headers,
        json={
            "name": "Daily",
            "mode": mode,
            "location": "disk",
            "password": PASSWORD,
            "confirmed": True,
        },
    )


def _job(client: TestClient, headers: dict[str, str], response) -> dict:
    assert response.status_code == 202, response.text
    drain_work()
    result = client.get("/api/v1/jobs/" + response.json()["job_id"], headers=headers)
    assert result.status_code == 200, result.text
    return result.json()


@pytest.fixture
def enrolled(
    client: TestClient, admin: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> str:
    monkeypatch.setattr(Rustic, "init", lambda self, repo: "1" * 64)
    job = _job(client, admin, _enroll(client, admin))
    assert job["state"] == "completed", job
    return job["result"]["repository_id"]


ADMIN_ROUTES = [
    ("GET", ""),
    ("POST", "/password"),
    ("POST", "/repositories"),
    ("PATCH", "/repositories/unknown"),
    ("DELETE", "/repositories/unknown"),
    ("GET", "/repositories/unknown/entries"),
    ("POST", "/repositories/unknown/verify"),
    ("POST", "/repositories/unknown/retention"),
    ("POST", "/repositories/unknown/unlock"),
    ("GET", "/exports"),
    ("GET", "/exports/x/download"),
    ("POST", "/exports/x/restore"),
]


class TestSnapshotAdministration:
    @pytest.mark.parametrize(("method", "path"), ADMIN_ROUTES)
    def test_requires_authentication(
        self, client: TestClient, admin: dict[str, str], method: str, path: str
    ) -> None:
        response = client.request(method, ROOT + path)
        assert response.status_code == 401, response.text

    @pytest.mark.parametrize(("method", "path"), ADMIN_ROUTES)
    def test_refuses_a_non_administrator(
        self, client: TestClient, backup_env: BackupEnv, method: str, path: str
    ) -> None:
        response = client.request(
            method, ROOT + path, headers=user_headers_in_env(backup_env)
        )
        assert response.status_code == 403, response.text

    def test_keeps_the_recovery_password_out_of_responses(
        self,
        client: TestClient,
        admin: dict[str, str],
        enrolled: str,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(Rustic, "version", lambda self: "0.12.1")
        response = client.get(ROOT, headers=admin)
        assert PASSWORD not in response.text
        item = response.json()["repositories"][0]
        assert item["id"] == enrolled
        assert item["enabled"]
        assert item["rustic_id"] == "1" * 64
        with backup_env.new_session() as session:
            raw = (
                session.connection()
                .execute(text("select password_secret from rustic_repositories"))
                .scalar_one()
            )
            assert raw.startswith("enc:v1:") and PASSWORD not in raw
        password = client.post(ROOT + "/password", headers=admin)
        assert password.headers["Cache-Control"] == "no-store"
        assert len(password.json()["password"]) >= 40

    def test_rejects_a_swapped_target_before_capture(
        self,
        client: TestClient,
        admin: dict[str, str],
        enrolled: str,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        root = backup_env.root / "repositories" / "disk"
        root.mkdir(exist_ok=True, parents=True)
        (root / "config").write_text("swapped")
        monkeypatch.setattr(Rustic, "identity", lambda self, repo: "2" * 64)
        job = _job(
            client,
            admin,
            client.post(
                f"{REPOS}/{enrolled}/create", headers=admin, json={"revision": 1}
            ),
        )
        assert job["state"] == "failed", job
        assert job["error"] == "rustic_repository_changed"
        assert (root / "config").read_text() == "swapped"

    def test_rejects_a_stale_disconnect(
        self, client: TestClient, admin: dict[str, str], enrolled: str
    ) -> None:
        path = f"{REPOS}/{enrolled}"
        response = client.patch(
            path,
            headers=admin,
            json={
                "revision": 1,
                "enabled": False,
                "automatic": False,
                "time_utc": "02:00",
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["revision"] == 2
        assert client.delete(path + "?revision=1", headers=admin).status_code == 409
        assert (
            client.post(
                path + "/create", headers=admin, json={"revision": 2}
            ).status_code
            == 409
        )
        assert client.delete(path + "?revision=2", headers=admin).status_code == 204

    @pytest.mark.parametrize("action", ["forget", "prune"])
    def test_requires_confirmation_for_each_cleanup(
        self, client: TestClient, admin: dict[str, str], enrolled: str, action: str
    ) -> None:
        body = {"action": action, "revision": 1, "daily": 7, "weekly": 4, "monthly": 12}
        url = f"{REPOS}/{enrolled}/retention"
        assert (
            client.post(
                url, headers=admin, json={**body, "token": "preview"}
            ).status_code
            == 422
        )
        assert (
            client.post(
                url, headers=admin, json={**body, "confirmed": True}
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"{REPOS}/{enrolled}/{action}", headers=admin, json={"revision": 1}
            ).status_code
            == 422
        )

    def test_claims_only_one_daily_snapshot(
        self, backup_env: BackupEnv, enrolled: str
    ) -> None:
        now = datetime(2026, 1, 1, 2, 0)
        with backup_env.new_session() as session:
            row = session.get(RusticRepository, enrolled)
            assert row
            row.automatic = True
            session.commit()
            assert jobs._due(session, enrolled, now)
            session.commit()
            assert not jobs._due(session, enrolled, now)
            tasks.pause_restored_jobs(session)
            session.commit()
            scheduled = session.exec(
                select(RusticTask).where(RusticTask.action == SnapshotAction.CREATE)
            ).one()
            assert scheduled.scheduled
            assert scheduled.state == SnapshotState.CANCELLED
            assert row.last_attempt_at == now

    def test_invalid_enrollment_never_echoes_the_password(
        self, client: TestClient, admin: dict[str, str]
    ) -> None:
        response = client.post(REPOS, headers=admin, json={"password": PASSWORD})
        assert response.status_code == 422
        assert PASSWORD not in response.text

    @pytest.mark.parametrize(
        "route", ["/api/v1/backups/test/restore", ROOT + "/exports/test/restore"]
    )
    def test_restore_refuses_a_busy_backup_without_waiting(
        self, client: TestClient, admin: dict[str, str], route: str
    ) -> None:
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        from app.runtime.maintenance import backup_operation_lock

        entered, release = Event(), Event()

        def hold():
            with backup_operation_lock:
                entered.set()
                return release.wait(timeout=5)

        with ThreadPoolExecutor(1) as pool:
            held = pool.submit(hold)
            assert entered.wait(timeout=5)
            try:
                response = client.post(route, headers=admin, json={"confirmed": True})
            finally:
                release.set()
            assert held.result()
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "backup_operation_in_progress"


CAPTURED_AT = datetime(2026, 1, 1, 2, 0)


def _prepared_export() -> str:
    """An export of the vault as it is now, published as its preparation leaves it."""
    archive = Path(creation.create_backup().path)
    with exports.workspace() as workspace:
        workspace.archive.write_bytes(archive.read_bytes())
        return workspace.publish(
            snapshot_id="5" * 64, manifest_sha256="6" * 64, captured_at=CAPTURED_AT
        ).id


class TestPreparedExports:
    @pytest.mark.parametrize("export_id", ["0", "0" * 32], ids=["invalid", "unknown"])
    @pytest.mark.parametrize("prepared", [False, True], ids=["empty", "another-export"])
    def test_missing_download_leaves_the_backup_directory_untouched(
        self,
        client: TestClient,
        admin: dict[str, str],
        backup_env: BackupEnv,
        export_id: str,
        prepared: bool,
    ) -> None:
        if prepared:
            _prepared_export()
        before = set(backup_env.backup_dir.rglob("*"))

        response = client.get(f"{ROOT}/exports/{export_id}/download", headers=admin)

        assert response.status_code == 404, response.text
        assert set(backup_env.backup_dir.rglob("*")) == before

    def test_refuses_a_redirected_export_directory(
        self, client: TestClient, admin: dict[str, str], backup_env: BackupEnv
    ) -> None:
        (backup_env.backup_dir / ".rustic-exports").symlink_to(backup_env.root)

        response = client.get(f"{ROOT}/exports/{'0' * 32}/download", headers=admin)

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "rustic_export_location_unsafe"

    def test_refuses_a_visitor(self, client: TestClient, admin: dict[str, str]) -> None:
        _prepared_export()

        response = client.get(ROOT + "/exports")

        assert response.status_code == 401, response.text

    def test_describes_an_export_with_its_repository(
        self,
        client: TestClient,
        admin: dict[str, str],
        enrolled: str,
        backup_env: BackupEnv,
    ) -> None:
        export_id = _prepared_export()
        with backup_env.new_session() as session:
            session.add(
                RusticTask(
                    id="export-task",
                    run_id="7" * 32,
                    repository_id=enrolled,
                    target="8" * 64,
                    revision=1,
                    action=SnapshotAction.EXPORT,
                    state=SnapshotState.COMPLETED,
                    snapshot_id="5" * 64,
                    export_id=export_id,
                )
            )
            session.commit()
        export = exports.load(export_id)

        response = client.get(ROOT + "/exports", headers=admin)

        assert response.status_code == 200, response.text
        assert response.json() == [
            {
                "export_id": export_id,
                "snapshot_id": "5" * 64,
                "repository_name": "Daily",
                "created_at": "2026-01-01T02:00:00",
                "size_bytes": export.path.stat().st_size,
                "expires_at": export.model_dump(mode="json")["expires_at"],
                "interrupted": False,
            }
        ]

    @pytest.mark.parametrize("after", [False, True], ids=["before-swap", "after-swap"])
    def test_lets_an_administrator_finish_an_interrupted_restore(
        self,
        client: TestClient,
        admin: dict[str, str],
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        after: bool,
    ) -> None:
        seed_model_with_blob(backup_env, name="Bracket", content=b"solid bracket\n")
        export_id = _prepared_export()
        seed_model_with_blob(backup_env, name="Later", content=b"later\n")
        swap = snapshot.restore_database_from_path

        def die(database: Path) -> None:
            if after:
                swap(database)
            raise KeyboardInterrupt

        with monkeypatch.context() as dying:
            dying.setattr(snapshot, "restore_database_from_path", die)
            with pytest.raises(KeyboardInterrupt):
                recovery.restore_export(export_id)
        maintenance.reset_for_tests()
        assert inspect_restore_recovery()

        login = client.post(
            "/api/v1/auth/login",
            json={"username": "backup-admin", "password": "Password123"},
        )
        assert login.status_code == 200, login.text
        headers = {"Authorization": "Bearer " + login.json()["access_token"]}
        (offer,) = client.get(ROOT + "/exports", headers=headers).json()
        assert (offer["export_id"], offer["interrupted"]) == (export_id, True)
        assert offer["repository_name"] is None
        url = f"{ROOT}/exports/{export_id}/restore"
        assert client.post(url, headers=headers, json={}).status_code == 422
        assert maintenance.restore_in_progress()

        restored = client.post(url, headers=headers, json={"confirmed": True})

        assert restored.status_code == 200, restored.text
        assert read_model_names(backup_env) == ["Bracket"]
        assert not maintenance.restore_in_progress()
        assert recovery.offered_exports() == []
