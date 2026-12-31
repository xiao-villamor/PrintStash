"""The storage facts the interface asks for, and who may read or change them.

Only administrators can bind independence evidence to current targets. Every
signed-in account can read whether the Vault accepts new files, because an
upgrade can leave uploads blocked until an administrator confirms the roots.
"""

from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.db.models import StorageFailureDomainDeclaration
from app.modules.administration import runtime_config
from app.modules.storage.storage_backend.contracts import StorageConfigurationError
from app.modules.storage.storage_backend.runtime import get_backend, init_backend
from tests._env import use_local_storage
from tests.factories import bearer, build_user
from tests.integration.conftest import UserHeaders

MARKER = ".printstash-storage-root.json"
WRITE_STATE = "/api/v1/storage/write-state"


@pytest.fixture
def custom_backup_target(client: TestClient, db_session: Session):
    headers = bearer(
        build_user(db_session, "domain-admin", superuser=True), scope="admin"
    )
    response = client.post(
        "/api/v1/storage-connections",
        headers=headers,
        json={
            "name": "Independent replica",
            "kind": "s3",
            "purpose": "backup",
            "configuration": {
                "provider": "s3_self_hosted",
                "bucket": "backup",
                "endpoint_url": "https://offsite.example.test",
                "region": "us-east-1",
                "root": "archive",
                "addressing_style": "path",
            },
            "secrets": {"access_key": "example-key", "secret_key": "example-secret"},
        },
    )
    assert response.status_code == 201, response.text
    targets = client.get("/api/v1/storage/targets", headers=headers)
    assert targets.status_code == 200, targets.text
    assert "example-secret" not in targets.text
    target = next(
        item for item in targets.json() if item["name"] == "Independent replica"
    )
    return headers, target


class TestFailureDomainAdministration:
    def test_declaration_is_bound_to_the_selected_target(
        self, client: TestClient, db_session: Session, custom_backup_target
    ) -> None:
        headers, target = custom_backup_target
        path = f"/api/v1/storage/targets/{target['target_ref']}/failure-domain"
        assert target["evidence"] is None

        declared = client.put(
            path, headers=headers, json={"failure_domain": "off-site"}
        )

        assert declared.status_code == 200, declared.text
        db_session.expire_all()
        row = db_session.get(StorageFailureDomainDeclaration, target["target_ref"])
        assert row is not None and row.failure_domain == "off-site"
        current = client.get("/api/v1/storage/targets", headers=headers).json()
        evidence = next(
            item["evidence"]
            for item in current
            if item["target_ref"] == target["target_ref"]
        )
        assert evidence["target"] == target["identity"]
        assert evidence["declaration_revision"] == declared.json()["revision"]

    def test_editing_a_declaration_changes_its_revision(
        self, client: TestClient, custom_backup_target
    ) -> None:
        headers, target = custom_backup_target
        path = f"/api/v1/storage/targets/{target['target_ref']}/failure-domain"
        first = client.put(path, headers=headers, json={"failure_domain": "off-site"})

        changed = client.put(
            path, headers=headers, json={"failure_domain": "shared-site"}
        )

        assert changed.status_code == 200, changed.text
        assert changed.json()["failure_domain"] == "shared-site"
        assert changed.json()["revision"] != first.json()["revision"]

    def test_withdrawal_is_idempotent(
        self, client: TestClient, custom_backup_target
    ) -> None:
        headers, target = custom_backup_target
        path = f"/api/v1/storage/targets/{target['target_ref']}/failure-domain"
        assert (
            client.put(
                path, headers=headers, json={"failure_domain": "off-site"}
            ).status_code
            == 200
        )

        assert client.delete(path, headers=headers).status_code == 200
        assert client.delete(path, headers=headers).status_code == 200
        current = client.get("/api/v1/storage/targets", headers=headers).json()
        assert (
            next(
                item for item in current if item["target_ref"] == target["target_ref"]
            )["evidence"]
            is None
        )

    @pytest.mark.parametrize(
        "method,path,body",
        [
            ("get", "/api/v1/storage/targets", None),
            (
                "put",
                "/api/v1/storage/targets/unknown/failure-domain",
                {"failure_domain": "off-site"},
            ),
            ("delete", "/api/v1/storage/targets/unknown/failure-domain", None),
        ],
    )
    def test_members_cannot_administer_failure_domains(
        self,
        client: TestClient,
        db_session: Session,
        method: str,
        path: str,
        body: dict | None,
    ) -> None:
        headers = bearer(build_user(db_session, "domain-member"))

        response = client.request(method, path, headers=headers, json=body)

        assert response.status_code == 403
        assert not db_session.exec(select(StorageFailureDomainDeclaration)).all()

    def test_rejects_a_stale_target_reference(
        self, client: TestClient, custom_backup_target
    ) -> None:
        headers, _ = custom_backup_target

        response = client.put(
            "/api/v1/storage/targets/stale/failure-domain",
            headers=headers,
            json={"failure_domain": "off-site"},
        )

        assert response.status_code == 409
        assert response.json()["detail"] == "storage_target_changed"

    def test_cannot_override_a_provider_domain(
        self, client: TestClient, custom_backup_target
    ) -> None:
        headers, _ = custom_backup_target
        targets = client.get("/api/v1/storage/targets", headers=headers).json()
        vault = next(item for item in targets if item["role"] == "vault")

        response = client.put(
            f"/api/v1/storage/targets/{vault['target_ref']}/failure-domain",
            headers=headers,
            json={"failure_domain": "different"},
        )

        assert response.status_code == 409
        assert response.json()["detail"] == "storage_failure_domain_provider_defined"


class TestStorageWriteState:
    """A v0.12 installation keeps previews in a root nothing can prove is its own."""

    @pytest.fixture
    def upgraded_roots(self, tmp_path: Path, db_session: Session) -> Path:
        runtime_config.ensure_storage_identity(db_session)
        use_local_storage(tmp_path)
        (tmp_path / "thumbs" / MARKER).unlink()
        init_backend()
        return tmp_path

    @staticmethod
    def _enroll(client: TestClient, headers: dict[str, str]) -> None:
        response = client.post(
            "/api/v1/config/storage-roots/enroll",
            headers=headers,
            json={"role": "thumb", "confirm": True},
        )
        assert response.status_code == 200, response.text

    @staticmethod
    def _state(client: TestClient, headers: dict[str, str]) -> str:
        response = client.get(WRITE_STATE, headers=headers)
        assert response.status_code == 200, response.text
        return response.json()["state"]

    def test_requires_an_account(self, client: TestClient) -> None:
        assert client.get(WRITE_STATE).status_code == 401

    def test_an_unconfirmed_root_is_reported_before_any_upload(
        self, client: TestClient, auth_headers: dict[str, str], upgraded_roots: Path
    ) -> None:
        assert self._state(client, auth_headers) == "roots_unconfirmed"
        with pytest.raises(StorageConfigurationError, match="storage_write_unverified"):
            get_backend().create_bytes(b"x", str(upgraded_roots / "files" / "new.stl"))

    def test_a_confirmed_root_waits_for_a_restart(
        self, client: TestClient, auth_headers: dict[str, str], upgraded_roots: Path
    ) -> None:
        self._enroll(client, auth_headers)

        assert self._state(client, auth_headers) == "restart_pending"
        with pytest.raises(StorageConfigurationError, match="storage_write_unverified"):
            get_backend().create_bytes(b"x", str(upgraded_roots / "files" / "new.stl"))

    def test_a_restart_after_confirming_accepts_files(
        self, client: TestClient, auth_headers: dict[str, str], upgraded_roots: Path
    ) -> None:
        self._enroll(client, auth_headers)

        init_backend()

        assert self._state(client, auth_headers) == "ready"
        destination = upgraded_roots / "files" / "new.stl"
        get_backend().create_bytes(b"x", str(destination))
        assert destination.read_bytes() == b"x"

    @pytest.mark.parametrize(
        "marker",
        ['{"format":1,"installation":"another","role":"thumb"}', "not json"],
        ids=["another-installation", "unreadable"],
    )
    def test_a_root_that_cannot_be_confirmed_is_blocked(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        upgraded_roots: Path,
        marker: str,
    ) -> None:
        (upgraded_roots / "thumbs" / MARKER).write_text(marker, encoding="utf-8")

        assert self._state(client, auth_headers) == "blocked"

    def test_a_missing_folder_is_blocked(
        self, client: TestClient, auth_headers: dict[str, str], upgraded_roots: Path
    ) -> None:
        (upgraded_roots / "thumbs").rmdir()

        assert self._state(client, auth_headers) == "blocked"

    @pytest.mark.parametrize("folder", ["files", "thumbs"])
    def test_a_disk_lost_while_running_is_never_offered_for_confirmation(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        tmp_path: Path,
        db_session: Session,
        folder: str,
    ) -> None:
        runtime_config.ensure_storage_identity(db_session)
        use_local_storage(tmp_path)
        init_backend()
        assert self._state(client, auth_headers) == "ready"

        (tmp_path / folder).rename(tmp_path / "unmounted")
        (tmp_path / folder).mkdir()

        assert self._state(client, auth_headers) == "blocked"

    def test_a_lost_preview_disk_is_reported_although_files_are_still_stored(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        tmp_path: Path,
        db_session: Session,
    ) -> None:
        runtime_config.ensure_storage_identity(db_session)
        use_local_storage(tmp_path)
        init_backend()
        (tmp_path / "thumbs" / MARKER).unlink()

        destination = tmp_path / "files" / "new.stl"
        get_backend().create_bytes(b"x", str(destination))

        assert destination.read_bytes() == b"x"
        assert self._state(client, auth_headers) == "blocked"

    def test_an_unconfirmed_data_root_is_reported(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        tmp_path: Path,
        db_session: Session,
    ) -> None:
        runtime_config.ensure_storage_identity(db_session)
        use_local_storage(tmp_path)
        (tmp_path / "files" / MARKER).unlink()
        init_backend()

        assert self._state(client, auth_headers) == "roots_unconfirmed"

    def test_storage_without_safe_writes_is_blocked(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        upgraded_roots: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._enroll(client, auth_headers)
        backend = init_backend()
        monkeypatch.setattr(
            backend,
            "_capabilities",
            replace(backend.capabilities, conditional_create=False),
        )

        assert self._state(client, auth_headers) == "blocked"

    def test_a_member_learns_only_the_state(
        self, client: TestClient, user_headers: UserHeaders, upgraded_roots: Path
    ) -> None:
        response = client.get(WRITE_STATE, headers=user_headers("member"))

        assert response.json() == {"state": "roots_unconfirmed"}

    def test_health_stops_offering_a_root_once_confirmed(
        self, client: TestClient, auth_headers: dict[str, str], upgraded_roots: Path
    ) -> None:
        def storage() -> dict:
            body = client.get("/api/v1/health/details", headers=auth_headers).json()
            return body["components"]["storage"]

        before = storage()
        self._enroll(client, auth_headers)
        after = storage()

        assert before["diagnostics"]["root_bindings"] == {"thumb": "binding_missing"}
        assert after["diagnostics"]["root_bindings"] == {}
        assert after["write_state"] == "restart_pending"
