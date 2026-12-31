"""A restore without the key of the archive leaves a database that can be used.

An archive holds credentials encrypted with a key it does not hold. When the whole
installation is lost, that key is lost too. Each test fills a vault, takes a backup,
changes the key as a new installation would, and reads what the restore left: the files
and rows come back, nothing unreadable stays, and what a person has to enter again is
named.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import select

from app.core.config import DEFAULT_JWT_SECRET, _overlay, settings
from app.core.secrets import decrypt_secret
from app.db.models import (
    AuditLog,
    ExternalLibrary,
    LibrarySourceKind,
    NotificationChannel,
    PrinterProvider,
    StorageConnectionPurpose,
    SystemConfig,
    TelegramBot,
    User,
    VaultMigrationRun,
)
from app.db.models.cameras import CameraKind, PrinterCamera
from app.db.models.energy import EnergyConnection, EnergyCredential
from app.db.models.rustic import RepositoryState, RusticRepository
from app.modules.administration import runtime_config
from app.modules.backups.backup import (
    creation,
    restore,
    restore_journal,
    snapshot,
)
from app.modules.notifications import bot_chats
from app.runtime.maintenance import RestoreConflictError
from tests.factories import (
    build_printer,
    build_storage_connection,
    build_system_config,
    build_telegram_bot,
    build_telegram_chat,
    build_user,
)
from tests.factories.credentials import (
    build_energy_connection,
    build_every_secret,
    build_printer_camera,
    build_rustic_repository,
)
from tests.factories.vault_migrations import build_vault_migration
from tests.fakes.telegram_bot import USERNAME
from tests.integration._backup_harness import (
    BackupEnv,
    archive_from_revision,
    backup_admin_headers,
    change_archived_database,
    read_model_names,
    seed_model_with_blob,
)
from tests.integration._lost_key import ENCRYPTED, lose_the_installation

BEFORE_CAMERAS = "be5cd8cdd20b"
BUCKET = {
    "provider": "s3",
    "bucket": "vault",
    "endpoint_url": "https://s3.invalid",
    "region": "eu-west-1",
    "root": "PrintStash",
}
NAS = {
    "provider": "sftp",
    "host": "nas.invalid",
    "username": "vault",
    "host_key": "nas.invalid ssh-ed25519 AAAATEST",
    "root": "models",
}
KEYS = {"access_key": "typed-access", "secret_key": "typed-secret"}
Rows = dict[tuple[str, str], list[str | None]]


def _stored(env: BackupEnv) -> Rows:
    with env.new_session() as session:
        return {
            (table, column): list(
                session.connection()
                .execute(text(f"SELECT {column} FROM {table}"))
                .scalars()
            )
            for table, column in ENCRYPTED
        }


def _fill(env: BackupEnv) -> None:
    seed_model_with_blob(env, name="Widget", content=b"solid w\n")
    with env.new_session() as session:
        build_every_secret(session, build_user(session, "ana"))


@dataclass(frozen=True)
class Restored:
    """A vault restored under another key, as its administrator sees it."""

    env: BackupEnv
    client: TestClient
    lost: list[dict[str, str | None]]

    def get(self, path: str) -> object:
        response = self.client.get(f"/api/v1/{path}")
        assert response.status_code == 200, response.text
        return response.json()


Lose = Callable[..., Restored]


@pytest.fixture
def lose_the_key(
    backup_env: BackupEnv, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> Lose:
    """Back up, lose the key and restore. ``running`` is the new installation's setup."""

    def run(**running: object) -> Restored:
        backup = creation.create_backup()
        lose_the_installation(backup_env, monkeypatch)
        for name, value in running.items():
            monkeypatch.setitem(_overlay, name, value)
        result = restore.restore_backup(backup.id)
        headers = backup_admin_headers(backup_env, username="restorer")
        return Restored(
            backup_env, TestClient(app, headers=headers), result["lost_credentials"]
        )

    return run


class TestLostKey:
    @pytest.mark.parametrize(
        ("table", "column"), ENCRYPTED, ids=[".".join(name) for name in ENCRYPTED]
    )
    def test_leaves_no_value_it_cannot_read(
        self, backup_env: BackupEnv, lose_the_key: Lose, table: str, column: str
    ) -> None:
        _fill(backup_env)
        archived = [v for v in _stored(backup_env)[table, column] if v is not None]
        assert archived
        assert all(value.startswith("enc:v1:") for value in archived)

        lose_the_key()

        left = _stored(backup_env)[table, column]
        assert not set(archived) & set(left)
        for value in left:
            decrypt_secret(value)

    def test_brings_the_library_back(
        self, backup_env: BackupEnv, lose_the_key: Lose
    ) -> None:
        _fill(backup_env)

        lose_the_key()

        assert read_model_names(backup_env) == ["Widget"]

    def test_names_what_a_person_must_enter_again(
        self, backup_env: BackupEnv, lose_the_key: Lose
    ) -> None:
        _fill(backup_env)

        assert lose_the_key().lost == [
            {"kind": "sign_in_provider", "name": None},
            {"kind": "backup_storage", "name": "old-backups"},
            {"kind": "spoolman", "name": None},
            {"kind": "printer", "name": "Voron"},
            {"kind": "printer", "name": "Bambu"},
            {"kind": "camera", "name": "Side view (Voron)"},
            {"kind": "energy_meter", "name": "Workshop plugs"},
            {"kind": "failure_detector", "name": None},
            {"kind": "storage_connection", "name": "NAS"},
            {"kind": "backup_storage", "name": "Offsite disk"},
            {"kind": "storage_migration", "name": "local"},
            {"kind": "notification_channel", "name": "Workshop chat"},
            {"kind": "telegram_bot", "name": USERNAME},
            {"kind": "model_site", "name": "myminifactory (ana)"},
            {"kind": "ai_endpoint", "name": "test-embedding"},
            {"kind": "import", "name": "Benchy"},
        ]

    def test_audits_the_loss_without_a_secret(
        self, backup_env: BackupEnv, lose_the_key: Lose
    ) -> None:
        _fill(backup_env)

        lost = lose_the_key().lost

        with backup_env.new_session() as session:
            rows = session.exec(
                select(AuditLog.diff_json).where(
                    AuditLog.action == "restore.credentials_lost"
                )
            ).all()
        assert [json.loads(row) for row in rows] == [{"lost_credentials": lost}]

    def test_does_not_ask_for_the_credentials_of_a_deleted_printer(
        self, backup_env: BackupEnv, lose_the_key: Lose
    ) -> None:
        with backup_env.new_session() as session:
            build_printer(session, "Scrapped", api_key="gone", trashed=True)

        assert lose_the_key().lost == []

    @pytest.mark.parametrize(
        "path",
        [
            "setup/status",
            "models",
            "config",
            "spoolman",
            "config/ai-search",
            "printers",
            "printers/1/cameras",
            "energy/connections",
            "failure-detector",
            "notifications/channels",
            "telegram/bot",
            "storage-connections",
            "storage/migrations",
            "provider-connections",
        ],
    )
    def test_answers_every_screen_that_shows_a_credential(
        self, backup_env: BackupEnv, lose_the_key: Lose, path: str
    ) -> None:
        _fill(backup_env)

        assert lose_the_key().get(path) is not None

    @pytest.mark.parametrize(
        ("sign_in", "secrets", "lost"),
        [
            (
                {"private_key_path": "/run/secrets/nas_key"},
                {},
                [],
            ),
            (
                {},
                {"password": "nas-password"},
                [{"kind": "storage_connection", "name": "NAS"}],
            ),
        ],
        ids=["key_file", "password"],
    )
    def test_names_a_connection_only_if_it_signs_in_with_a_secret(
        self,
        backup_env: BackupEnv,
        lose_the_key: Lose,
        sign_in: dict[str, str],
        secrets: dict[str, str],
        lost: list[dict[str, str]],
    ) -> None:
        with backup_env.new_session() as session:
            build_storage_connection(
                session,
                "NAS",
                purpose=StorageConnectionPurpose.LIBRARY,
                kind=LibrarySourceKind.SFTP,
                config_json=json.dumps(NAS | sign_in),
                secret_json=json.dumps(secrets),
            )

        assert lose_the_key().lost == lost

    def test_a_linked_chat_only_waits_for_its_bot(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with backup_env.new_session() as session:
            build_telegram_bot(session)
            chat = build_telegram_chat(session, build_user(session, "ana"))
        backup = creation.create_backup()
        monkeypatch.setitem(_overlay, "secrets_key", Fernet.generate_key().decode())

        result = restore.restore_backup(backup.id)

        assert result["lost_credentials"] == [
            {"kind": "telegram_bot", "name": USERNAME}
        ]
        with backup_env.new_session() as session:
            assert session.exec(select(TelegramBot)).all() == []
            channel = session.get_one(NotificationChannel, chat.channel_id)
            assert channel.enabled
            assert bot_chats.chat_of(session, channel) is not None

    def test_does_not_name_backup_storage_without_a_bucket(
        self, backup_env: BackupEnv, lose_the_key: Lose
    ) -> None:
        with backup_env.new_session() as session:
            build_system_config(
                session,
                backup_s3_access_key="leftover",
                backup_s3_secret_key="leftover",
            )

        assert lose_the_key().lost == []

    def test_names_storage_that_an_earlier_restore_left_without_credentials(
        self,
        backup_env: BackupEnv,
        lose_the_key: Lose,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _configured_s3(backup_env)
        backup = creation.create_backup()
        lose_the_installation(backup_env, monkeypatch)
        restore.restore_backup(backup.id)

        assert lose_the_key().lost == [{"kind": "storage", "name": "vault"}]

    def test_restores_an_older_archive(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with backup_env.new_session() as session:
            build_printer(session, "Voron", api_key="moonraker-key")
        backup = creation.create_backup()
        archive_from_revision(backup_env, backup, BEFORE_CAMERAS)
        lose_the_installation(backup_env, monkeypatch)

        result = restore.restore_backup(backup.id)

        assert result["lost_credentials"] == [{"kind": "printer", "name": "Voron"}]
        assert _stored(backup_env)["printers", "api_key"] == [None]


class TestKeptKey:
    def test_brings_every_secret_back(self, backup_env: BackupEnv) -> None:
        _fill(backup_env)
        archived = _stored(backup_env)
        backup = creation.create_backup()

        result = restore.restore_backup(backup.id)

        assert _stored(backup_env) == archived
        assert result["lost_credentials"] == []

    def test_keeps_a_repository_ready(self, backup_env: BackupEnv) -> None:
        with backup_env.new_session() as session:
            build_rustic_repository(session)
        backup = creation.create_backup()

        restore.restore_backup(backup.id)

        with backup_env.new_session() as session:
            left = session.exec(select(RusticRepository)).one()
        assert (left.state, left.password_secret) == (
            RepositoryState.READY,
            "repository-password",
        )

    def test_keeps_a_credential_stored_before_encryption(
        self, backup_env: BackupEnv, lose_the_key: Lose
    ) -> None:
        with backup_env.new_session() as session:
            printer = build_printer(session, "Voron")
            session.connection().execute(
                text("UPDATE printers SET api_key = 'plain' WHERE id = :id"),
                {"id": printer.id},
            )
            session.commit()

        assert lose_the_key().lost == []
        assert _stored(backup_env)["printers", "api_key"] == ["plain"]


class TestDamagedLeftover:
    """One unreadable value left by an earlier provider, in an archive with its key."""

    def test_keeps_the_readable_password_of_the_vault(
        self, backup_env: BackupEnv
    ) -> None:
        with backup_env.new_session() as session:
            build_system_config(
                session,
                storage_backend="local",
                storage_provider="sftp",
                storage_provider_config_json=json.dumps(NAS),
                storage_provider_secret_json=json.dumps({"password": "nas-password"}),
            )
        backup = creation.create_backup()

        def damage(database: Path) -> None:
            with closing(sqlite3.connect(database)) as connection, connection:
                connection.execute(
                    "UPDATE system_config SET s3_secret_key = 'enc:v1:damaged'"
                )

        change_archived_database(backup_env, backup, damage)

        result = restore.restore_backup(backup.id)

        config = _config(backup_env)
        assert json.loads(config.storage_provider_secret_json or "") == {
            "password": "nas-password"
        }
        assert config.s3_secret_key is None
        assert result["lost_credentials"] == []

    def test_does_not_stop_the_restore_that_replaces_it(
        self, backup_env: BackupEnv
    ) -> None:
        with backup_env.new_session() as session:
            build_system_config(session, oidc_client_secret="sso-secret")
        backup = creation.create_backup()
        with backup_env.new_session() as session:
            session.connection().execute(
                text("UPDATE system_config SET s3_secret_key = 'enc:v1:damaged'")
            )
            session.commit()

        result = restore.restore_backup(backup.id)

        assert _config(backup_env).oidc_client_secret == "sso-secret"
        assert result["lost_credentials"] == []


class TestSigningSecret:
    def test_generates_one_the_server_can_start_with(
        self,
        backup_env: BackupEnv,
        lose_the_key: Lose,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setitem(_overlay, "jwt_secret", DEFAULT_JWT_SECRET)
        with backup_env.new_session() as session:
            build_system_config(session, jwt_secret="signing-secret")
        lose_the_key()

        with backup_env.new_session() as session:
            runtime_config.apply_overlay(session)
            runtime_config.ensure_jwt_secret(session, allow_create=False)

        assert settings.jwt_secret not in {"", DEFAULT_JWT_SECRET, "signing-secret"}

    def test_still_refuses_to_start_when_the_key_is_lost_without_a_restore(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with backup_env.new_session() as session:
            build_system_config(session, jwt_secret="signing-secret")
        monkeypatch.setitem(_overlay, "secrets_key", Fernet.generate_key().decode())

        with (
            backup_env.new_session() as session,
            pytest.raises(ValueError, match="stored credential cannot be decrypted"),
        ):
            runtime_config.apply_overlay(session)


def _configured_s3(env: BackupEnv, **changes: str) -> None:
    with env.new_session() as session:
        build_system_config(
            session,
            storage_backend="s3",
            storage_provider="s3",
            storage_provider_config_json=json.dumps(BUCKET | changes),
            storage_provider_secret_json=json.dumps(KEYS),
            s3_access_key="old-access",
            s3_secret_key="old-secret",
        )


def _configured_by_an_older_release(env: BackupEnv) -> None:
    with env.new_session() as session:
        build_system_config(
            session,
            storage_backend="s3",
            s3_bucket=BUCKET["bucket"],
            s3_endpoint_url=BUCKET["endpoint_url"],
            s3_region=BUCKET["region"],
            s3_root=BUCKET["root"],
            s3_access_key="old-access",
            s3_secret_key="old-secret",
        )


def _config(env: BackupEnv) -> SystemConfig:
    with env.new_session() as session:
        return session.exec(select(SystemConfig)).one()


class TestActiveStorage:
    """The credentials in use reached the files, so the same storage keeps them."""

    RUNNING = json.dumps(BUCKET | KEYS)

    def test_keeps_reaching_the_storage_in_use(
        self, backup_env: BackupEnv, lose_the_key: Lose
    ) -> None:
        _configured_s3(backup_env)

        restored = lose_the_key(storage_provider_config=self.RUNNING)

        config = _config(backup_env)
        assert json.loads(config.storage_provider_secret_json or "") == KEYS
        assert (config.s3_access_key, config.s3_secret_key) == tuple(KEYS.values())
        assert restored.lost == []

    def test_keeps_reaching_a_bucket_configured_by_an_older_release(
        self, backup_env: BackupEnv, lose_the_key: Lose
    ) -> None:
        _configured_by_an_older_release(backup_env)

        restored = lose_the_key(storage_provider_config=self.RUNNING)

        config = _config(backup_env)
        assert (config.s3_access_key, config.s3_secret_key) == tuple(KEYS.values())
        assert config.storage_provider_secret_json is None
        assert restored.lost == []

    def test_never_sends_its_credentials_to_another_endpoint(
        self, backup_env: BackupEnv, lose_the_key: Lose
    ) -> None:
        _configured_s3(backup_env, endpoint_url="https://other.invalid")

        restored = lose_the_key(storage_provider_config=self.RUNNING)

        config = _config(backup_env)
        assert config.storage_provider_secret_json is None
        assert config.s3_secret_key is None
        assert restored.lost == [{"kind": "storage", "name": "vault"}]

    @pytest.mark.parametrize(
        ("changes", "status"),
        [({}, 200), ({"bucket": "another"}, 409)],
        ids=["same_bucket", "another_bucket"],
    )
    def test_accepts_new_credentials_only_for_the_same_storage(
        self,
        backup_env: BackupEnv,
        lose_the_key: Lose,
        changes: dict[str, str],
        status: int,
    ) -> None:
        _configured_s3(backup_env)
        seed_model_with_blob(backup_env, name="Widget", content=b"solid w\n")
        restored = lose_the_key()
        assert restored.lost == [{"kind": "storage", "name": "vault"}]

        response = restored.client.put(
            "/api/v1/config",
            json={
                "storage_provider": "s3",
                "storage_provider_config": BUCKET | KEYS | changes,
            },
        )

        assert response.status_code == status, response.text

    @pytest.mark.parametrize(
        ("changes", "status"),
        [({}, 200), ({"bucket": "another"}, 409)],
        ids=["same_bucket", "another_bucket"],
    )
    def test_accepts_new_credentials_for_a_bucket_of_an_older_release(
        self,
        backup_env: BackupEnv,
        lose_the_key: Lose,
        changes: dict[str, str],
        status: int,
    ) -> None:
        _configured_by_an_older_release(backup_env)
        seed_model_with_blob(backup_env, name="Widget", content=b"solid w\n")
        restored = lose_the_key()
        assert restored.lost == [{"kind": "storage", "name": "vault"}]

        response = restored.client.put(
            "/api/v1/config",
            json={
                "storage_provider": "s3",
                "storage_provider_config": BUCKET | KEYS | changes,
            },
        )

        assert response.status_code == status, response.text


class TestCredentialsEnteredAgain:
    @pytest.mark.parametrize(
        ("changes", "status"),
        [({}, 200), ({"bucket": "another"}, 409)],
        ids=["same_bucket", "another_bucket"],
    )
    def test_accepts_them_for_a_connection_a_library_uses(
        self,
        backup_env: BackupEnv,
        lose_the_key: Lose,
        changes: dict[str, str],
        status: int,
    ) -> None:
        with backup_env.new_session() as session:
            connection = build_storage_connection(
                session, "NAS", purpose=StorageConnectionPurpose.LIBRARY
            )
            session.add(
                ExternalLibrary(
                    name="Shelf",
                    root_path="",
                    source_kind=connection.kind,
                    connection_id=connection.id,
                )
            )
            session.commit()
            connection_id = connection.id
        restored = lose_the_key()

        response = restored.client.patch(
            f"/api/v1/storage-connections/{connection_id}",
            json={"configuration": changes, "secrets": KEYS},
        )

        assert response.status_code == status, response.text

    def test_accepts_the_address_of_an_energy_connection(
        self, backup_env: BackupEnv, lose_the_key: Lose
    ) -> None:
        with backup_env.new_session() as session:
            connection_id = build_energy_connection(session).id
        restored = lose_the_key()

        response = restored.client.patch(
            f"/api/v1/energy/connections/{connection_id}",
            json={
                "version": self._version(backup_env),
                "endpoint": "https://ha.invalid",
                "token": "new-token",
            },
        )

        assert response.status_code == 200, response.text
        with backup_env.new_session() as session:
            saved = session.exec(select(EnergyCredential)).one()
        assert (saved.endpoint, saved.token) == ("https://ha.invalid", "new-token")

    def test_refuses_an_energy_token_without_its_lost_address(
        self, backup_env: BackupEnv, lose_the_key: Lose
    ) -> None:
        with backup_env.new_session() as session:
            connection_id = build_energy_connection(session).id
        restored = lose_the_key()

        response = restored.client.patch(
            f"/api/v1/energy/connections/{connection_id}",
            json={"version": self._version(backup_env), "token": "new-token"},
        )

        assert response.status_code == 422, response.text
        assert response.json()["detail"] == "energy_credentials_unavailable"

    @staticmethod
    def _version(env: BackupEnv) -> int:
        with env.new_session() as session:
            return session.exec(select(EnergyConnection.version)).one()


class TestAbsentState:
    def test_turns_off_a_channel_that_has_no_address(
        self, backup_env: BackupEnv, lose_the_key: Lose
    ) -> None:
        _fill(backup_env)

        lose_the_key()

        with backup_env.new_session() as session:
            channel = session.exec(select(NotificationChannel)).one()
        assert (channel.enabled, channel.config_json) == (False, "{}")

    def test_locks_a_repository_that_has_no_password(
        self, backup_env: BackupEnv, lose_the_key: Lose
    ) -> None:
        with backup_env.new_session() as session:
            archived = build_rustic_repository(session, automatic=True)
            identity = (archived.id, archived.rustic_id, archived.target)

        lose_the_key()

        with backup_env.new_session() as session:
            left = session.exec(select(RusticRepository)).one()
        assert (left.state, left.password_secret) == (RepositoryState.LOCKED, None)
        assert (left.enabled, left.automatic) == (False, False)
        assert (left.id, left.rustic_id, left.target) == identity

    def test_keeps_a_chamber_camera_that_uses_its_printer(
        self, backup_env: BackupEnv, lose_the_key: Lose
    ) -> None:
        with backup_env.new_session() as session:
            printer = build_printer(session, provider=PrinterProvider.BAMBU_LAN)
            assert printer.id is not None
            for name, source in (
                ("Chamber", {"kind": CameraKind.BAMBU_CHAMBER, "url": None}),
                ("Door", {}),
            ):
                values = {"stream_url": None, "credential": None} | source
                build_printer_camera(session, printer.id, name, **values)

        lose_the_key()

        with backup_env.new_session() as session:
            assert session.exec(select(PrinterCamera.name)).all() == ["Chamber"]

    @pytest.mark.parametrize(
        ("state", "restored", "named"),
        [("paused", "discarded", True), ("active", "active", False)],
    )
    def test_ends_only_a_migration_that_cannot_go_on(
        self,
        backup_env: BackupEnv,
        lose_the_key: Lose,
        state: str,
        restored: str,
        named: bool,
    ) -> None:
        with backup_env.new_session() as session:
            build_vault_migration(session, state=state)

        lost = lose_the_key().lost

        with backup_env.new_session() as session:
            run = session.exec(select(VaultMigrationRun)).one()
        assert (run.state, run.source_config) == (restored, "{}")
        assert [entry["kind"] for entry in lost] == ["storage_migration"] * named


class TestInterruptedRestore:
    def test_names_the_same_credentials_once_resumed(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with backup_env.new_session() as session:
            build_printer(session, "Voron", api_key="moonraker-key")
        original_key = settings.secrets_key
        backup = creation.create_backup()
        lose_the_installation(backup_env, monkeypatch)

        def die(*_: object) -> None:
            raise OSError("power lost")

        with monkeypatch.context() as crash:
            crash.setattr(restore_journal, "record_database_active", die)
            with pytest.raises(RestoreConflictError):
                restore.restore_backup(backup.id)
        monkeypatch.setitem(_overlay, "secrets_key", original_key)

        result = restore.restore_backup(backup.id)

        assert result["lost_credentials"] == [{"kind": "printer", "name": "Voron"}]
        assert _stored(backup_env)["printers", "api_key"] == [None]

    def test_changes_no_credential_when_rolled_back(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _fill(backup_env)
        backup = creation.create_backup()
        lose_the_installation(backup_env, monkeypatch)
        with backup_env.new_session() as session:
            build_printer(session, "New", api_key="new-key")
        before = _stored(backup_env)

        def fail(_source: Path) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(snapshot, "restore_database_from_path", fail)
        with pytest.raises(OSError, match="disk full"):
            restore.restore_backup(backup.id)

        assert _stored(backup_env) == before
        with backup_env.new_session() as session:
            assert session.exec(select(User.username)).all() == ["ana"]
