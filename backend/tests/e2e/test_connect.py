"""A mixed remote lab through real API, database, storage, hub and gateway socket."""

import asyncio
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlmodel import select

from app.core.config import _overlay
from app.db.models import AuditLog, PrinterDispatchLease, PrintJob
from app.main import app
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import a_gcode_artifact, content
from tests.fakes.connect_gateway import FINGERPRINT, Gateway, approval
from tests.fixtures.three_mf_projects import build_sliced_project

SITES = "/api/v1/connect/sites"
FARM = SITES + "/farm"
pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def farm(api, superuser_headers, monkeypatch):
    gateway = Gateway()
    api.headers.update(superuser_headers)
    with TemporaryDirectory() as root:
        monkeypatch.setitem(_overlay, "connect_dir", root)
        server = await asyncio.start_unix_server(
            gateway.serve, Path(root) / "farm.sock"
        )
        async with server:
            try:
                yield gateway
            finally:
                await app.state.printer_hub.stop_all()


async def _bind(api, name="moon"):
    response = await api.post(FARM + "/bind", json=approval(name))
    assert response.status_code == 201, response.text
    return response.json()


async def _upload(api, db, printer_id, *, project=False, spool_id=None):
    revision = a_gcode_artifact(db, f"remote-copy-{printer_id}", dispatchable=True)
    data = build_sliced_project(plate_numbers=(1,)) if project else content.gcode()
    payload = {"file_id": revision.id}
    if spool_id is not None:
        payload["spool_id"] = spool_id
    if project:
        revision.original_filename = "demo.gcode.3mf"
        payload["plate_index"] = 1
    revision.sha256 = hashlib.sha256(data).hexdigest()
    revision.size_bytes = len(data)
    db.add(revision)
    db.commit()
    get_backend().write_bytes(data, revision.path)
    path = f"/api/v1/printers/{printer_id}"
    sent = await api.post(f"{path}/send", json=payload)
    assert sent.status_code == 200, sent.text
    return {
        "remote_filename": sent.json()["remote_filename"],
        "operation_id": str(uuid4()),
    }, data


class TestPairing:
    async def test_approval_history_excludes_secrets(self, api, farm, e2e_db):
        farm.state = "unpaired"
        invite = await api.post(FARM + "/invite")
        assert (
            invite.status_code == 200 and invite.headers["cache-control"] == "no-store"
        )
        assert invite.json() == {"invitation": "single-use-secret"}
        pending = await api.get(SITES)
        assert pending.json()["sites"][0]["state"] == "pending"
        denied = await api.post(FARM + "/bind", json=approval("moon"))
        assert denied.status_code == 409
        for action in ("approve", "revoke"):
            result = await api.post(
                FARM + "/" + action, json={"fingerprint": FINGERPRINT}
            )
            assert result.status_code == 204, result.text
        audit = e2e_db.exec(
            select(AuditLog).where(AuditLog.resource_type == "connect_site")
        ).all()
        assert {item.action for item in audit} == {
            "connect.invite",
            "connect.approve",
            "connect.revoke",
        }
        assert all(
            "single-use-secret" not in item.diff_json and item.actor_id
            for item in audit
        )

    async def test_binds_only_approved_devices(self, api, farm):
        stale = await api.post(
            FARM + "/bind", json={**approval("moon"), "generation": "0" * 64}
        )
        assert stale.status_code == 409
        for device in ("moon", "bambu"):
            printer = await _bind(api, device)
            assert printer["connect_site"] == "farm"
            assert not printer["moonraker_url"] and not printer["bambu_host"]
            assert (
                printer["capabilities"]["can_upload"]
                and printer["capabilities"]["can_start"]
            )
            assert not printer["capabilities"]["can_list_files"]
            path = f"/api/v1/printers/{printer['id']}"
            checks = await api.get(path + "/diagnostics")
            assert checks.status_code == 200 and checks.json()["ok"], checks.text
            assert any(
                r["op"] == "status" and r["printer"] == device for r in farm.calls
            )
            duplicate = await api.post(FARM + "/bind", json=approval(device))
            assert duplicate.status_code == 409
        inventory = (await api.get(SITES)).json()["sites"][0]["printers"]
        assert [p["id"] for p in inventory if p["printer_id"]] == ["moon", "bambu"]


class TestDispatch:
    async def test_remote_moonraker_cannot_authorize_spoolman_writeback(
        self, api, e2e_db, farm
    ):
        from app.modules.administration import runtime_config

        printer = await _bind(api)
        runtime_config.set_spoolman_config(e2e_db, base_url="http://spoolman.invalid")
        runtime_config.set_spoolman_write_enabled(e2e_db, True)
        runtime_config.set_spoolman_enabled(e2e_db, True)
        result = await api.get(f"/api/v1/spoolman/printers/{printer['id']}/ownership")
        assert result.status_code == 200, result.text
        assert result.json()["owner"] == "unknown"
        assert result.json()["reason"] == "provider_unsupported"
        assert {call["op"] for call in farm.calls} <= {"site", "status"}

    @pytest.mark.critical
    @pytest.mark.parametrize("device", ["moon", "bambu"])
    async def test_upload_only_then_explicit_start(self, api, e2e_db, farm, device):
        printer = await _bind(api, device)
        path = f"/api/v1/printers/{printer['id']}"
        start, data = await _upload(
            api, e2e_db, printer["id"], project=device == "bambu", spool_id=77
        )
        assert farm.files == {start["remote_filename"]: data} and not farm.starts
        inventory = await api.get(path + "/files")
        assert inventory.status_code == 200 and len(inventory.json()) == 1
        receipt = inventory.json()[0]
        assert receipt["matched_by"] == "upload_history"
        assert receipt["sha256"] == hashlib.sha256(data).hexdigest()
        upload = e2e_db.exec(
            select(PrintJob).where(
                PrintJob.printer_id == printer["id"],
                PrintJob.remote_filename == start["remote_filename"],
            )
        ).one()
        assert upload.spool_id == 77
        assert upload.start_requested_at is None and upload.start_confirmed_at is None
        result = await api.post(path + "/start", json=start)
        assert result.status_code == 200, result.text
        run = e2e_db.get(PrintJob, result.json()["id"])
        assert run.id != upload.id
        assert run.spool_id is None and run.spool_selection_target is None
        assert run.start_requested_at is not None
        assert run.start_confirmed_at >= run.start_requested_at
        assert e2e_db.get(PrinterDispatchLease, printer["id"]) is None
        repeated = await api.post(path + "/start", json=start)
        assert (
            repeated.status_code == 409
            and repeated.json()["detail"] == "connect_duplicate_start"
        )
        assert len(farm.starts) == 1
        audit = {
            row.action: json.loads(row.diff_json)
            for row in e2e_db.exec(select(AuditLog))
            if row.action in {"connect.start", "connect.upload"} and row.actor_id
        }
        assert audit["connect.upload"]["result"] == "published"
        assert audit["connect.start"]["result"] == "started"
        assert audit["connect.start"]["printer"] == device
        command = farm.starts[0]
        assert audit["connect.start"]["operation"] == command["operation"]
        assert command["sha256"] == receipt["sha256"]
        assert command["name"] == start["remote_filename"]
        assert command["operation"] == start["operation_id"].replace("-", "")
        assert command["plate"] == (1 if device == "bambu" else None)
        assert bool(command["subtask"]) == (device == "bambu")

    async def test_uncertain_start_stays_fenced_until_both_sides_resolve(
        self, api, e2e_db, farm
    ):
        printer = await _bind(api)
        path = f"/api/v1/printers/{printer['id']}"
        start, _ = await _upload(api, e2e_db, printer["id"])
        farm.fail_start = True
        lost = await api.post(path + "/start", json=start)
        assert (
            lost.status_code == 502
            and lost.json()["detail"] == "dispatch_outcome_unknown"
        ), lost.text
        blocked = await api.post(
            path + "/start", json={**start, "operation_id": str(uuid4())}
        )
        assert blocked.status_code == 409 and len(farm.starts) == 1
        assert (await api.delete(path)).status_code == 409
        job = e2e_db.exec(
            select(PrintJob).where(PrintJob.error == "dispatch_outcome_unknown")
        ).one()
        assert job.start_requested_at is not None and job.start_confirmed_at is None
        resolve = f"/api/v1/fleet/queue/{job.id}/resolve-dispatch"
        farm.fail_resolution = True
        rejected = await api.post(resolve, json={"resolution": "did_not_print"})
        assert rejected.status_code == 409
        assert e2e_db.get(PrinterDispatchLease, printer["id"]) is not None
        farm.fail_resolution = False
        settled = await api.post(resolve, json={"resolution": "did_not_print"})
        assert settled.status_code == 200 and not settled.json()["retryable"], (
            settled.text
        )
        e2e_db.expire_all()
        assert e2e_db.get(PrinterDispatchLease, printer["id"]) is None
        assert farm.calls[-1]["operation"] == start["operation_id"].replace("-", "")

    async def test_no_remote_shortcuts(self, api, e2e_db, farm):
        printer = await _bind(api)
        path = f"/api/v1/printers/{printer['id']}"
        artifact = a_gcode_artifact(e2e_db, dispatchable=True)
        for endpoint, body in [
            (path + "/send", {"file_id": artifact.id, "start_print": True}),
            (
                path + "/send",
                {"file_id": artifact.id, "remote_filename": "external.gcode"},
            ),
            (path + "/start", {"remote_filename": "external.gcode"}),
            (
                path + "/start",
                {"remote_filename": "external.gcode", "operation_id": str(uuid4())},
            ),
            (path + "/files/sync", {}),
            (
                "/api/v1/fleet/queue",
                {"file_id": artifact.id, "printer_id": printer["id"]},
            ),
        ]:
            result = await api.post(endpoint, json=body)
            assert result.status_code == 409, (endpoint, result.text)
        edited = await api.patch(path, json={"moonraker_url": "http://127.0.0.1"})
        assert edited.status_code == 409, edited.text
        assert not farm.files and not farm.starts

    async def test_local_policy_is_a_ceiling(self, api, farm):
        for key in ("monitor", "upload"):
            printer = await _bind(api, key)
            assert printer["capabilities"]["can_upload"] == (key == "upload")
            assert not printer["capabilities"]["can_start"]
            result = await api.post(
                f"/api/v1/printers/{printer['id']}/start",
                json={"remote_filename": "file.gcode", "operation_id": str(uuid4())},
            )
            assert result.status_code == 409 and not farm.starts

    async def test_revoked_authority_during_staging_never_publishes(
        self, api, e2e_db, farm
    ):
        from app.db.models import User

        printer = await _bind(api)
        revision = a_gcode_artifact(e2e_db)
        data = content.gcode()
        revision.sha256 = hashlib.sha256(data).hexdigest()
        revision.size_bytes = len(data)
        e2e_db.add(revision)
        e2e_db.commit()
        get_backend().write_bytes(data, revision.path)

        def revoke_actor():
            actor = e2e_db.exec(select(User).where(User.username == "e2e-admin")).one()
            actor.auth_version += 1
            e2e_db.add(actor)
            e2e_db.commit()

        farm.before_publish = revoke_actor
        result = await api.post(
            f"/api/v1/printers/{printer['id']}/send", json={"file_id": revision.id}
        )
        assert (
            result.status_code == 403
            and result.json()["detail"] == "printer_permission_denied"
        ), result.text
        assert not farm.files and not farm.starts
        assert e2e_db.get(PrinterDispatchLease, printer["id"]) is None

    async def test_restoring_a_vault_invalidates_previous_grants(
        self, api, e2e_db, farm
    ):
        from app.db.models import LibraryRevision

        printer = await _bind(api)
        revision = e2e_db.get(LibraryRevision, 1)
        revision.epoch = uuid4().hex
        e2e_db.add(revision)
        e2e_db.commit()
        sites = await api.get(SITES)
        assert not any(
            row["printer_id"] for row in sites.json()["sites"][0]["printers"]
        )
        path = f"/api/v1/printers/{printer['id']}"
        result = await api.post(path + "/send", json={"file_id": 1})
        assert (
            result.status_code == 409
            and result.json()["detail"] == "connect_binding_changed"
        ), result.text
        assert not farm.files and not farm.starts

    @pytest.mark.parametrize("retire", [True, False], ids=["revoked", "reconfigured"])
    async def test_old_fence_requires_administrator_after_binding_change(
        self, api, farm, e2e_db, retire
    ):
        from app.db.models import Printer, PrinterRole
        from tests.factories import bearer, build_user, grant_printer_role

        printer = await _bind(api)
        path = f"/api/v1/printers/{printer['id']}"
        start, _ = await _upload(api, e2e_db, printer["id"])
        farm.fail_start = True
        lost = await api.post(path + "/start", json=start)
        assert lost.status_code == 502
        if retire:
            revoked = await api.post(
                FARM + "/revoke", json={"fingerprint": FINGERPRINT}
            )
            assert revoked.status_code == 204
            printers = (await api.get("/api/v1/printers")).json()
            assert printers[0]["status"] == "offline"
            assert not printers[0]["capabilities"]["can_start"]
        else:
            farm.generation = "e" * 64

        operator = build_user(e2e_db)
        grant_printer_role(
            e2e_db, operator, e2e_db.get(Printer, printer["id"]), PrinterRole.CONTROL
        )
        job = e2e_db.exec(
            select(PrintJob).where(PrintJob.error == "dispatch_outcome_unknown")
        ).one()
        resolve = f"/api/v1/fleet/queue/{job.id}/resolve-dispatch"
        decision = {"resolution": "did_not_print"}
        denied = await api.post(resolve, json=decision, headers=bearer(operator))
        assert denied.status_code == 403
        assert not any(c["op"] == "resolve" for c in farm.calls)
        settled = await api.post(resolve, json=decision)
        assert settled.status_code == 200 and not settled.json()["retryable"], (
            settled.text
        )
        operations = [c for c in farm.calls if c["op"] == "resolve"]
        if retire:
            assert not operations
            retired = e2e_db.exec(
                select(AuditLog).where(AuditLog.action == "connect.retire")
            ).one()
            assert retired.actor_id and retired.resource_id == printer["id"]
        else:
            assert (
                len(operations) == 1 and operations[0]["generation"] == farm.generation
            )
            assert operations[0]["operation"] == start["operation_id"].replace("-", "")
        assert len(farm.starts) == 1
