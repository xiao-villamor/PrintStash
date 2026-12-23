"""Where credentials go after a restore whose archive does not bring them all.

The archive names hosts. The environment, and Amazon's default lookup, hold secrets
that belong to other hosts. A local host stands for the one an archive names and records
every request, so a test can prove that none carried a secret, or that none arrived.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import select

from app.core.config import _overlay, settings
from app.db.models import SystemConfig
from app.modules.administration import runtime_config, withheld_secrets
from app.modules.backups.backup import creation, restore, targets
from app.modules.identity import oidc
from app.modules.storage.storage_backend.runtime import create_backend
from tests.factories import build_printer, build_system_config
from tests.fakes.recording_http import RecordingHost, recording_host
from tests.integration._backup_harness import BackupEnv, backup_admin_headers
from tests.integration._lost_key import lose_the_installation


def _restore(backup_id: str) -> list[str]:
    """Restore, and say which kinds of credential have to be entered again."""
    result = restore.restore_backup(backup_id)
    return [entry["kind"] for entry in result["lost_credentials"]]


def _restore_elsewhere(
    env: BackupEnv, monkeypatch: pytest.MonkeyPatch, *, key_kept: bool = False
) -> list[str]:
    """Restore the current server on a new installation."""
    backup = creation.create_backup()
    lose_the_installation(env, monkeypatch, key_kept=key_kept)
    return _restore(backup.id)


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
OWN = {
    Service.SIGN_IN: "client_secret={}",
    Service.STORAGE: "Credential={}/",
    Service.BACKUP: "Credential={}/",
}
SERVICES = pytest.mark.parametrize("service", list(Service))


@dataclass(frozen=True)
class Archive:
    """What an archive that names a host holds, and whether its key is here."""

    secret: bool
    signing_secret: bool = True
    key_kept: bool = False

    def fill(self, env: BackupEnv, service: Service, url: str) -> None:
        stored: dict[str, object] = {}
        if self.secret:
            stored |= dict.fromkeys(ENVIRONMENT[service], "archived")
        if self.signing_secret:
            stored["jwt_secret"] = "signing"
        with env.new_session() as session:
            build_system_config(session, **_target(service, url), **stored)


INCOMPLETE = pytest.mark.parametrize(
    "archive",
    [
        pytest.param(Archive(secret=True), id="lost"),
        pytest.param(Archive(secret=False), id="never_stored"),
        pytest.param(
            Archive(secret=False, signing_secret=False), id="nothing_encrypted"
        ),
        pytest.param(Archive(secret=False, key_kept=True), id="right_key"),
    ],
)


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


def _address(service: Service, url: str) -> dict[str, object]:
    """The part of a target that an administrator can also set in the environment."""
    return {
        name: value
        for name, value in _target(service, url).items()
        if name not in {"storage_backend", "s3_root"}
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
    """A secret from the environment only goes where this server already sent it.

    Every archive names a host, and none brings all that the host asks for.
    """

    @SERVICES
    @INCOMPLETE
    def test_never_reach_a_host_only_the_archive_names(
        self,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        host: RecordingHost,
        service: Service,
        archive: Archive,
    ) -> None:
        archive.fill(backup_env, service, host.url)
        _set_environment(monkeypatch, ENVIRONMENT[service])

        lost = _restore_elsewhere(backup_env, monkeypatch, key_kept=archive.key_kept)
        _use(backup_env, service)

        assert host.requests == []
        assert lost == [service]

    @pytest.mark.parametrize("service", [Service.STORAGE, Service.BACKUP])
    @INCOMPLETE
    def test_never_become_the_default_ones_of_amazon(
        self,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        host: RecordingHost,
        service: Service,
        archive: Archive,
    ) -> None:
        archive.fill(backup_env, service, host.url)

        lost = _restore_elsewhere(backup_env, monkeypatch, key_kept=archive.key_kept)
        _use(backup_env, service)

        assert host.requests == []
        assert lost == [service]

    @pytest.mark.parametrize("service", [Service.STORAGE, Service.BACKUP])
    @pytest.mark.parametrize(
        "restored_before", [False, True], ids=["first_restore", "restored_again"]
    )
    def test_of_an_amazon_role_reach_the_host_the_environment_names(
        self,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        host: RecordingHost,
        service: Service,
        restored_before: bool,
    ) -> None:
        Archive(secret=False).fill(backup_env, service, host.url)
        backup = creation.create_backup()
        lose_the_installation(backup_env, monkeypatch)
        if restored_before:
            assert _restore(backup.id) == [service]
        _set_environment(monkeypatch, _address(service, host.url))

        lost = _restore(backup.id)
        _use(backup_env, service)

        assert host.received("Credential=ambient-access/")
        assert lost == []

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

    @pytest.mark.parametrize("service", [Service.STORAGE, Service.BACKUP])
    def test_never_reach_an_endpoint_archived_without_its_bucket(
        self,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        host: RecordingHost,
        service: Service,
    ) -> None:
        Archive(secret=False).fill(backup_env, service, host.url)
        bucket = f"{'backup_' * (service is Service.BACKUP)}s3_bucket"
        self._save(backup_env, {bucket: None})
        assert _restore_elsewhere(backup_env, monkeypatch) == []

        _set_environment(monkeypatch, {bucket: "vault"} | ENVIRONMENT[service])
        _use(backup_env, service)

        assert host.requests == []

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
    def test_do_not_join_a_pair_an_earlier_archive_brought(
        self,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        host: RecordingHost,
        service: Service,
    ) -> None:
        Archive(secret=False).fill(backup_env, service, host.url)
        without_secret = creation.create_backup()
        self._save(backup_env, dict.fromkeys(ENVIRONMENT[service], "archived"))
        complete = creation.create_backup()
        lose_the_installation(backup_env, monkeypatch, key_kept=True)
        _set_environment(monkeypatch, ENVIRONMENT[service])
        assert _restore(complete.id) == []

        lost = _restore(without_secret.id)
        _use(backup_env, service)

        assert not host.received(SENT[service])
        assert host.received(OWN[service].format("archived"))
        assert lost == []

    @SERVICES
    @pytest.mark.parametrize("stored", [True, False], ids=["lost", "never_stored"])
    def test_do_not_replace_the_one_this_server_saved_for_the_host(
        self,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        host: RecordingHost,
        service: Service,
        stored: bool,
    ) -> None:
        Archive(secret=stored).fill(backup_env, service, host.url)
        backup = creation.create_backup()
        if stored:
            self._save(backup_env, dict.fromkeys(["jwt_secret", *ENVIRONMENT[service]]))
            monkeypatch.setitem(_overlay, "secrets_key", "another-key")
        self._save(backup_env, dict.fromkeys(ENVIRONMENT[service], "saved-here"))
        _set_environment(monkeypatch, ENVIRONMENT[service])

        lost = _restore(backup.id)
        _use(backup_env, service)

        assert not host.received(SENT[service])
        assert host.received(OWN[service].format("saved-here"))
        assert lost == []

    @SERVICES
    def test_do_not_replace_an_unreadable_one_this_server_saved(
        self,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        host: RecordingHost,
        service: Service,
    ) -> None:
        Archive(secret=True).fill(backup_env, service, host.url)
        backup = creation.create_backup()
        monkeypatch.setitem(_overlay, "secrets_key", "another-key")
        _set_environment(monkeypatch, ENVIRONMENT[service])

        lost = _restore(backup.id)
        _use(backup_env, service)

        assert host.requests == []
        assert lost == [service]

    @SERVICES
    @pytest.mark.parametrize("key_kept", [True, False], ids=["same_key", "another_key"])
    def test_stay_withheld_in_a_backup_taken_after_the_restore(
        self,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        host: RecordingHost,
        service: Service,
        key_kept: bool,
    ) -> None:
        Archive(secret=True).fill(backup_env, service, host.url)
        _set_environment(monkeypatch, ENVIRONMENT[service])
        assert _restore_elsewhere(backup_env, monkeypatch) == [service]

        lost = _restore_elsewhere(backup_env, monkeypatch, key_kept=key_kept)
        _use(backup_env, service)

        assert host.requests == []
        assert lost == [service]

    def test_leave_a_sign_in_that_never_had_a_secret_connected(
        self,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        host: RecordingHost,
    ) -> None:
        Archive(secret=False).fill(backup_env, Service.SIGN_IN, host.url)

        lost = _restore_elsewhere(backup_env, monkeypatch)
        _use(backup_env, Service.SIGN_IN)

        assert host.received("code_verifier=v")
        assert not host.received("client_secret")
        assert lost == []

    @staticmethod
    def _save(env: BackupEnv, values: dict[str, str | None]) -> None:
        with env.new_session() as session:
            config = session.exec(select(SystemConfig)).one()
            for name, value in values.items():
                setattr(config, name, value)
            session.add(config)
            session.commit()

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

        _set_environment(
            monkeypatch, _address(service, host.url) | ENVIRONMENT[service]
        )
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


class TestConfigurationReload:
    def test_a_withheld_host_is_never_read_with_the_secrets_of_the_environment(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for name, value in ENVIRONMENT[Service.BACKUP].items():
            monkeypatch.setattr(settings.frozen, name, value)
        with backup_env.new_session() as session:
            build_system_config(
                session,
                **_target(Service.BACKUP, "http://archive.invalid"),
                **dict.fromkeys(ENVIRONMENT[Service.BACKUP], withheld_secrets.WITHHELD),
            )
        reads: list[Future[targets.S3Configuration]] = []
        overlay = withheld_secrets.overlay

        with ThreadPoolExecutor() as readers, backup_env.new_session() as session:

            def read_before_the_host_is_blanked(
                service: withheld_secrets.Service, config: SystemConfig
            ) -> dict[str, object]:
                reads.append(readers.submit(targets.s3_configuration))
                wait(reads, timeout=0.2)
                return overlay(service, config)

            monkeypatch.setattr(
                withheld_secrets, "overlay", read_before_the_host_is_blanked
            )
            runtime_config.apply_overlay(session)

        assert len(reads) == len(withheld_secrets.SERVICES)
        assert {read.result()[1] for read in reads} == {""}
