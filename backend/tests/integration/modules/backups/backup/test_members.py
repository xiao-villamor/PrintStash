"""The archive manifest keeps the shape every released version restores.

Snapshots share the selection and manifest rules, so this pins what archives
declare while those rules serve two writers.
"""

from __future__ import annotations

import hashlib
import json
import tarfile
from datetime import UTC, datetime

import pytest
from pydantic import SecretStr
from sqlmodel import select

from app.core.config import _overlay, settings
from app.core.telemetry_sampling import TelemetryInterval
from app.db.models import File
from app.modules.analytics.telemetry import append_duckdb, from_snapshot
from app.modules.backups.backup.creation import create_backup
from app.modules.storage.storage_backend.runtime import get_backend
from tests.integration._backup_harness import BackupEnv, seed_model_with_blob


class TestComposeManifest:
    def test_archive_manifest_keeps_its_exact_shape(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "data_root", backup_env.root)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        append_duckdb(
            backup_env.root / "analytics.duckdb",
            [from_snapshot(1, datetime(2026, 1, 1, tzinfo=UTC), None, None)],
            90,
            interval=TelemetryInterval.SECONDS_5,
        )
        _, key = seed_model_with_blob(backup_env, name="Widget", content=b"solid\n")
        backend = get_backend()
        with backup_env.new_session() as session:
            file_id = session.exec(select(File.id)).one()
        assert file_id is not None
        thumbnail = backend.thumbnail_key(file_id)
        backend.write_bytes(b"thumbnail", thumbnail)

        archive = create_backup()

        with tarfile.open(archive.path, "r:gz") as tar:
            names = tar.getnames()
            stream = tar.extractfile("manifest.json")
            assert stream is not None
            content = stream.read()
            sizes = {member.name: member.size for member in tar.getmembers()}
            digests = {}
            for name in ("db.sqlite3", "printer-telemetry.jsonl"):
                member = tar.extractfile(name)
                assert member is not None
                digests[name] = hashlib.sha256(member.read()).hexdigest()
        manifest = json.loads(content)

        def entry(position: int, key: str, body: bytes) -> dict[str, str | int]:
            member = f"files/{position:08d}-{key.rsplit('/', 1)[-1]}"
            return {
                "member": member,
                "arc": member,
                "key": key,
                "provider": "local",
                "provider_id": "local",
                "transport": "local",
                "namespace": backend.namespace_for(key),
                "size": len(body),
                "sha256": hashlib.sha256(body).hexdigest(),
            }

        files = [entry(0, key, b"solid\n"), entry(1, thumbnail, b"thumbnail")]
        namespaces = sorted({str(item["namespace"]) for item in files})
        expected = {
            "version": "3",
            "created_at": manifest["created_at"],
            "app_version": settings.app_version,
            "storage_backend": "local",
            "vault_target_ref": manifest["vault_target_ref"],
            "provider_id": "local",
            "transport": "local",
            "namespace": namespaces[0] if len(namespaces) == 1 else None,
            "namespaces": namespaces,
            "file_count": 2,
            "total_size_bytes": sum(
                size for name, size in sizes.items() if name != "manifest.json"
            ),
            "database": {
                "size": sizes["db.sqlite3"],
                "sha256": digests["db.sqlite3"],
            },
            "files": files,
            "analytics_telemetry": {
                "size": sizes["printer-telemetry.jsonl"],
                "sha256": digests["printer-telemetry.jsonl"],
                "rows": 1,
            },
        }
        assert content == json.dumps(expected, indent=2).encode()
        assert manifest["vault_target_ref"]
        assert names == [
            "manifest.json",
            "db.sqlite3",
            "printer-telemetry.jsonl",
            *[str(item["member"]) for item in files],
        ]
