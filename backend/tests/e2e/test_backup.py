"""E2E: backup -> data loss -> restore, driven through the real HTTP API.

``tests/integration/modules/backups/backup/test_core.py`` exercises ``create_backup``/
``restore_backup`` extensively at the service-call level (including S3 and
corrupt-archive handling). This drives the same real functions through the
real ``/api/v1/backups`` endpoints instead, and asserts the *application*
endpoints (models, files) return the same data after restore, not just that
the service call succeeded.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from app.core.config import _overlay
from app.core.telemetry_sampling import TelemetryInterval
from app.db.models import File
from app.modules.work.jobs import jobs
from tests.e2e._backup_helpers import setup_and_login as _setup_and_login
from tests.e2e._backup_helpers import sign_in
from tests.e2e._jobs import completed_job, create_backup
from tests.e2e._jobs import settle as settle_jobs
from tests.paths import FIXTURES_DIR

FIXTURE = FIXTURES_DIR / "real_orca_ender3_benchy.gcode"


async def _upload_and_wait(api, headers, *, model_name: str) -> dict:
    up = await api.post(
        "/api/v1/ingest/orca",
        files={"file": (FIXTURE.name, FIXTURE.read_bytes(), "text/plain")},
        data={"model_name": model_name},
        headers=headers,
    )
    await completed_job(api, up, headers)
    models = (await api.get("/api/v1/models", headers=headers)).json()
    return next(m for m in models if m["name"] == model_name)


class TestBackupRestore:
    @pytest.mark.asyncio
    async def test_restores_backed_up_telemetry_samples(
        self, api, tmp_path, monkeypatch
    ):
        from datetime import UTC, datetime, timedelta

        from pydantic import SecretStr

        from app.modules.analytics.duckdb_projection import connect
        from app.modules.analytics.duckdb_state_intervals import (
            PrinterStateInterval,
            StateIntervalRange,
            read_fleet_state_intervals,
        )
        from app.modules.analytics.telemetry import TelemetryPrinterState as State
        from app.modules.analytics.telemetry import append_duckdb, from_snapshot

        headers = await _setup_and_login(api, tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        path = tmp_path / "analytics.duckdb"
        at = datetime(2026, 1, 1, tzinfo=UTC)
        append_duckdb(
            path,
            [from_snapshot(1, at, None, None)],
            90,
            interval=TelemetryInterval.SECONDS_5,
        )
        created = await create_backup(api, headers)
        append_duckdb(
            path,
            [from_snapshot(2, at + timedelta(seconds=5), None, None)],
            90,
            interval=TelemetryInterval.SECONDS_5,
        )

        restored = await api.post(
            f"/api/v1/backups/{created['backup_id']}/restore", headers=headers
        )

        assert restored.status_code == 200, restored.text
        with connect(path) as analytics:
            assert analytics.sql(
                "SELECT printer_id FROM printer_telemetry"
            ).fetchall() == [(1,)]
            next_slot = at + timedelta(seconds=5)
            end = next_slot + timedelta(seconds=5)
            assert read_fleet_state_intervals(
                analytics, (1, 2), StateIntervalRange(at, end)
            ) == [
                PrinterStateInterval(1, at, next_slot, State.OFFLINE),
                PrinterStateInterval(1, next_slot, end, None),
                PrinterStateInterval(2, at, end, None),
            ]

    @pytest.mark.asyncio
    async def test_manual_backup_exposes_worker_phases_through_the_jobs_api(
        self, api, tmp_path
    ):
        headers = await _setup_and_login(api, tmp_path)
        # A backup of an empty vault ends inside the hold that keeps a short
        # attempt's progress for its terminal write; a real one is watched.
        _overlay["jobs_progress_hold_seconds"] = 0.0
        accepted = await api.post("/api/v1/backups", headers=headers)
        assert accepted.status_code == 202, accepted.text
        job_id = accepted.json()["job_id"]
        seen = []
        jobs.subscribe(
            lambda status: seen.append(status) if status.job_id == job_id else None
        )

        settle_jobs()

        phases = [status.stage for status in seen]
        assert "snapshotting" in phases
        assert "archiving" in phases
        assert "verifying" in phases
        assert "publishing" in phases
        response = await api.get(f"/api/v1/jobs/{job_id}", headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["state"] == "completed"

    @pytest.mark.critical
    @pytest.mark.asyncio
    async def test_restores_after_unused_archive_inspection(
        self, api, tmp_path, e2e_db
    ):
        headers = await _setup_and_login(api, tmp_path)
        model = await _upload_and_wait(api, headers, model_name="Recoverable Benchy")
        detail = (
            await api.get(f"/api/v1/models/{model['id']}", headers=headers)
        ).json()
        file_id = detail["files"][0]["id"]
        backup = await create_backup(api, headers)
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as zipped:
            zipped.writestr("unused.gcode", FIXTURE.read_bytes())
        inspected = await api.post(
            "/api/v1/ingest/archive/inspect",
            files={"file": ("unused.zip", archive.getvalue(), "application/zip")},
            headers=headers,
        )
        await completed_job(api, inspected, headers)
        deleted = await api.delete(f"/api/v1/models/{model['id']}", headers=headers)
        assert deleted.status_code == 204, deleted.text
        purged = await api.delete(
            f"/api/v1/models/{model['id']}/purge", headers=headers
        )
        assert purged.status_code == 200, purged.text
        missing = await api.get(f"/api/v1/files/{file_id}/download", headers=headers)
        assert missing.status_code == 404, missing.text

        restored = await api.post(
            f"/api/v1/backups/{backup['backup_id']}/restore", headers=headers
        )

        assert restored.status_code == 200, restored.text
        headers = await sign_in(api)
        recovered = await api.get(f"/api/v1/models/{model['id']}", headers=headers)
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["name"] == "Recoverable Benchy"
        downloaded = await api.get(f"/api/v1/files/{file_id}/download", headers=headers)
        assert downloaded.status_code == 200, downloaded.text
        assert downloaded.content == FIXTURE.read_bytes()

    @pytest.mark.critical
    @pytest.mark.asyncio
    async def test_retains_backed_up_archive_selection(self, api, tmp_path, e2e_db):
        headers = await _setup_and_login(api, tmp_path)
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as zipped:
            zipped.writestr("pending.gcode", FIXTURE.read_bytes())
        inspected = await api.post(
            "/api/v1/ingest/archive/inspect",
            files={"file": ("pending.zip", archive.getvalue(), "application/zip")},
            headers=headers,
        )
        inspection = await completed_job(api, inspected, headers)
        backup = await create_backup(api, headers)
        restored = await api.post(
            f"/api/v1/backups/{backup['backup_id']}/restore", headers=headers
        )
        assert restored.status_code == 200, restored.text
        headers = await sign_in(api)

        selected = await api.post(
            f"/api/v1/ingest/archive/{inspection['result']['archive_id']}/select",
            json={"names": ["pending.gcode"]},
            headers=headers,
        )
        await completed_job(api, selected, headers)

        models = (await api.get("/api/v1/models", headers=headers)).json()
        assert len(models) == 1, models
        detail = (
            await api.get(f"/api/v1/models/{models[0]['id']}", headers=headers)
        ).json()
        downloaded = await api.get(
            f"/api/v1/files/{detail['files'][0]['id']}/download", headers=headers
        )
        assert downloaded.status_code == 200, downloaded.text
        assert downloaded.content == FIXTURE.read_bytes()

    @pytest.mark.asyncio
    async def test_dxf_original_survives_backup_restore(self, api, tmp_path, e2e_db):
        headers = await _setup_and_login(api, tmp_path)
        original = b"0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n"
        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("backup-drawing.dxf", original, "image/vnd.dxf")},
            data={"model_name": "Backup Drawing"},
            headers=headers,
        )
        job = await completed_job(api, uploaded, headers)
        file_id = job["file_id"]
        model_id = job["model_id"]
        backup = await create_backup(api, headers)

        artifact = e2e_db.get(File, file_id)
        assert artifact is not None
        blob_path = Path(artifact.path)
        e2e_db.close()
        deleted = await api.delete(f"/api/v1/models/{model_id}", headers=headers)
        assert deleted.status_code == 204, deleted.text
        purged = await api.delete(f"/api/v1/models/{model_id}/purge", headers=headers)
        assert purged.status_code == 200, purged.text
        assert not blob_path.exists()

        restored = await api.post(
            f"/api/v1/backups/{backup['backup_id']}/restore", headers=headers
        )
        assert restored.status_code == 200, restored.text
        headers = await sign_in(api)
        downloaded = await api.get(f"/api/v1/files/{file_id}/download", headers=headers)
        assert downloaded.status_code == 200, downloaded.text
        assert downloaded.content == original

    @pytest.mark.critical
    @pytest.mark.asyncio
    async def test_backup_wipe_restore_round_trips_through_the_real_api(
        self, api, tmp_path, e2e_db
    ):
        headers = await _setup_and_login(api, tmp_path)
        model = await _upload_and_wait(api, headers, model_name="Backup Benchy")
        model_id = model["id"]
        detail = (await api.get(f"/api/v1/models/{model_id}", headers=headers)).json()
        file_id = detail["files"][0]["id"]

        original_blob = (
            await api.get(f"/api/v1/files/{file_id}/download", headers=headers)
        ).content
        assert original_blob == FIXTURE.read_bytes()

        created = await create_backup(api, headers)
        backup_id = created["backup_id"]
        assert created["file_count"] >= 1

        listed = await api.get("/api/v1/backups", headers=headers)
        assert any(b["backup_id"] == backup_id for b in listed.json())

        # Permanently remove the model through the real API. Its cleanup removes
        # dependent rows as production requires with foreign keys enforced.
        artifact = e2e_db.get(File, file_id)
        assert artifact is not None
        blob_path = Path(artifact.path)
        assert blob_path.is_file()
        e2e_db.close()
        deleted = await api.delete(f"/api/v1/models/{model_id}", headers=headers)
        assert deleted.status_code == 204, deleted.text
        purged = await api.delete(f"/api/v1/models/{model_id}/purge", headers=headers)
        assert purged.status_code == 200, purged.text
        # Purge removes the payload while retaining the enrolled root binding.
        assert not blob_path.exists()

        gone = await api.get(f"/api/v1/models/{model_id}", headers=headers)
        assert gone.status_code == 404

        restored = await api.post(
            f"/api/v1/backups/{backup_id}/restore", headers=headers
        )
        assert restored.status_code == 200, restored.text
        headers = await sign_in(api)
        assert restored.json()["restored_files"] >= 1

        back = await api.get(f"/api/v1/models/{model_id}", headers=headers)
        assert back.status_code == 200, back.text
        assert back.json()["name"] == "Backup Benchy"

        restored_blob = (
            await api.get(f"/api/v1/files/{file_id}/download", headers=headers)
        ).content
        assert restored_blob == FIXTURE.read_bytes()

    @pytest.mark.asyncio
    async def test_a_backup_can_be_taken_after_restoring_one(
        self, api, tmp_path, e2e_db
    ):
        # The archive's database was captured while its own backup Job was
        # running. Restoring it must not bring that Job back as a backup that
        # is forever in progress.
        headers = await _setup_and_login(api, tmp_path)
        model = await _upload_and_wait(api, headers, model_name="Restored Benchy")
        created = await create_backup(api, headers)
        detail = (
            await api.get(f"/api/v1/models/{model['id']}", headers=headers)
        ).json()
        artifact = e2e_db.get(File, detail["files"][0]["id"])
        assert artifact is not None
        blob_path = Path(artifact.path)
        e2e_db.close()
        deleted = await api.delete(f"/api/v1/models/{model['id']}", headers=headers)
        assert deleted.status_code == 204, deleted.text
        purged = await api.delete(
            f"/api/v1/models/{model['id']}/purge", headers=headers
        )
        assert purged.status_code == 200, purged.text
        assert not blob_path.exists()
        restored = await api.post(
            f"/api/v1/backups/{created['backup_id']}/restore", headers=headers
        )
        assert restored.status_code == 200, restored.text
        headers = await sign_in(api)

        again = await create_backup(api, headers)

        assert again["backup_id"] != created["backup_id"]

    @pytest.mark.asyncio
    async def test_restore_of_unknown_backup_id_is_404(self, api, tmp_path, e2e_db):
        headers = await _setup_and_login(api, tmp_path)
        resp = await api.post(
            "/api/v1/backups/not-a-real-backup-id/restore", headers=headers
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "backup_not_found"


class TestDelete:
    @pytest.mark.asyncio
    async def test_delete_backup_removes_it_from_listing(self, api, tmp_path, e2e_db):
        headers = await _setup_and_login(api, tmp_path)
        await _upload_and_wait(api, headers, model_name="Deletable Backup Benchy")

        backup_id = (await create_backup(api, headers))["backup_id"]

        deleted = await api.delete(f"/api/v1/backups/{backup_id}", headers=headers)
        assert deleted.status_code == 200, deleted.text
        assert deleted.json() == {"backup_id": backup_id, "deleted": True}

        listed = (await api.get("/api/v1/backups", headers=headers)).json()
        assert all(b["backup_id"] != backup_id for b in listed)

        missing = await api.get(f"/api/v1/backups/{backup_id}", headers=headers)
        assert missing.status_code == 404
