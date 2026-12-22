"""E2E: a missing derived thumbnail is found and safely regenerated.

This is the headline maintenance journey through the real ingest and audit
routers: upload a mesh, remove only its derived thumbnail, audit, repair, then
audit again.  It deliberately never mutates the primary Artifact bytes.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import func
from sqlmodel import select

from app.core.config import _overlay
from app.db.models import Model, StorageDeleteIntent
from app.modules.backups.backup import targets
from app.modules.backups.gc_planner import run_scheduled_gc
from app.modules.storage.storage_backend.runtime import get_backend, init_backend
from tests.e2e._jobs import create_backup, settle
from tests.factories import build_blocked_backup_deletion
from tests.fakes.versioned_s3 import versioned_s3

_STL = b"""solid audit_fixture
facet normal 0 0 1
 outer loop
  vertex 0 0 0
  vertex 1 0 0
  vertex 0 1 0
 endloop
endfacet
endsolid audit_fixture
"""


async def _setup_and_login(api, tmp_path) -> dict[str, str]:
    response = await api.post(
        "/api/v1/setup",
        json={
            "username": "owner",
            "password": "Password123",
            "storage_backend": "local",
            "data_dir": str(tmp_path / "files"),
            "thumb_dir": str(tmp_path / "thumbs"),
        },
    )
    assert response.status_code == 201, response.text
    init_backend()
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def _await_job(api, headers: dict[str, str], job_id: str) -> dict:
    settle()
    response = await api.get(f"/api/v1/jobs/{job_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _run_due_audit(session) -> int:
    """Let the ``administration.audit`` source admit the due policy, and run it.

    Returns the id of the newest run: the one the due policy just admitted.
    """
    from app.db.models import JobKind, VaultAuditRun
    from app.modules.work import nudge

    nudge(JobKind.ADMINISTRATION_AUDIT)
    settle()
    session.expire_all()
    run_id = session.exec(select(func.max(VaultAuditRun.id))).one()
    assert run_id is not None
    return run_id


class TestVaultAudit:
    @pytest.mark.asyncio
    async def test_a_quick_audit_repairs_a_missing_thumbnail(
        self, api, tmp_path, e2e_db
    ):
        headers = await _setup_and_login(api, tmp_path)
        upload = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("audit-fixture.stl", _STL, "model/stl")},
            data={"model_name": "Audit fixture"},
            headers=headers,
        )
        assert upload.status_code == 202, upload.text
        assert (await _await_job(api, headers, upload.json()["job_id"]))[
            "state"
        ] == "completed"

        model = e2e_db.exec(select(Model).where(Model.name == "Audit fixture")).one()
        assert model.thumbnail_file_id is not None
        assert model.thumbnail_path is not None
        backend = get_backend()
        assert backend.exists(model.thumbnail_path)
        # Simulate out-of-band loss; unchecked application deletes are disabled.
        Path(model.thumbnail_path).unlink()

        started = await api.post(
            "/api/v1/maintenance/audits", json={"mode": "quick"}, headers=headers
        )
        assert started.status_code == 202, started.text
        settle()
        audited = await api.get(
            f"/api/v1/maintenance/audits/{started.json()['id']}", headers=headers
        )
        assert audited.status_code == 200, audited.text
        finding = next(
            item
            for item in audited.json()["findings"]
            if item["code"] == "thumbnail_missing"
        )
        assert finding["repair_action"] == "regenerate_thumbnail"

        repaired = await api.post(
            f"/api/v1/maintenance/findings/{finding['id']}/repair", headers=headers
        )
        assert repaired.status_code == 200, repaired.text
        assert repaired.json()["state"] == "resolved"
        # The repair re-queued the thumbnail derivative; it lands once it runs.
        settle()
        e2e_db.refresh(model)
        assert model.thumbnail_path is not None
        assert backend.exists(model.thumbnail_path)

        rerun = await api.post(
            "/api/v1/maintenance/audits", json={"mode": "quick"}, headers=headers
        )
        assert rerun.status_code == 202, rerun.text
        settle()
        healthy = await api.get(
            f"/api/v1/maintenance/audits/{rerun.json()['id']}", headers=headers
        )
        assert healthy.status_code == 200, healthy.text
        assert "thumbnail_missing" not in {
            item["code"] for item in healthy.json()["findings"]
        }


class TestScheduledVaultAudit:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "repair_action, code",
        [
            ("reparse_metadata", "metadata_missing"),
            ("regenerate_thumbnail", "thumbnail_missing"),
        ],
    )
    async def test_scheduled_audit_records_verified_recovery(
        self, api, tmp_path, e2e_db, fakes, repair_action, code
    ):
        from app.core.time import utcnow
        from app.db.models import Metadata, VaultAuditEvent, VaultAuditPolicy

        headers = await _setup_and_login(api, tmp_path)

        assert (
            await api.put(
                "/api/v1/notifications", headers=headers, json={"enabled": True}
            )
        ).status_code == 200
        channel = await api.post(
            "/api/v1/notifications/channels",
            headers=headers,
            json={
                "name": "audit-e2e",
                "target": "webhook",
                "config": {"url": fakes.webhook_url},
                "events": ["storage_regression", "storage_recovery"],
            },
        )
        assert channel.status_code in (200, 201), channel.text
        upload = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("scheduled.stl", _STL, "model/stl")},
            data={"model_name": "Scheduled fixture"},
            headers=headers,
        )
        assert (await _await_job(api, headers, upload.json()["job_id"]))[
            "state"
        ] == "completed"
        if repair_action == "reparse_metadata":
            for metadata in e2e_db.exec(select(Metadata)).all():
                e2e_db.delete(metadata)
            e2e_db.commit()
        else:
            model = e2e_db.exec(select(Model)).one()
            Path(model.thumbnail_path).unlink()
        now = utcnow()
        response = await api.put(
            "/api/v1/maintenance/audit-policies/quick",
            headers=headers,
            json={
                "enabled": True,
                "start_time": now.strftime("%H:%M"),
                "auto_repair": False,
                "notification_cooldown_minutes": 0,
                "notification_threshold": "info",
                "repair_actions": [repair_action],
            },
        )
        assert response.status_code == 200, response.text
        policy = e2e_db.get(VaultAuditPolicy, "quick")
        policy.next_due_at = now
        e2e_db.add(policy)
        e2e_db.commit()
        # Settling runs the audit and the notification Job its event enqueued.
        run_id = _run_due_audit(e2e_db)
        assert [row.json["event"] for row in fakes.recorder.for_target("webhook")] == [
            "storage_regression"
        ]
        # The unchanged next successful run is quiet, then explicitly enable repair.
        e2e_db.expire_all()
        policy = e2e_db.get(VaultAuditPolicy, "quick")
        policy.next_due_at = utcnow()
        e2e_db.add(policy)
        e2e_db.commit()
        unchanged_id = _run_due_audit(e2e_db)
        assert unchanged_id != run_id
        assert len(fakes.recorder.for_target("webhook")) == 1
        enabled = await api.put(
            "/api/v1/maintenance/audit-policies/quick",
            headers=headers,
            json={
                "expected_revision": policy.revision,
                "auto_repair": True,
                "repair_actions": [repair_action],
            },
        )
        assert enabled.status_code == 200, enabled.text
        e2e_db.expire_all()
        policy = e2e_db.get(VaultAuditPolicy, "quick")
        policy.next_due_at = utcnow()
        e2e_db.add(policy)
        e2e_db.commit()
        run_id = _run_due_audit(e2e_db)
        audited = await api.get(f"/api/v1/maintenance/audits/{run_id}", headers=headers)
        assert audited.json()["state"] == "completed", audited.text
        finding = next(row for row in audited.json()["findings"] if row["code"] == code)
        assert finding["state"] == "resolved"
        events = e2e_db.exec(
            select(VaultAuditEvent).where(VaultAuditEvent.run_id == run_id)
        ).all()
        assert {row.event_type for row in events} == {"storage_recovery"}
        assert e2e_db.exec(select(Metadata)).first() is not None
        assert len(fakes.recorder.for_target("webhook")) == 2
        received = fakes.recorder.for_target("webhook")
        assert {row.json["event"] for row in received} == {
            "storage_regression",
            "storage_recovery",
        }
        for row in received:
            data = row.json["data"]
            assert data["maintenance_path"] == "/settings?section=maintenance"
            assert data["duration_s"] >= 0
            assert "scheduled.stl" not in str(row.json)
        history = await api.get("/api/v1/maintenance/audits", headers=headers)
        assert any(
            row["id"] == run_id and row["trigger"] == "scheduled"
            for row in history.json()
        )

    @pytest.mark.asyncio
    async def test_scheduled_full_audit_finds_authoritative_corruption(
        self, api, tmp_path, e2e_db
    ):
        from app.core.time import utcnow
        from app.db.models import File, VaultAuditEvent, VaultAuditPolicy

        headers = await _setup_and_login(api, tmp_path)
        upload = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("corrupt.stl", _STL, "model/stl")},
            data={"model_name": "Corrupt fixture"},
            headers=headers,
        )
        assert (await _await_job(api, headers, upload.json()["job_id"]))[
            "state"
        ] == "completed"
        artifact = e2e_db.exec(select(File)).one()
        original = Path(artifact.path).read_bytes()
        Path(artifact.path).write_bytes(b"X" + original[1:])
        now = utcnow()
        response = await api.put(
            "/api/v1/maintenance/audit-policies/full",
            headers=headers,
            json={
                "enabled": True,
                "cadence": "monthly",
                "full_cost_acknowledged": True,
                "start_time": now.strftime("%H:%M"),
            },
        )
        assert response.status_code == 200, response.text
        policy = e2e_db.get(VaultAuditPolicy, "full")
        policy.next_due_at = now
        e2e_db.add(policy)
        e2e_db.commit()
        run_id = _run_due_audit(e2e_db)
        audited = await api.get(f"/api/v1/maintenance/audits/{run_id}", headers=headers)
        assert "owned_blob_hash_mismatch" in {
            row["code"] for row in audited.json()["findings"]
        }
        assert any(
            row.event_type == "storage_regression"
            for row in e2e_db.exec(
                select(VaultAuditEvent).where(VaultAuditEvent.run_id == run_id)
            ).all()
        )
        assert Path(artifact.path).read_bytes() == b"X" + original[1:]

    @pytest.mark.asyncio
    async def test_scheduled_full_audit_verifies_backup_with_capacity_callbacks(
        self, api, tmp_path, e2e_db
    ):
        from app.core.time import utcnow
        from app.db.models import CapacityReservation, VaultAuditPolicy

        headers = await _setup_and_login(api, tmp_path)
        await create_backup(api, headers)
        now = utcnow()
        configured = await api.put(
            "/api/v1/maintenance/audit-policies/full",
            headers=headers,
            json={
                "enabled": True,
                "full_cost_acknowledged": True,
                "start_time": now.strftime("%H:%M"),
            },
        )
        assert configured.status_code == 200, configured.text
        policy = e2e_db.get(VaultAuditPolicy, "full")
        policy.next_due_at = now
        e2e_db.add(policy)
        e2e_db.commit()

        run_id = _run_due_audit(e2e_db)
        audited = await api.get(f"/api/v1/maintenance/audits/{run_id}", headers=headers)
        assert audited.status_code == 200, audited.text
        body = audited.json()
        assert body["state"] == "completed", body
        assert body["bytes_read"] > 0
        assert not [row for row in body["findings"] if row["resource_type"] == "backup"]
        e2e_db.expire_all()
        assert e2e_db.get(VaultAuditPolicy, "full").last_success_at is not None
        assert e2e_db.get(CapacityReservation, f"audit:{run_id}") is None


class TestBlockedBackupDeletion:
    @pytest.mark.asyncio
    async def test_an_administrator_retries_a_deletion_an_earlier_release_stopped(
        self, api, tmp_path, e2e_db
    ):
        headers = await _setup_and_login(api, tmp_path)
        with versioned_s3() as store:
            _overlay.update(
                {
                    "backup_s3_bucket": "bucket",
                    "backup_s3_endpoint_url": store.endpoint,
                    "backup_s3_region": "us-east-1",
                    "backup_s3_access_key": "test-access",
                    "backup_s3_secret_key": "test-secret",
                }
            )
            target = targets._get_backup_s3_target()
            assert target is not None
            intent = build_blocked_backup_deletion(
                e2e_db, provider_ref=target.provider_ref, version_id="old"
            )
            locator = f"bucket/{intent.key}"
            store.put(locator, "old", b"old!")
            store.put(locator, "new", b"new!")

            started = await api.post(
                "/api/v1/maintenance/audits", json={"mode": "quick"}, headers=headers
            )
            assert started.status_code == 202, started.text
            settle()
            audited = await api.get(
                f"/api/v1/maintenance/audits/{started.json()['id']}", headers=headers
            )
            [finding] = [
                item
                for item in audited.json()["findings"]
                if item["code"] == "backup_deletion_blocked"
            ]
            assert store.requests == []

            repair = f"/api/v1/maintenance/findings/{finding['id']}/repair"
            store.denied = True
            waiting = await api.post(repair, headers=headers)
            assert waiting.status_code == 503, waiting.text
            assert waiting.json()["detail"] == "backup_deletion_pending"

            store.denied = False
            e2e_db.expire_all()
            row = e2e_db.get(StorageDeleteIntent, intent.id)
            row.next_attempt_at = None
            e2e_db.add(row)
            e2e_db.commit()
            run_scheduled_gc()

            repaired = await api.post(repair, headers=headers)
            assert repaired.status_code == 200, repaired.text
            assert repaired.json()["state"] == "resolved"
            assert store.objects == {locator: {"new": b"new!"}}
            assert store.markers == []
