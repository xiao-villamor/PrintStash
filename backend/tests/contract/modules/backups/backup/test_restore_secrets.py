"""Where credentials go after a restore that could not read the ones in its archive.

The archive names hosts. The environment, and Amazon's default lookup, hold secrets
that belong to other hosts. A local host stands for the one an archive names and records
every request, so a test can prove that none carried a secret, or that none arrived.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from contextlib import suppress
from enum import StrEnum

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.config import _overlay, settings
from app.modules.administration import runtime_config
from app.modules.backups.backup import creation, restore, targets
from app.modules.identity import oidc
from app.modules.storage.storage_backend.runtime import create_backend
from tests.factories import build_printer, build_system_config
from tests.fakes.recording_http import RecordingHost, recording_host
from tests.integration._backup_harness import BackupEnv, backup_admin_headers
from tests.integration._lost_key import lose_the_installation


def _restore_elsewhere(env: BackupEnv, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Restore on a new installation, and say which kinds of credential it lost."""
    backup = creation.create_backup()
    lose_the_installation(env, monkeypatch)
    result = restore.restore_backup(backup.id)
    return [entry["kind"] for entry in result["lost_credentials"]]


class Service(StrEnum):
    SIGN_IN = "sign_in_provider"
    STORAGE = "storage"
    BACKUP = "backup_storage"


ENVIRONMENT = {
    Service.SIGN_IN: {"oidc_client_secret": "env-oidc-secret"},
    Service.STORAGE: {"s3_access_key": "env-access", "s3_secret_key": "env-secret"},
    Service.BACKUP: {
        "backup_s3_access_key": "env-access",
        "backup_s3_secret_key": "env-secret",
    },
}
SENT = {
    Service.SIGN_IN: "client_secret=env-oidc-secret",
    Service.STORAGE: "Credential=env-access/",
    Service.BACKUP: "Credential=env-access/",
}
SERVICES = pytest.mark.parametrize("service", list(Service))


def _target(service: Service, url: str) -> dict[str, object]:
    """What an earlier release stored for a service at ``url``, without its secret."""
    match service:
        case Service.SIGN_IN:
            return {
                "oidc_enabled": True,
                "oidc_issuer_url": url,
                "oidc_client_id": "printstash",
                "oidc_allow_insecure_http": True,
            }
        case Service.STORAGE:
            return {
                "storage_backend": "s3",
                "s3_bucket": "vault",
                "s3_endpoint_url": url,
                "s3_region": "eu-west-1",
                "s3_root": "PrintStash",
            }
        case Service.BACKUP:
            return {
                "backup_s3_bucket": "vault",
                "backup_s3_endpoint_url": url,
                "backup_s3_region": "eu-west-1",
            }


def _set_environment(
    monkeypatch: pytest.MonkeyPatch, values: dict[str, object]
) -> None:
    for name, value in values.items():
        monkeypatch.setattr(settings.frozen, name, value)


def _use(env: BackupEnv, service: Service) -> None:
    """Start the server on its database and let it reach the service."""
    with env.new_session() as session:
        runtime_config.apply_overlay(session)
    _reach(service)


def _reach(service: Service) -> None:
    with suppress(Exception):
        match service:
            case Service.SIGN_IN:
                asyncio.run(oidc.exchange_code("code", "http://me/cb", "v", "n"))
            case Service.STORAGE:
                create_backend("s3").ensure_setup()
            case Service.BACKUP:
                target = targets.configured_s3_target()
                assert target is not None
                target.client.list_objects_v2(Bucket=target.bucket)


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> Generator[RecordingHost]:
    """The host an archive names. Amazon's own default credentials are present."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "ambient-access")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "ambient-secret")
    with recording_host() as recording:
        yield recording


class TestEnvironmentCredentials:
    """A secret from the environment only goes where this server already sent it."""

    @SERVICES
    @pytest.mark.parametrize("stored", [True, False], ids=["lost", "never_stored"])
    def test_never_reach_a_host_only_the_archive_names(
        self,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        host: RecordingHost,
        service: Service,
        stored: bool,
    ) -> None:
        secrets = dict.fromkeys(ENVIRONMENT[service], "archived") if stored else {}
        with backup_env.new_session() as session:
            build_system_config(
                session, jwt_secret="signing", **_target(service, host.url), **secrets
            )
        _set_environment(monkeypatch, ENVIRONMENT[service])

        lost = _restore_elsewhere(backup_env, monkeypatch)
        _use(backup_env, service)

        assert host.requests == []
        assert lost == [service]

    @pytest.mark.parametrize("service", [Service.STORAGE, Service.BACKUP])
    @pytest.mark.parametrize("stored", [True, False], ids=["lost", "never_stored"])
    def test_never_become_the_default_ones_of_amazon(
        self,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        host: RecordingHost,
        service: Service,
        stored: bool,
    ) -> None:
        secrets = dict.fromkeys(ENVIRONMENT[service], "archived") if stored else {}
        with backup_env.new_session() as session:
            build_system_config(
                session, jwt_secret="signing", **_target(service, host.url), **secrets
            )

        lost = _restore_elsewhere(backup_env, monkeypatch)
        _use(backup_env, service)

        assert host.requests == []
        assert lost == [service]

    @pytest.mark.parametrize("service", [Service.STORAGE, Service.BACKUP])
    def test_never_complete_half_of_an_archived_pair(
        self,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        host: RecordingHost,
        service: Service,
    ) -> None:
        access_key = next(iter(ENVIRONMENT[service]))
        with backup_env.new_session() as session:
            build_system_config(
                session, jwt_secret="signing", **_target(service, host.url)
            )
            session.connection().execute(
                text(f"UPDATE system_config SET {access_key} = 'before-encryption'")
            )
            session.commit()
        _set_environment(monkeypatch, ENVIRONMENT[service])

        lost = _restore_elsewhere(backup_env, monkeypatch)
        _use(backup_env, service)

        assert host.requests == []
        assert lost == [service]

    @SERVICES
    def test_do_not_trust_a_host_because_it_was_restored_before(
        self,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        host: RecordingHost,
        service: Service,
    ) -> None:
        secrets = dict.fromkeys(ENVIRONMENT[service], "archived")
        with backup_env.new_session() as session:
            build_system_config(session, **_target(service, host.url), **secrets)
        backup = creation.create_backup()
        lose_the_installation(backup_env, monkeypatch)
        _set_environment(monkeypatch, ENVIRONMENT[service])
        restore.restore_backup(backup.id)

        restore.restore_backup(backup.id)
        _use(backup_env, service)

        assert host.requests == []

    @SERVICES
    @pytest.mark.parametrize("key_kept", [True, False], ids=["same_key", "another_key"])
    def test_still_work_after_a_server_restores_its_own_archive(
        self,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        host: RecordingHost,
        service: Service,
        key_kept: bool,
    ) -> None:
        with backup_env.new_session() as session:
            build_system_config(session, **_target(service, host.url))
            build_printer(session, "Voron", api_key="moonraker-key")
        _set_environment(monkeypatch, ENVIRONMENT[service])
        backup = creation.create_backup()
        with backup_env.new_session() as session:
            session.connection().execute(text("UPDATE printers SET api_key = NULL"))
            session.commit()
        if not key_kept:
            monkeypatch.setitem(_overlay, "secrets_key", "another-key")

        result = restore.restore_backup(backup.id)
        _use(backup_env, service)

        assert host.received(SENT[service])
        assert service not in {entry["kind"] for entry in result["lost_credentials"]}

    @SERVICES
    def test_replace_a_lost_one_for_the_host_the_environment_names(
        self,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        host: RecordingHost,
        service: Service,
    ) -> None:
        secrets = dict.fromkeys(ENVIRONMENT[service], "archived")
        with backup_env.new_session() as session:
            build_system_config(session, **_target(service, host.url), **secrets)
        assert _restore_elsewhere(backup_env, monkeypatch) == [service]

        named = {
            name: value
            for name, value in _target(service, host.url).items()
            if name not in {"storage_backend", "s3_root"}
        }
        _set_environment(monkeypatch, named | ENVIRONMENT[service])
        _use(backup_env, service)

        assert host.received(SENT[service])

    @pytest.mark.parametrize("service", [Service.SIGN_IN, Service.BACKUP])
    @pytest.mark.parametrize(
        ("entered", "sent"),
        [("typed", "typed"), ("", "env-")],
        ids=["entered", "confirmed"],
    )
    def test_are_used_once_an_administrator_decides(
        self,
        app: FastAPI,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        host: RecordingHost,
        service: Service,
        entered: str,
        sent: str,
    ) -> None:
        secrets = dict.fromkeys(ENVIRONMENT[service], "archived")
        with backup_env.new_session() as session:
            build_system_config(session, **_target(service, host.url), **secrets)
        _set_environment(monkeypatch, ENVIRONMENT[service])
        _restore_elsewhere(backup_env, monkeypatch)
        _use(backup_env, service)
        assert host.requests == []

        client = TestClient(app, headers=backup_admin_headers(backup_env))
        response = client.put(
            "/api/v1/config", json=dict.fromkeys(ENVIRONMENT[service], entered)
        )
        _reach(service)

        assert response.status_code == 200, response.text
        assert host.received(sent)

    @SERVICES
    def test_are_not_shown_as_saved_while_withheld(
        self,
        app: FastAPI,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        host: RecordingHost,
        service: Service,
    ) -> None:
        secrets = dict.fromkeys(ENVIRONMENT[service], "archived")
        with backup_env.new_session() as session:
            build_system_config(session, **_target(service, host.url), **secrets)
        _set_environment(monkeypatch, ENVIRONMENT[service])

        _restore_elsewhere(backup_env, monkeypatch)
        client = TestClient(app, headers=backup_admin_headers(backup_env))
        shown = client.get("/api/v1/config").json()

        assert [shown[f"has_{name}"] for name in ENVIRONMENT[service]] == [
            False for _ in ENVIRONMENT[service]
        ]
