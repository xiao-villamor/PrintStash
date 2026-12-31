"""A Vault migration writes nothing until a real backup proves recovery.

Every case drives the administrator's HTTP controls over an actual archive, so
the proof reaches the migration through the same composition production uses.
"""

import io
import json
import tarfile
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from app.db.models import VaultMigrationRun
from app.db.session import get_session_factory
from app.modules.backups.backup.creation import create_backup
from app.modules.storage.migration_identity import namespace_ref
from app.modules.storage.storage_backend import generations
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.vault_migration import VaultMigrations
from app.runtime.maintenance import end_restore_maintenance
from tests.factories import build_model, build_stored_file
from tests.integration._backup_harness import (
    BackupEnv,
    backup_admin_headers,
    user_headers_in_env,
)

CONTENT = b"migrated bytes"


def _declare_unsupported_version(archive: Path) -> None:
    """Rewrite the manifest as one a later release would have written."""
    with tarfile.open(archive, "r:gz") as source:
        members = []
        for member in source.getmembers():
            stream = source.extractfile(member)
            assert stream is not None
            members.append((member, stream.read()))
    with tarfile.open(archive, "w:gz") as target:
        for member, data in members:
            if member.name == "manifest.json":
                data = json.dumps({**json.loads(data), "version": "99"}).encode()
                member.size = len(data)
            target.addfile(member, io.BytesIO(data))


@dataclass
class MigrationControls:
    """The administrator's migration controls over one file-based Vault."""

    client: TestClient
    headers: dict[str, str]
    env: BackupEnv
    destination: Path
    source_key: str

    def preflight(self, backup, *, headers=None):
        return self.client.post(
            "/api/v1/storage/migrations/preflight",
            headers=headers or self.headers,
            json={
                "destination": {
                    "provider": "local",
                    "data_dir": str(self.destination),
                    "thumb_dir": str(self.destination.with_name("next-thumbs")),
                },
                "backup_id": backup.id,
                "backup_source_ref": backup.source_ref,
                "policy": {"retention_days": 0},
            },
        )

    def control(self, run_id: str, action: str, body: dict | None = None):
        return self.client.post(
            f"/api/v1/storage/migrations/{run_id}/{action}",
            headers=self.headers,
            json=body or {},
        )

    def runs(self) -> list[VaultMigrationRun]:
        with self.env.new_session() as session:
            return list(session.exec(select(VaultMigrationRun)).all())

    def ready(self, backup) -> str:
        planned = self.preflight(backup)
        assert planned.status_code == 200, planned.text
        plan = planned.json()
        started = self.control(
            plan["id"], "start", {"plan_digest": plan["plan_digest"]}
        )
        assert started.status_code == 200, started.text
        copied = VaultMigrations(get_session_factory()).advance(plan["id"])
        assert copied["state"] == "ready"
        return plan["id"]

    def clean_source(self, run_id: str, backup):
        return self.control(
            run_id,
            "cleanup",
            {
                "confirmation": run_id,
                "source": True,
                "backup_id": backup.id,
                "backup_source_ref": backup.source_ref,
            },
        )


@pytest.fixture
def migration(backup_env: BackupEnv, client, monkeypatch):
    monkeypatch.setattr(generations, "_epoch", "0")
    with backup_env.new_session() as session:
        source_key = build_stored_file(
            session, get_backend(), build_model(session), data=CONTENT
        ).path
    destination = backup_env.root / "next-files"
    destination.mkdir()
    destination.with_name("next-thumbs").mkdir()
    yield MigrationControls(
        client, backup_admin_headers(backup_env), backup_env, destination, source_key
    )
    end_restore_maintenance()


class TestPreflight:
    def test_binds_the_plan_to_the_verified_archive(self, migration):
        backup = create_backup()

        response = migration.preflight(backup)

        assert response.status_code == 200, response.text
        [run] = migration.runs()
        assert run.state == "planned"
        proof = json.loads(run.backup_summary_json)
        assert proof["backup_id"] == backup.id
        assert proof["source_ref"] == backup.source_ref
        assert proof["archive_sha256"] == backup.archive_sha256

    @pytest.mark.parametrize(
        ("break_archive", "refusal"),
        [
            pytest.param(
                _declare_unsupported_version,
                "migration_verified_compatible_backup_required",
                id="incompatible",
            ),
            pytest.param(Path.unlink, "migration_recent_backup_required", id="absent"),
        ],
    )
    def test_refuses_an_unusable_archive_before_any_write(
        self, migration, break_archive, refusal
    ):
        backup = create_backup()
        break_archive(Path(backup.path))

        response = migration.preflight(backup)

        assert response.status_code == 409
        assert response.json() == {"detail": refusal}
        assert migration.runs() == []
        assert list(migration.destination.iterdir()) == []

    def test_requires_an_administrator(self, migration):
        backup = create_backup()

        response = migration.preflight(
            backup, headers=user_headers_in_env(migration.env)
        )

        assert response.status_code == 403
        assert migration.runs() == []


class TestCutover:
    @pytest.mark.parametrize(
        ("break_archive", "refusal"),
        [
            pytest.param(Path.unlink, "migration_recent_backup_required", id="absent"),
            pytest.param(
                _declare_unsupported_version,
                "migration_backup_identity_changed",
                id="replaced",
            ),
        ],
    )
    def test_keeps_the_source_active_without_its_preflight_archive(
        self, migration, break_archive, refusal
    ):
        backup = create_backup()
        run_id = migration.ready(backup)
        source = namespace_ref(get_backend())
        break_archive(Path(backup.path))

        response = migration.control(run_id, "cutover")

        assert response.status_code == 409
        assert response.json() == {"detail": refusal}
        [run] = migration.runs()
        assert run.activated_at is None
        assert namespace_ref(get_backend()) == source
        assert get_backend().read_bytes(migration.source_key) == CONTENT


class TestCleanup:
    def test_removes_the_source_only_after_a_newer_backup(self, migration):
        before = create_backup()
        run_id = migration.ready(before)
        source = get_backend()
        activated = migration.control(run_id, "cutover")
        assert activated.status_code == 200, activated.text
        audited = migration.control(run_id, "full-audit")
        assert audited.status_code == 200, audited.text

        refused = migration.clean_source(run_id, before)

        assert refused.status_code == 409
        assert refused.json() == {"detail": "migration_post_activation_backup_required"}
        assert source.read_bytes(migration.source_key) == CONTENT

        cleaned = migration.clean_source(run_id, create_backup())

        assert cleaned.status_code == 200, cleaned.text
        assert cleaned.json()["state"] == "cleaned"
        assert not source.exists(migration.source_key)
