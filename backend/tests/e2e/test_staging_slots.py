"""E2E: a failed import never blocks the next upload.

A failed import keeps its staged input for a retry until its lease expires. The
per-user staging slot limit bounds work in flight, so an ordinary failure, such
as an archive with more entries than the server opens, must leave the slot free.
Before, four such failures refused every upload by that user for 24 hours.
"""

from __future__ import annotations

import io
import zipfile

import pytest
from sqlalchemy import func
from sqlmodel import col, select

from app.core.config import _overlay
from app.db.models import StagingLease
from app.db.session import get_session_factory
from tests.e2e._backup_helpers import setup_and_login
from tests.e2e._jobs import settle
from tests.paths import FIXTURES_DIR

FIXTURE = FIXTURES_DIR / "real_orca_ender3_benchy.gcode"


def _archive(entries: int) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for index in range(entries):
            archive.writestr(f"part-{index}.stl", b"solid part\nendsolid part\n")
    return buffer.getvalue()


async def _settled_job(api, headers, job_id: str) -> dict:
    settle()
    response = await api.get(f"/api/v1/jobs/{job_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


class TestStagingSlots:
    @pytest.mark.asyncio
    async def test_an_upload_after_a_failed_import_is_accepted(
        self, api, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        headers = await setup_and_login(api, tmp_path)
        monkeypatch.setitem(_overlay, "staging_max_active_per_user", 1)
        monkeypatch.setitem(_overlay, "max_archive_entries", 2)

        inspected = await api.post(
            "/api/v1/ingest/archive/inspect",
            headers=headers,
            files={"file": ("pack.zip", _archive(3), "application/zip")},
        )
        assert inspected.status_code == 202, inspected.text
        failed = await _settled_job(api, headers, inspected.json()["job_id"])
        assert failed["state"] == "failed", failed
        with get_session_factory().scoped_session() as session:
            assert session.exec(select(func.count(col(StagingLease.id)))).one() == 1

        uploaded = await api.post(
            "/api/v1/ingest/orca",
            files={"file": (FIXTURE.name, FIXTURE.read_bytes(), "text/plain")},
            data={"model_name": "after-a-failure"},
            headers=headers,
        )

        assert uploaded.status_code == 202, uploaded.text
        job = await _settled_job(api, headers, uploaded.json()["job_id"])
        assert job["state"] == "completed", job
