"""E2E: a mounted source lists its archive files for download (#635).

The headline: an administrator adds a read-only share holding archives beside
its models, switches archive listing on, and scans it. Each archive appears
in the folder that holds it (the root for one at the top, the folder's
collection for one inside a subfolder) and downloads byte for byte, while
the share itself is never written to.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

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


class TestSourceArchives:
    async def test_serves_a_mounted_shares_archives_from_their_folders(
        self, api, superuser_headers: dict[str, str], tmp_path: Path
    ) -> None:
        share = tmp_path / "share"
        (share / "SubFolder").mkdir(parents=True)
        gcode = (FIXTURES_DIR / "sample.gcode").read_bytes()
        (share / "Model-1.gcode").write_bytes(gcode + b"\n; model-1\n")
        (share / "SubFolder" / "Sub-model-1.gcode").write_bytes(gcode + b"\n; sub\n")
        root_archive = os.urandom(2 * 1024 * 1024 + 3)
        sub_archive = os.urandom(4096)
        (share / "archive.7z").write_bytes(root_archive)
        (share / "SubFolder" / "Sub-archive.zip").write_bytes(sub_archive)
        before = _snapshot(share)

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
                "archive_mode": "list",
            },
        )
        assert created.status_code == 201, created.text
        scan = await api.post(
            f"/api/v1/libraries/{created.json()['id']}/scan",
            headers=superuser_headers,
        )
        job = await completed_job(api, scan, superuser_headers)

        root = await api.get("/api/v1/source-archives", headers=superuser_headers)
        lookup = await api.get(
            "/api/v1/collections/lookup",
            headers=superuser_headers,
            params={"path": "subfolder"},
        )
        sub_folder = lookup.json()["collection"]["id"]
        nested = await api.get(
            "/api/v1/source-archives",
            headers=superuser_headers,
            params={"collection_id": sub_folder},
        )
        downloads = [
            (
                await api.get(
                    f"/api/v1/source-archives/{listing.json()['items'][0]['id']}"
                    "/download",
                    headers=superuser_headers,
                )
            ).content
            for listing in (root, nested)
        ]

        assert job["result"]["archives"] == 2
        assert [item["name"] for item in root.json()["items"]] == ["archive.7z"]
        assert [item["name"] for item in nested.json()["items"]] == ["Sub-archive.zip"]
        assert downloads == [root_archive, sub_archive]
        assert _snapshot(share) == before
