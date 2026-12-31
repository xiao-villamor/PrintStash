"""An installation with something in every column that holds a secret.

The encryption key can be lost with all of them at once, so a test of that loss needs
a row in each table that has one. Everything here belongs to one owner and is what its
own screen or Job would have stored.
"""

from __future__ import annotations

import json

from sqlmodel import Session

from app.core.secrets import encrypt_secret
from app.db.models import (
    ArtifactUploadState,
    CaptureProvider,
    JobState,
    McpOAuthKind,
    McpOAuthRecord,
    PrinterProvider,
    ProviderConnection,
    StorageConnectionPurpose,
    User,
)
from app.db.models.cameras import CameraKind, PrinterCamera
from app.db.models.energy import (
    EnergyConnection,
    EnergyCredential,
    EnergyHealth,
    EnergyProvider,
)
from app.db.models.rustic import RepositoryState, RusticRepository
from tests.factories._support import nth, save, unique_hash
from tests.factories.failure_alerts import build_failure_detector
from tests.factories.inference import build_inference_endpoint
from tests.factories.ops import (
    build_artifact_upload,
    build_ingest_request,
    build_notification_channel,
    build_storage_connection,
    build_system_config,
)
from tests.factories.printers import (
    build_octoprint_key_request,
    build_printer,
    build_printer_bed_label,
)
from tests.factories.telegram import build_telegram_bot, build_telegram_chat
from tests.factories.vault_migrations import build_vault_migration


def build_energy_connection(
    session: Session, name: str = "Workshop plugs", **credential: str | None
) -> EnergyConnection:
    """A connected Home Assistant with the address and token it was given."""
    connection = save(
        session,
        EnergyConnection(
            name=name,
            provider=EnergyProvider.HOME_ASSISTANT,
            health=EnergyHealth.CONNECTED,
        ),
    )
    assert connection.id is not None
    values = {"endpoint": "https://ha.invalid", "token": "ha-token"} | credential
    save(session, EnergyCredential(connection_id=connection.id, **values))
    session.refresh(connection)
    return connection


def build_printer_camera(
    session: Session, printer_id: int, name: str = "Side view", **overrides: object
) -> PrinterCamera:
    """An enabled camera that is not part of the printer, with its own sign-in."""
    values = {
        "kind": CameraKind.HTTP_SNAPSHOT,
        "url": "http://camera.invalid/snapshot",
        "stream_url": "http://camera.invalid/stream",
        "credential": json.dumps(["basic", "viewer", "camera-password"]),
    } | overrides
    return save(session, PrinterCamera(printer_id=printer_id, name=name, **values))


def build_provider_connection(
    session: Session, owner: User, **overrides: object
) -> ProviderConnection:
    """A model site this account signed in to."""
    values = {
        "provider": CaptureProvider.MYMINIFACTORY,
        "access_token": "site-access",
        "refresh_token": "site-refresh",
        "credential_secret": "site-secret",
    } | overrides
    return save(session, ProviderConnection(user_id=owner.id, **values))


def build_rustic_repository(
    session: Session, name: str = "Offsite disk", **overrides: object
) -> RusticRepository:
    """A repository that was enrolled on a local disk and accepts snapshots."""
    values = {
        "location": f"repository-{nth('rustic_location')}",
        "target": unique_hash("rustic_target"),
        "rustic_id": unique_hash("rustic_id"),
        "password_secret": "repository-password",
        "state": RepositoryState.READY,
        "enabled": True,
    } | overrides
    return save(session, RusticRepository(name=name, **values))


def build_every_secret(session: Session, owner: User) -> None:
    """Fill every encrypted column of the database."""
    build_system_config(
        session,
        storage_backend="local",
        storage_provider_secret_json="{}",
        jwt_secret="signing-secret-of-the-lost-installation",
        oidc_client_secret="oidc-secret",
        s3_access_key="old-access",
        s3_secret_key="old-secret",
        backup_s3_bucket="old-backups",
        backup_s3_access_key="backup-access",
        backup_s3_secret_key="backup-secret",
        spoolman_api_key="spoolman-key",
        makerworld_token="makerworld-token",
    )
    printer = build_printer(
        session,
        "Voron",
        api_key="moonraker-key",
        prusalink_password="prusalink-password",
        prusalink_api_key="prusalink-key",
        elegoo_centauri_access_code="elegoo-code",
        octoprint_api_key="octoprint-key",
        flashforge_check_code="flashforge-code",
        duet_password="duet-password",
        raise3d_password="raise3d-password",
    )
    build_printer(session, "Bambu", provider=PrinterProvider.BAMBU_LAN)
    assert printer.id is not None
    build_octoprint_key_request(session, owner, allowed=True)
    build_printer_bed_label(session, printer)
    build_printer_camera(session, printer.id)
    build_energy_connection(session, username="ha-user")
    build_failure_detector(session, access_token="detector-token")
    build_provider_connection(session, owner)
    build_inference_endpoint(session)
    build_notification_channel(session, name="Workshop chat")
    build_telegram_bot(session)
    build_telegram_chat(session, owner)
    build_storage_connection(session, "NAS", purpose=StorageConnectionPurpose.LIBRARY)
    build_rustic_repository(session)
    build_vault_migration(
        session,
        backup_summary_json=json.dumps(
            {
                "backup_id": "verified-backup",
                "source_ref": None,
                "archive_sha256": "b" * 64,
                "vault_target_ref": "vault",
                "created_at": "2026-01-01T00:00:00",
                "verified_at": "2026-01-01T00:00:00",
            }
        ),
        destination_summary_json=json.dumps({"provider": "local"}),
    )
    build_ingest_request(
        session,
        owner,
        state=JobState.FAILED,
        model_name="Benchy",
        source_credential=encrypt_secret("site-cookie"),
    )
    build_artifact_upload(
        session,
        owner,
        state=ArtifactUploadState.UPLOADING,
        adapter_id="native_parts",
        protected_native_id=encrypt_secret(json.dumps({"upload_id": "u"})),
    )
    save(
        session,
        McpOAuthRecord(
            key=f"{nth('mcp_client'):064d}",
            kind=McpOAuthKind.CLIENT,
            payload=json.dumps({"client_id": "assistant"}),
        ),
    )
