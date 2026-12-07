"""E2E: a mounted source indexes the models inside its archives (#696).

The headline: an administrator points PrintStash at a read-only share holding
a ZIP with a RAR inside it, switches archive indexing on and scans. Each
model inside, at either layer, becomes an Artifact filed under the archive
as a folder and downloads byte for byte, extracted on demand, while the
share itself is never written to.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from sqlmodel import Session, select

from app.db.models import Collection, File, Model
from app.db.scopes import live
from tests.e2e._jobs import completed_job
from tests.factories.content import rar_bytes, zip_bytes
from tests.integration.modules.sources.external_library._helpers import CUBE_STL

pytestmark = pytest.mark.asyncio

ARM = CUBE_STL.replace(b"solid cube", b"solid arm", 1)
BOLT = CUBE_STL.replace(b"solid cube", b"solid bolt", 1)


def _snapshot(root: Path) -> dict[str, tuple[int, int, int]]:
    entries = {".": root.lstat()}
    for path in root.rglob("*"):
        entries[path.relative_to(root).as_posix()] = path.lstat()
    return {
        name: (info.st_ino, info.st_size, info.st_mtime_ns)
        for name, info in entries.items()
    }


def _set_tree_mode(root: Path, *, writable: bool) -> None:
    for path in sorted(root.rglob("*"), reverse=True):
        path.chmod(
            (0o755 if writable else 0o555)
            if path.is_dir()
            else 0o644
            if writable
            else 0o444
        )
    root.chmod(0o755 if writable else 0o555)


class TestArchivedModels:
    async def test_serves_models_indexed_inside_nested_archives(
        self, api, superuser_headers: dict[str, str], e2e_db: Session, tmp_path: Path
    ) -> None:
        share = tmp_path / "share"
        (share / "Kits").mkdir(parents=True)
        inner = rar_bytes({"hardware/bolt.stl": BOLT})
        (share / "Kits" / "robot.zip").write_bytes(
            zip_bytes({"parts/arm.stl": ARM, "extras/hardware.rar": inner})
        )
        _set_tree_mode(share, writable=False)
        before = _snapshot(share)
        try:
            enabled = await api.put(
                "/api/v1/config",
                headers=superuser_headers,
                json={"external_libraries_enabled": True},
            )
            assert enabled.status_code == 200, enabled.text
            created = await api.post(
                "/api/v1/libraries",
                headers=superuser_headers,
                json={
                    "name": "NAS",
                    "root_path": str(share),
                    "scan_schedule": "",
                    "archive_mode": "index",
                },
            )
            assert created.status_code == 201, created.text
            scan = await api.post(
                f"/api/v1/libraries/{created.json()['id']}/scan",
                headers=superuser_headers,
            )
            job = await completed_job(api, scan, superuser_headers)

            e2e_db.expire_all()
            rows = {
                row.source_key: row
                for row in e2e_db.exec(
                    select(File).where(
                        File.external_library_id == created.json()["id"], live(File)
                    )
                ).all()
            }
            downloads = {
                key: (
                    await api.get(
                        f"/api/v1/files/{row.id}/download", headers=superuser_headers
                    )
                ).content
                for key, row in rows.items()
            }
            after = _snapshot(share)
        finally:
            _set_tree_mode(share, writable=True)

        assert job["result"]["added"] == 2
        assert downloads == {
            "Kits/robot.zip/parts/arm.stl": ARM,
            "Kits/robot.zip/extras/hardware.rar/hardware/bolt.stl": BOLT,
        }
        bolt = rows["Kits/robot.zip/extras/hardware.rar/hardware/bolt.stl"]
        model = e2e_db.get(Model, bolt.model_id)
        assert model is not None
        folder = e2e_db.get(Collection, model.collection_id)
        assert folder is not None and folder.name == "hardware"
        assert after == before
        assert not any(name.endswith(".stl") for name in os.listdir(share / "Kits"))
