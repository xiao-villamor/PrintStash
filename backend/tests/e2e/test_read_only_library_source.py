"""E2E: a read-only mounted folder becomes a Library source without a write.

The headline of read-only sources: an administrator adds a share mounted
``:ro`` through the public API, scans it, and its Models appear in the
library, while every entry in the folder keeps its inode, size and mtime. No
marker, probe or temporary file is ever created in it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlmodel import Session, select

from app.db.models import File
from app.db.scopes import live
from tests.e2e._jobs import completed_job
from tests.paths import FIXTURES_DIR

pytestmark = pytest.mark.asyncio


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
        if path.is_dir():
            path.chmod(0o755 if writable else 0o555)
        else:
            path.chmod(0o644 if writable else 0o444)
    root.chmod(0o755 if writable else 0o555)


class TestReadOnlyMountedSource:
    """Adding and scanning a mounted Library source through the public API."""

    async def test_read_only_mounted_source_is_scanned_without_writing_to_it(
        self, api, superuser_headers: dict[str, str], e2e_db: Session, tmp_path: Path
    ) -> None:
        share = tmp_path / "share"
        (share / "parts").mkdir(parents=True)
        gcode = (FIXTURES_DIR / "sample.gcode").read_bytes()
        (share / "parts" / "bracket.gcode").write_bytes(gcode + b"\n; bracket\n")
        (share / "benchy.gcode").write_bytes(gcode + b"\n; benchy\n")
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
                json={"name": "NAS", "root_path": str(share), "scan_schedule": ""},
            )
            assert created.status_code == 201, created.text
            scan = await api.post(
                f"/api/v1/libraries/{created.json()['id']}/scan",
                headers=superuser_headers,
            )
            job = await completed_job(api, scan, superuser_headers)
            after = _snapshot(share)
        finally:
            _set_tree_mode(share, writable=True)

        e2e_db.expire_all()
        indexed = e2e_db.exec(
            select(File.source_key).where(
                File.external_library_id == created.json()["id"], live(File)
            )
        ).all()
        assert job["result"]["added"] == 2
        assert sorted(indexed) == ["benchy.gcode", "parts/bracket.gcode"]
        assert after == before
