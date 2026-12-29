"""The same printer API across four very different machines.

Bambu, PrusaLink, OctoPrint and Elegoo Centauri expose completely different protocols —
MQTT, a REST API with a digest login, an API key, a proprietary websocket — and the point
of this router is that a caller never sees the difference. So these tests drive the same
endpoints against each provider and assert the same *shape* of answer, with the provider
seam standing in for the machine.

What is provider-specific and does show through: the connection details each one requires,
and the operations only some of them support. A machine that cannot do something must say
so clearly rather than accepting the request and quietly doing nothing.
"""

from __future__ import annotations

import asyncio
import hashlib
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    File,
    FileType,
    Printer,
    PrinterDispatchLease,
    PrinterFile,
    PrinterProvider,
    PrinterRole,
    PrintJob,
    PrintJobFeedAssignment,
    PrintJobSpool,
    SpoolReservationAttempt,
    SpoolReservationPlan,
    StockAttemptState,
)
from app.db.session import get_session_factory
from app.modules.administration import runtime_config
from app.modules.library import trash
from app.modules.printing import (
    connection_checks,
    printer_provider,
    spoolman,
    spoolman_editing,
)
from app.modules.printing.printer_files import (
    build_traceable_remote_filename,
    sync_printer_files,
)
from app.modules.printing.printer_jobs import TransferReceipt
from app.modules.printing.printer_provider import BambuLanProvider, ProviderError
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import build_file, build_model, build_printer, build_stored_file
from tests.factories.stock_reservations import build_plain_demand

_FEED = {
    "filament_index": 0,
    "slot_key": "ams:0:0",
    "expected_material": "PLA",
    "expected_color": "#FF0000",
}


@pytest.fixture(autouse=True)
def _use_threaded_db(threaded_hub_db: None) -> None:
    """Printer creation starts real polling before the request session closes."""


@pytest.fixture
def bambu_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Commands a ready Bambu received, with its transport replaced."""
    calls: list[str] = []

    async def query_status(_provider):
        calls.append("query_status")
        return {"result": {"status": {"print_stats": {"state": "standby"}}}}

    async def upload(_provider, local_path, _remote_filename):
        assert local_path.read_bytes() == b"G28\n"
        calls.append("upload")
        return {"ok": True}

    async def start(_provider, _remote_filename):
        calls.append("start")
        return {"ok": True}

    monkeypatch.setattr(BambuLanProvider, "query_status", query_status)
    monkeypatch.setattr(BambuLanProvider, "upload", upload)
    monkeypatch.setattr(BambuLanProvider, "start", start)
    return calls


def _stored_revision(
    session: Session,
    *,
    filename: str = "part.gcode",
    file_type: str = "gcode",
    trashed: bool = False,
    model_trashed: bool = False,
):
    """A revision whose bytes are still in storage, whatever its trash state."""
    artifact = build_file(
        session,
        build_model(session, trashed=model_trashed),
        filename=filename,
        file_type=file_type,
        trashed=trashed,
    )
    get_backend().write_bytes(b"G28\n", artifact.path)
    return artifact


def _owned_revision(session: Session) -> File:
    """A revision with the storage receipt a purge requires."""
    return build_stored_file(
        session,
        get_backend(),
        build_model(session),
        filename="part.gcode",
        file_type=FileType.GCODE,
        data=b"G28\n",
    )


def _recorded_work(session: Session) -> list[object]:
    """Everything a send can persist: work, its lease, reservations, inventory."""
    session.expire_all()
    return [
        row
        for table in (
            PrintJob,
            PrinterDispatchLease,
            PrintJobSpool,
            PrintJobFeedAssignment,
            SpoolReservationPlan,
            SpoolReservationAttempt,
            PrinterFile,
        )
        for row in session.exec(select(table)).all()
    ]


def _withdraw_before_reply(monkeypatch, client, headers, artifact, operation):
    """Commit through a second HTTP request after the provider receives the command."""
    url = f"/api/v1/models/{artifact.model_id}/files/{artifact.id}/revision"
    command = getattr(BambuLanProvider, operation)

    removed: list[int] = []

    async def reply(provider, *args):
        result = await command(provider, *args)
        if not removed:
            removal = await asyncio.to_thread(client.delete, url, headers=headers)
            removed.append(removal.status_code)
            assert removal.status_code == 200, removal.text
        return result

    monkeypatch.setattr(BambuLanProvider, operation, reply)


def _trash_revision(session: Session, file_id: int) -> None:
    session.get_one(File, file_id).deleted_at = utcnow()


def _purge_revision(session: Session, file_id: int) -> None:
    trash.hard_delete_file(session, session.get_one(File, file_id))


def _withdraw_during_storage_check(monkeypatch, file_id, withdraw):
    """Commit from a second session once storage has confirmed the bytes."""
    backend = type(get_backend())
    exists = backend.exists
    confirmed: list[bool] = []

    def check(self, key):
        found = exists(self, key)
        if not confirmed:
            confirmed.append(found)
            with get_session_factory().session() as session:
                withdraw(session, file_id)
                session.commit()
        return found

    monkeypatch.setattr(backend, "exists", check)
    return confirmed


class TestPrinterCapabilities:
    def test_reads_capabilities_from_the_serving_registry(
        self, client, auth_headers, db_session, monkeypatch
    ):
        adapter = printer_provider.MoonrakerProvider

        class NoInventory(adapter):
            capabilities = replace(
                adapter.capabilities,
                supported=adapter.capabilities.supported
                - {printer_provider.Capability.LIST_FILES},
            )

        printer = build_printer(db_session, moonraker_url="http://10.0.0.1:7125")
        path = f"/api/v1/printers/{printer.id}"
        initial = client.app.state.printer_provider_registry
        monkeypatch.setitem(
            printer_provider.PROVIDERS, PrinterProvider.MOONRAKER, NoInventory
        )
        alternate = printer_provider.build_provider_registry()
        monkeypatch.setattr(adapter, "info", AsyncMock(return_value={}))
        monkeypatch.setattr(
            adapter, "query_status", AsyncMock(return_value={"result": {"status": {}}})
        )
        listing = AsyncMock(return_value=[])
        monkeypatch.setattr(adapter, "list_files", listing)

        def read(url):
            response = client.get(url, headers=auth_headers)
            assert response.status_code == 200
            return response.json()

        try:
            for registry, expected in [(alternate, False), (initial, True)]:
                client.app.state.printer_provider_registry = registry
                summaries = read("/api/v1/health/details")["components"][
                    "printer_providers"
                ]["providers"]
                for body in [
                    next(row for row in summaries if row["provider"] == "moonraker"),
                    read("/api/v1/printers")[0],
                    read(path),
                    read(f"{path}/status")["printer"],
                    read(f"{path}/diagnostics"),
                ]:
                    assert body["capabilities"]["can_list_files"] is expected
                response = client.post(f"{path}/files/sync", headers=auth_headers)
                assert response.status_code == (200 if expected else 409)
                assert listing.await_count == int(expected)
        finally:
            client.app.state.printer_provider_registry = initial


class TestBambuPrinter:
    def test_create_bambu_with_required_fields(self, client: TestClient, auth_headers):
        resp = client.post(
            "/api/v1/printers",
            json={
                "name": "Bambu P1S",
                "provider": "bambu_lan",
                "bambu_host": "192.168.1.50",
                "bambu_serial": "01P00A000000123",
                "bambu_access_code": "access",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["provider"] == "bambu_lan"
        assert body["capabilities"]["can_upload"] is True
        assert body["capabilities"]["can_start"] is True
        assert body["capabilities"]["can_pause"] is True
        assert body["capabilities"]["can_list_files"] is True

    def test_create_bambu_missing_fields_422(self, client: TestClient, auth_headers):
        resp = client.post(
            "/api/v1/printers",
            json={"name": "Bambu", "provider": "bambu_lan"},
            headers=auth_headers,
        )
        assert resp.status_code == 422

    def test_bambu_send_uploads_when_ready(
        self, client: TestClient, db_session: Session, auth_headers, tmp_path
    ):

        m = build_model(db_session, name="Model", slug="model-bambu", hash="x" * 64)

        f = build_file(
            db_session,
            m,
            path="/data/model.gcode",
            filename="model.gcode",
            file_type="gcode",
            version=1,
            size_bytes=100,
            sha256="y" * 64,
        )

        p = build_printer(
            db_session,
            name="Bambu",
            provider="bambu_lan",
            moonraker_url="",
            bambu_host="192.168.1.50",
            bambu_serial="01P00A000000123",
            bambu_access_code="access",
        )

        local = tmp_path / "model.gcode"
        local.write_text("G28\n")

        class FakeBackend:
            def exists(self, _path):
                return True

            @contextmanager
            def local_path(self, _path):
                yield local

        with (
            patch("app.api.v1.printers.get_backend", return_value=FakeBackend()),
            patch(
                "app.modules.printing.printer_provider.BambuLanProvider.query_status",
                new_callable=AsyncMock,
                return_value={
                    "result": {"status": {"print_stats": {"state": "standby"}}}
                },
            ),
            patch(
                "app.modules.printing.printer_provider.BambuLanProvider.upload",
                new_callable=AsyncMock,
                return_value={"ok": True},
            ) as upload,
        ):
            resp = client.post(
                f"/api/v1/printers/{p.id}/send",
                json={"file_id": f.id, "start_print": False},
                headers=auth_headers,
            )
        assert resp.status_code == 200
        assert resp.json()["state"] == "completed"
        upload.assert_awaited_once()

    @pytest.mark.parametrize("matched_by", ["upload_history", "vault_marker"])
    @pytest.mark.parametrize(
        ("withdrawn", "model_trashed", "other_id"),
        [
            pytest.param(True, False, False, id="withdrawn-implicit"),
            pytest.param(True, False, True, id="withdrawn-substitution"),
            pytest.param(False, False, True, id="live-substitution"),
            pytest.param(False, True, False, id="trashed-model"),
        ],
    )
    def test_start_rejects_unavailable_inventory_identity(
        self,
        client,
        db_session,
        auth_headers,
        make_model,
        make_file,
        make_printer,
        make_printer_file,
        bambu_calls,
        matched_by,
        withdrawn,
        model_trashed,
        other_id,
    ):
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        revision = make_file(make_model(trashed=model_trashed), trashed=withdrawn)
        remote = make_printer_file(printer, file=revision, matched_by=matched_by)
        payload = {"remote_filename": remote.remote_filename}
        if other_id:
            payload["file_id"] = make_file(make_model()).id

        response = client.post(
            f"/api/v1/printers/{printer.id}/start", headers=auth_headers, json=payload
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "file_not_found"
        assert bambu_calls == []
        assert _recorded_work(db_session) == [remote]

    def test_start_rejects_an_incomplete_upload_link(
        self,
        client,
        db_session,
        auth_headers,
        make_printer,
        make_printer_file,
        bambu_calls,
    ):
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        remote = make_printer_file(printer, matched_by="upload_history")

        response = client.post(
            f"/api/v1/printers/{printer.id}/start",
            headers=auth_headers,
            json={"remote_filename": remote.remote_filename},
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "file_not_found"
        assert bambu_calls == []
        assert _recorded_work(db_session) == [remote]

    @pytest.mark.parametrize(
        ("withdrawn", "source"),
        [
            pytest.param(False, "vault", id="live"),
            pytest.param(True, "external", id="stale"),
        ],
    )
    def test_start_uses_only_a_live_size_hint(
        self,
        client,
        auth_headers,
        make_printer,
        make_printer_file,
        make_model,
        make_file,
        bambu_calls,
        withdrawn,
        source,
    ):
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        revision = make_file(make_model(), trashed=withdrawn)
        remote = make_printer_file(printer, file=revision, matched_by="size")

        response = client.post(
            f"/api/v1/printers/{printer.id}/start",
            headers=auth_headers,
            json={"remote_filename": remote.remote_filename},
        )

        assert response.status_code == 200, response.text
        assert response.json()["source"] == source
        assert (response.json()["file_id"] == revision.id) is not withdrawn
        assert bambu_calls == ["query_status", "query_status", "start"]

    def test_sync_cannot_turn_a_withdrawn_marker_into_an_external_start(
        self,
        client,
        db_session,
        auth_headers,
        make_model,
        make_file,
        make_printer,
        bambu_calls,
    ):
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        revision = make_file(make_model(), trashed=True)
        name = build_traceable_remote_filename(revision)
        [remote] = sync_printer_files(
            db_session, printer_id=printer.id, remote_files=[{"path": name}]
        )
        assert remote.file_id is None

        response = client.post(
            f"/api/v1/printers/{printer.id}/start",
            headers=auth_headers,
            json={"remote_filename": name},
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "file_not_found"
        assert bambu_calls == []
        assert _recorded_work(db_session) == [remote]

    def test_start_does_not_bind_an_unverified_marker(
        self,
        client,
        db_session,
        auth_headers,
        make_model,
        make_file,
        make_printer,
        bambu_calls,
    ):
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        revision = make_file(make_model(), sha256="a" * 64, trashed=True)
        name = f"other__vault-f{revision.id}-bbbbbbbb.gcode"
        sync_printer_files(
            db_session, printer_id=printer.id, remote_files=[{"path": name}]
        )

        response = client.post(
            f"/api/v1/printers/{printer.id}/start",
            headers=auth_headers,
            json={"remote_filename": name},
        )

        assert response.status_code == 200, response.text
        assert response.json()["source"] == "external"
        assert bambu_calls == ["query_status", "query_status", "start"]

    def test_start_requires_edit_on_the_linked_collection(
        self,
        client,
        db_session,
        make_user,
        headers_for,
        grant_printer_role,
        grant_role,
        make_collection,
        make_model,
        make_file,
        make_printer,
        make_printer_file,
        bambu_calls,
    ):
        operator = make_user()
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        grant_printer_role(operator, printer, PrinterRole.PRINT)
        folder = make_collection()
        grant_role(operator, folder)
        revision = make_file(make_model(collection=folder))
        remote = make_printer_file(printer, file=revision, matched_by="upload_history")

        response = client.post(
            f"/api/v1/printers/{printer.id}/start",
            headers=headers_for(operator),
            json={"remote_filename": remote.remote_filename},
        )

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "collection_permission_denied"
        assert bambu_calls == []
        assert _recorded_work(db_session) == [remote]

    @pytest.mark.parametrize(
        ("matched_by", "selection"),
        [
            pytest.param("vault_marker", "same", id="confirmed-marker"),
            pytest.param("filename", "other", id="override-name"),
            pytest.param("size", "other", id="override-size"),
        ],
    )
    def test_start_accepts_a_compatible_explicit_revision(
        self,
        client,
        auth_headers,
        make_model,
        make_file,
        make_printer,
        make_printer_file,
        bambu_calls,
        matched_by,
        selection,
    ):
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        revision = make_file(make_model())
        remote = make_printer_file(printer, file=revision, matched_by=matched_by)
        selected = revision if selection == "same" else make_file(make_model())

        response = client.post(
            f"/api/v1/printers/{printer.id}/start",
            headers=auth_headers,
            json={"remote_filename": remote.remote_filename, "file_id": selected.id},
        )

        assert response.status_code == 200, response.text
        assert response.json()["source"] == "vault"
        assert response.json()["file_id"] == selected.id
        assert response.json()["model_id"] == selected.model_id
        assert bambu_calls == ["query_status", "query_status", "start"]

    def test_bambu_starts_a_remote_file_with_a_live_revision(
        self, client, auth_headers, make_model, make_file, make_printer, bambu_calls
    ):
        artifact = make_file(make_model(), filename="part.gcode")
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)

        response = client.post(
            f"/api/v1/printers/{printer.id}/start",
            json={"remote_filename": "part.gcode", "file_id": artifact.id},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["source"] == "vault"
        assert response.json()["file_id"] == artifact.id
        assert bambu_calls == ["query_status", "query_status", "start"]

    @pytest.mark.parametrize(
        ("filename", "model_trashed"),
        [
            pytest.param("part.gcode", False, id="trashed-revision"),
            pytest.param("part.stl", False, id="hidden-format"),
            pytest.param("part.gcode", True, id="trashed-model"),
        ],
    )
    def test_bambu_start_treats_a_withdrawn_file_as_missing(
        self,
        client,
        db_session,
        auth_headers,
        make_model,
        make_file,
        make_printer,
        bambu_calls,
        filename,
        model_trashed,
    ):
        model = make_model(trashed=model_trashed)
        artifact = make_file(model, filename=filename, trashed=not model_trashed)
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)

        withdrawn, missing = (
            client.post(
                f"/api/v1/printers/{printer.id}/start",
                json={"remote_filename": "part.gcode", "file_id": file_id},
                headers=auth_headers,
            )
            for file_id in (artifact.id, 999_999)
        )

        assert withdrawn.status_code == 404, withdrawn.text
        assert withdrawn.json()["detail"] == "file_not_found"
        assert (withdrawn.status_code, withdrawn.json()) == (
            missing.status_code,
            missing.json(),
        )
        assert bambu_calls == []
        assert _recorded_work(db_session) == []

    @pytest.mark.parametrize(
        ("start_print", "commands"),
        [
            pytest.param(False, ["query_status", "upload"], id="upload-only"),
            pytest.param(True, ["query_status", "upload", "start"], id="start"),
        ],
    )
    def test_bambu_receives_a_live_revision(
        self, client, db_session, auth_headers, bambu_calls, start_print, commands
    ):
        artifact = _stored_revision(db_session)
        printer = build_printer(db_session, provider=PrinterProvider.BAMBU_LAN)

        response = client.post(
            f"/api/v1/printers/{printer.id}/send",
            json={"file_id": artifact.id, "start_print": start_print},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert bambu_calls == commands
        assert db_session.exec(select(PrintJob.file_id)).all() == [artifact.id]

    @pytest.mark.parametrize(
        ("operation", "start_print", "withdraw_at", "expected_calls"),
        [
            pytest.param(
                "send", False, "query_status", ["query_status"], id="upload-only"
            ),
            pytest.param(
                "send", True, "query_status", ["query_status"], id="send-start"
            ),
            pytest.param(
                "start",
                True,
                "query_status",
                ["query_status", "query_status"],
                id="remote",
            ),
            pytest.param(
                "send", True, "upload", ["query_status", "upload"], id="uploaded"
            ),
        ],
    )
    def test_withdrawal_stops_the_next_printer_command(
        self,
        client,
        db_session,
        auth_headers,
        make_printer,
        bambu_calls,
        monkeypatch,
        operation,
        start_print,
        withdraw_at,
        expected_calls,
    ):
        artifact = _stored_revision(db_session)
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        url = f"/api/v1/printers/{printer.id}/{operation}"
        options = (
            {"remote_filename": "part.gcode"}
            if operation == "start"
            else {"start_print": start_print}
        )
        payload = {"file_id": artifact.id, **options}
        _withdraw_before_reply(monkeypatch, client, auth_headers, artifact, withdraw_at)

        response = client.post(url, json=payload, headers=auth_headers)

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "revision_unavailable"
        retry = client.post(url, json=payload, headers=auth_headers)
        assert retry.status_code == 404, retry.text
        assert bambu_calls == expected_calls
        db_session.expire_all()
        job = db_session.exec(select(PrintJob)).one()
        assert job.state == "failed"
        assert job.error == "revision_unavailable"
        assert job.finished_at is not None
        assert job.start_requested_at is None
        assert job.start_confirmed_at is None
        assert not job.retryable
        for table in (
            PrinterDispatchLease,
            SpoolReservationPlan,
            SpoolReservationAttempt,
        ):
            assert db_session.exec(select(table)).all() == []
        inventory = db_session.exec(select(PrinterFile)).all()
        if withdraw_at == "upload":
            [uploaded] = inventory
            assert uploaded.file_id == artifact.id
            assert uploaded.printer_id == printer.id
            assert uploaded.remote_filename == job.remote_filename
            assert uploaded.matched_by == "upload_history"
            assert uploaded.size_bytes == len(b"G28\n")
            assert uploaded.sha256 == hashlib.sha256(b"G28\n").hexdigest()
        else:
            assert inventory == []

    @pytest.mark.parametrize(
        "withdraw",
        [
            pytest.param(_purge_revision, id="purged"),
            pytest.param(_trash_revision, id="trashed"),
        ],
    )
    @pytest.mark.parametrize(
        "start_print",
        [pytest.param(False, id="upload-only"), pytest.param(True, id="start")],
    )
    def test_withdrawal_during_the_storage_check_records_no_work(
        self,
        client,
        db_session,
        auth_headers,
        make_printer,
        bambu_calls,
        monkeypatch,
        start_print,
        withdraw,
    ):
        artifact = _owned_revision(db_session)
        url = f"/api/v1/printers/{make_printer(provider=PrinterProvider.BAMBU_LAN).id}/send"
        payload = {"file_id": artifact.id, "start_print": start_print}
        confirmed = _withdraw_during_storage_check(monkeypatch, artifact.id, withdraw)

        response = client.post(url, json=payload, headers=auth_headers)

        assert confirmed == [True]
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "revision_unavailable"
        assert bambu_calls == []
        assert _recorded_work(db_session) == []

    def test_an_unrelated_integrity_failure_is_not_reported_as_withdrawal(
        self, client, db_session, auth_headers, make_printer, bambu_calls
    ):
        artifact = _stored_revision(db_session)
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        db_session.execute(
            text("""
                CREATE TRIGGER refuse_job BEFORE INSERT ON print_jobs
                BEGIN SELECT RAISE(ABORT, 'fixture constraint'); END
            """)
        )
        db_session.commit()
        try:
            with pytest.raises(IntegrityError, match="fixture constraint"):
                client.post(
                    f"/api/v1/printers/{printer.id}/send",
                    json={"file_id": artifact.id, "start_print": False},
                    headers=auth_headers,
                )
        finally:
            db_session.rollback()
            db_session.execute(text("DROP TRIGGER refuse_job"))
            db_session.commit()

        assert bambu_calls == []
        assert _recorded_work(db_session) == []

    @pytest.fixture
    def verified_send(self, db_session, make_printer, monkeypatch):
        artifact = _owned_revision(db_session)
        build_plain_demand(db_session, artifact, 60)
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        runtime_config.set_spoolman_config(
            db_session, base_url="http://spoolman.invalid"
        )
        runtime_config.set_spoolman_enabled(db_session, True)
        target = spoolman_editing.inventory_target(*spoolman_editing.read(db_session))
        monkeypatch.setattr(
            spoolman.SpoolmanClient,
            "list_spools",
            AsyncMock(
                return_value=[
                    {
                        "id": 7,
                        "filament": {"id": 42, "material": "PLA"},
                        "remaining_weight": 100,
                    }
                ]
            ),
        )
        return (
            artifact,
            f"/api/v1/printers/{printer.id}/send",
            {
                "file_id": artifact.id,
                "start_print": True,
                "spool_id": 7,
                "spool_filament_id": 42,
                "spool_selection_target": target,
            },
        )

    @pytest.mark.parametrize(
        ("start_print", "commands", "reserved"),
        [
            pytest.param(False, ["query_status", "upload"], False, id="upload-only"),
            pytest.param(True, ["query_status", "upload", "start"], True, id="start"),
        ],
    )
    def test_only_a_start_reserves_verified_stock_for_the_revision(
        self,
        client,
        db_session,
        auth_headers,
        verified_send,
        bambu_calls,
        monkeypatch,
        start_print,
        commands,
        reserved,
    ):
        artifact, url, payload = verified_send

        async def start(_provider, _name, *, before_publish):
            await asyncio.to_thread(before_publish)
            bambu_calls.append("start")
            return {"ok": True}

        monkeypatch.setattr(BambuLanProvider, "start", start)
        response = client.post(
            url, headers=auth_headers, json={**payload, "start_print": start_print}
        )

        assert response.status_code == 200, response.text
        assert bambu_calls == commands
        job = db_session.exec(select(PrintJob)).one()
        assert (job.file_id, job.model_id) == (artifact.id, artifact.model_id)
        assert job.spool_selection_target == payload["spool_selection_target"]
        reservations = [job.id] if reserved else []
        for table in (SpoolReservationPlan, SpoolReservationAttempt):
            assert db_session.exec(select(table.job_id)).all() == reservations

    def test_purge_during_the_storage_check_stops_a_planned_upload(
        self, client, db_session, auth_headers, verified_send, bambu_calls, monkeypatch
    ):
        artifact, url, payload = verified_send
        confirmed = _withdraw_during_storage_check(
            monkeypatch, artifact.id, _purge_revision
        )

        response = client.post(
            url, headers=auth_headers, json={**payload, "start_print": False}
        )

        assert confirmed == [True]
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "revision_unavailable"
        assert bambu_calls == []
        assert _recorded_work(db_session) == []

    def test_withdrawal_during_status_releases_verified_stock(
        self, client, db_session, auth_headers, verified_send, bambu_calls, monkeypatch
    ):
        artifact, url, payload = verified_send
        _withdraw_before_reply(
            monkeypatch, client, auth_headers, artifact, "query_status"
        )
        response = client.post(url, headers=auth_headers, json=payload)

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "stock_selection_changed"
        assert bambu_calls == ["query_status"]
        job = db_session.exec(select(PrintJob)).one()
        assert job.state == "failed"
        assert job.start_requested_at is None
        assert db_session.get(SpoolReservationPlan, job.id) is not None
        assert db_session.exec(select(SpoolReservationAttempt)).all() == []
        assert db_session.exec(select(PrinterDispatchLease)).all() == []
        assert db_session.exec(select(PrinterFile)).all() == []

    def test_unknown_start_holds_stock_until_resolution(
        self, client, db_session, auth_headers, verified_send, bambu_calls, monkeypatch
    ):
        _, url, payload = verified_send

        async def lose_reply(_provider, _name, *, before_publish):
            await asyncio.to_thread(before_publish)
            bambu_calls.append("start")
            raise ProviderError("lost reply", code="dispatch_outcome_unknown")

        monkeypatch.setattr(BambuLanProvider, "start", lose_reply)
        response = client.post(url, headers=auth_headers, json=payload)

        assert response.status_code == 502, response.text
        assert response.json()["detail"] == "dispatch_outcome_unknown"
        job = db_session.exec(select(PrintJob)).one()
        assert job.error == "dispatch_outcome_unknown"
        assert not job.retryable
        attempt = db_session.exec(select(SpoolReservationAttempt)).one()
        assert attempt.job_id == job.id
        assert attempt.state == StockAttemptState.COMMAND_PENDING
        assert db_session.exec(select(PrinterDispatchLease.job_id)).one() == job.id

        resolved = client.post(
            f"/api/v1/fleet/queue/{job.id}/resolve-dispatch",
            headers=auth_headers,
            json={"resolution": "did_not_print"},
        )

        assert resolved.status_code == 200, resolved.text
        db_session.refresh(job)
        assert job.retryable
        assert job.error == "operator_confirmed_not_printed"
        assert db_session.exec(select(SpoolReservationAttempt)).all() == []
        assert db_session.exec(select(PrinterDispatchLease)).all() == []
        assert bambu_calls == ["query_status", "upload", "start"]

    @pytest.mark.parametrize(
        ("start_print", "withdraw_at", "state", "commands"),
        [
            (False, "upload", "completed", ["query_status", "upload"]),
            (True, "start", "started", ["query_status", "upload", "start"]),
        ],
    )
    def test_withdrawal_preserves_an_issued_command(
        self,
        client,
        db_session,
        auth_headers,
        make_printer,
        bambu_calls,
        monkeypatch,
        start_print,
        withdraw_at,
        state,
        commands,
    ):
        artifact = _stored_revision(db_session)
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        _withdraw_before_reply(monkeypatch, client, auth_headers, artifact, withdraw_at)

        response = client.post(
            f"/api/v1/printers/{printer.id}/send",
            json={"file_id": artifact.id, "start_print": start_print},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["state"] == state
        assert bambu_calls == commands
        assert db_session.exec(select(PrinterFile.file_id)).one() == artifact.id
        assert db_session.exec(select(PrinterDispatchLease)).all() == []

    @pytest.mark.parametrize(
        "options",
        [
            pytest.param({}, id="upload-only"),
            pytest.param({"start_print": True}, id="start"),
            pytest.param({"spool_id": 3, "spool_filament_id": 8}, id="spool"),
            pytest.param(
                {"start_print": True, "spool_id": 3, "spool_filament_id": 8},
                id="start-spool",
            ),
            pytest.param(
                {
                    "start_print": True,
                    "spool_id": 3,
                    "spool_filament_id": 8,
                    "spool_selection_target": f"spoolman-target-e{'a' * 32}-v1",
                },
                id="start-verified-spool",
            ),
            pytest.param({"feed_assignment": [_FEED]}, id="feed"),
            pytest.param(
                {"start_print": True, "feed_assignment": [_FEED]}, id="start-feed"
            ),
        ],
    )
    def test_bambu_send_treats_a_trashed_revision_as_missing(
        self, client, db_session, auth_headers, bambu_calls, options
    ):
        """Retained bytes do not make a withdrawn revision printable."""
        artifact = _stored_revision(db_session, trashed=True)
        printer = build_printer(db_session, provider=PrinterProvider.BAMBU_LAN)
        assert get_backend().exists(artifact.path)

        trashed, missing = (
            client.post(
                f"/api/v1/printers/{printer.id}/send",
                json={"file_id": file_id, **options},
                headers=auth_headers,
            )
            for file_id in (artifact.id, 999_999)
        )

        assert bambu_calls == []
        assert _recorded_work(db_session) == []
        assert trashed.status_code == 404, trashed.text
        assert trashed.json()["detail"] == "file_not_found"
        assert (trashed.status_code, trashed.json()) == (
            missing.status_code,
            missing.json(),
        )

    @pytest.mark.parametrize(
        ("filename", "file_type"),
        [
            pytest.param("part.stl", "stl", id="not-gcode"),
            pytest.param("part.bgcode", "gcode", id="unsupported-gcode"),
        ],
    )
    def test_bambu_send_hides_the_format_of_a_trashed_revision(
        self, client, db_session, auth_headers, bambu_calls, filename, file_type
    ):
        artifact = _stored_revision(
            db_session, filename=filename, file_type=file_type, trashed=True
        )
        printer = build_printer(db_session, provider=PrinterProvider.BAMBU_LAN)

        response = client.post(
            f"/api/v1/printers/{printer.id}/send",
            json={"file_id": artifact.id},
            headers=auth_headers,
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "file_not_found"
        assert bambu_calls == []

    @pytest.mark.parametrize("start_print", [False, True], ids=["upload-only", "start"])
    def test_bambu_send_refuses_a_revision_of_a_trashed_model(
        self, client, db_session, auth_headers, bambu_calls, start_print
    ):
        artifact = _stored_revision(db_session, model_trashed=True)
        printer = build_printer(db_session, provider=PrinterProvider.BAMBU_LAN)

        response = client.post(
            f"/api/v1/printers/{printer.id}/send",
            json={"file_id": artifact.id, "start_print": start_print},
            headers=auth_headers,
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "file_not_found"
        assert bambu_calls == []
        assert _recorded_work(db_session) == []

    def test_bambu_send_rejects_busy_printer(
        self, client: TestClient, db_session: Session, auth_headers
    ):
        model = build_model(db_session, name="Busy printer model")
        artifact = build_file(
            db_session,
            model,
            path="busy/model.gcode",
            filename="model.gcode",
            file_type="gcode",
        )
        p = build_printer(
            db_session,
            name="Bambu",
            provider="bambu_lan",
            moonraker_url="",
            bambu_host="192.168.1.50",
            bambu_serial="01P00A000000123",
            bambu_access_code="access",
        )
        # The file exists; the printer state decides, under the dispatch lease.
        with (
            patch(
                "app.api.v1.printers.get_backend",
                return_value=type(
                    "FB", (), {"exists": staticmethod(lambda _p: True)}
                )(),
            ),
            patch(
                "app.modules.printing.printer_provider.BambuLanProvider.query_status",
                new_callable=AsyncMock,
                return_value={
                    "result": {"status": {"print_stats": {"state": "printing"}}}
                },
            ),
        ):
            resp = client.post(
                f"/api/v1/printers/{p.id}/send",
                json={"file_id": artifact.id, "start_print": False},
                headers=auth_headers,
            )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "printer_busy"

    def test_send_rejects_bgcode_for_text_only_provider(
        self, client: TestClient, db_session: Session, auth_headers
    ):
        # Moonraker remains text-only until its provider contract says otherwise.

        m = build_model(db_session, name="Model", slug="model-bgcode", hash="b" * 64)

        f = build_file(
            db_session,
            m,
            path="/data/model.bgcode",
            filename="model.bgcode",
            file_type="gcode",
            version=1,
            size_bytes=100,
            sha256="z" * 64,
        )

        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        resp = client.post(
            f"/api/v1/printers/{p.id}/send",
            json={"file_id": f.id, "start_print": False},
            headers=auth_headers,
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "artifact_format_not_supported"

    def test_bambu_rejects_bgcode_before_querying_printer(
        self, client: TestClient, db_session: Session, auth_headers
    ) -> None:
        model = build_model(db_session, name="Binary plate")
        artifact = build_file(
            db_session,
            model,
            path="binary/plate.bgcode",
            filename="plate.bgcode",
            file_type="gcode",
        )
        printer = build_printer(
            db_session,
            name="Bambu",
            provider="bambu_lan",
            moonraker_url="",
            bambu_host="192.168.1.50",
            bambu_serial="01P00A000000123",
            bambu_access_code="access",
        )

        with patch(
            "app.modules.printing.printer_provider.BambuLanProvider.query_status",
            new_callable=AsyncMock,
        ) as query_status:
            response = client.post(
                f"/api/v1/printers/{printer.id}/send",
                json={"file_id": artifact.id, "start_print": False},
                headers=auth_headers,
            )

        assert response.status_code == 409
        assert response.json()["detail"] == "artifact_format_not_supported"
        query_status.assert_not_awaited()

    def test_send_accepts_bgcode_for_prusalink(
        self, client: TestClient, db_session: Session, auth_headers
    ) -> None:
        model = build_model(db_session, name="Prusa plate")
        artifact = build_file(
            db_session,
            model,
            path="prusa/plate.bgcode",
            filename="plate.bgcode",
            file_type="gcode",
        )
        printer = build_printer(
            db_session,
            name="Core One",
            provider=PrinterProvider.PRUSALINK,
            prusalink_url="http://core-one",
            prusalink_auth_mode="api_key",
            prusalink_api_key="test-key",
        )

        class Backend:
            def exists(self, _key: str) -> bool:
                return True

        backend = Backend()
        with (
            patch("app.api.v1.printers.get_backend", return_value=backend),
            patch(
                "app.modules.printing.dispatch.transfer_artifact",
                new=AsyncMock(
                    return_value=TransferReceipt(
                        size_bytes=artifact.size_bytes, sha256=artifact.sha256
                    )
                ),
            ) as transfer,
        ):
            response = client.post(
                f"/api/v1/printers/{printer.id}/send",
                json={"file_id": artifact.id, "start_print": False},
                headers=auth_headers,
            )

        assert response.status_code == 200, response.text
        assert response.json()["remote_filename"].endswith(".bgcode")
        transfer.assert_awaited_once()

    def test_bambu_pause_calls_provider(
        self, client: TestClient, db_session: Session, auth_headers
    ):
        p = build_printer(
            db_session,
            name="Bambu",
            provider="bambu_lan",
            moonraker_url="",
            bambu_host="192.168.1.50",
            bambu_serial="01P00A000000123",
            bambu_access_code="access",
        )
        with patch(
            "app.modules.printing.printer_provider.BambuLanProvider.pause",
            new_callable=AsyncMock,
        ) as mock_pause:
            mock_pause.return_value = {"ok": True}
            resp = client.post(f"/api/v1/printers/{p.id}/pause", headers=auth_headers)
            assert resp.status_code == 200
            assert resp.json() == {"ok": True}

    def test_bambu_diagnostics_reports_its_capabilities(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session,
            name="Bambu",
            provider="bambu_lan",
            moonraker_url="",
            bambu_host="192.168.1.50",
            bambu_serial="01P00A000000123",
            bambu_access_code="access",
        )

        with (
            patch(
                "app.modules.printing.printer_provider.BambuLanProvider.query_status",
                new_callable=AsyncMock,
            ) as mock_status,
            patch.object(connection_checks, "_dial", new_callable=AsyncMock),
        ):
            mock_status.return_value = {"result": {"status": {}}}
            resp = client.get(
                f"/api/v1/printers/{p.id}/diagnostics", headers=auth_headers
            )

        assert resp.status_code == 200
        body = resp.json()
        assert body["capabilities"]["can_upload"] is True
        assert body["capabilities"]["can_start"] is True
        assert body["capabilities"]["can_list_files"] is True
        assert body["ok"] is True
        assert [check["name"] for check in body["checks"]] == [
            "configuration",
            "address",
            "provider_info",
            "live_status",
            "file_transfer",
            "developer_mode",
        ]

    def test_connection_test_checks_a_printer_without_saving_it(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        with patch(
            "app.modules.printing.printer_provider.BambuLanProvider.query_status",
            new_callable=AsyncMock,
            side_effect=[
                {"result": {"status": {}}},
                ProviderError("denied", code="provider_auth_failed"),
            ],
        ):
            answers = [
                client.post(
                    "/api/v1/printers/connection-test",
                    json={
                        "name": "Bambu",
                        "provider": "bambu_lan",
                        "bambu_host": "192.168.1.50",
                        "bambu_serial": "01P00A000000123",
                        "bambu_access_code": "access",
                    },
                    headers=auth_headers,
                ).json()
                for _ in range(2)
            ]

        assert answers == [
            {"ok": True, "code": None},
            {"ok": False, "code": "provider_auth_failed"},
        ]
        assert db_session.exec(select(Printer)).all() == []

    def test_connection_test_names_a_malformed_address(
        self, client: TestClient, auth_headers
    ):
        answer = client.post(
            "/api/v1/printers/connection-test",
            json={"name": "Voron", "moonraker_url": "http://[printer.invalid"},
            headers=auth_headers,
        )

        assert answer.status_code == 200
        assert answer.json() == {"ok": False, "code": "printer_host_unresolved"}

    def test_connection_test_is_refused_to_another_user(
        self, client: TestClient, user_headers
    ):
        refused = client.post(
            "/api/v1/printers/connection-test",
            json={"name": "Probe", "moonraker_url": "http://192.168.1.1:22"},
            headers=user_headers("operator"),
        )

        assert refused.status_code == 403

    def test_diagnostics_timeout_returns_check_failure(
        self, client: TestClient, auth_headers, db_session: Session, monkeypatch
    ):
        p = build_printer(
            db_session,
            name="Bambu",
            provider="bambu_lan",
            moonraker_url="",
            bambu_host="192.168.1.50",
            bambu_serial="01P00A000000123",
            bambu_access_code="access",
        )
        monkeypatch.setattr(connection_checks, "CHECK_TIMEOUT_SECONDS", 0.01)
        monkeypatch.setattr(connection_checks, "_dial", AsyncMock())

        async def slow_status(_self):
            await asyncio.sleep(1)
            return {"result": {"status": {}}}

        with patch(
            "app.modules.printing.printer_provider.BambuLanProvider.query_status",
            new=slow_status,
        ):
            resp = client.get(
                f"/api/v1/printers/{p.id}/diagnostics", headers=auth_headers
            )

        assert resp.status_code == 200
        body = resp.json()
        live_status = next(
            check for check in body["checks"] if check["name"] == "live_status"
        )
        assert body["ok"] is False
        assert live_status["ok"] is False
        assert live_status["code"] == "provider_timeout"


class TestPrusaLinkPrinter:
    def test_create_digest_credentials_are_redacted(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        resp = client.post(
            "/api/v1/printers",
            json={
                "name": "Prusa MK4",
                "provider": "prusalink",
                "prusalink_url": "http://mk4.local/",
                "prusalink_auth_mode": "digest",
                "prusalink_username": "maker",
                "prusalink_password": "secret",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["provider"] == "prusalink"
        assert body["prusalink_url"] == "http://mk4.local"
        assert body["prusalink_username"] == "maker"
        assert body["has_prusalink_password"] is True
        assert body["has_prusalink_api_key"] is False
        assert "prusalink_password" not in body
        row = db_session.exec(select(Printer).where(Printer.name == "Prusa MK4")).one()
        assert row.prusalink_password == "secret"

    def test_create_api_key_credentials_are_redacted(
        self, client: TestClient, auth_headers
    ):
        resp = client.post(
            "/api/v1/printers",
            json={
                "name": "Prusa MINI",
                "provider": "prusalink",
                "prusalink_url": "http://mini.local",
                "prusalink_auth_mode": "api_key",
                "prusalink_api_key": "legacy-key",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["has_prusalink_api_key"] is True
        assert "prusalink_api_key" not in body

    def test_create_requires_credentials_for_selected_mode(
        self, client: TestClient, auth_headers
    ):
        resp = client.post(
            "/api/v1/printers",
            json={
                "name": "Prusa",
                "provider": "prusalink",
                "prusalink_url": "http://prusa.local",
                "prusalink_auth_mode": "digest",
                "prusalink_username": "maker",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 422

    def test_elegoo_neptune_variant_uses_moonraker(
        self, client: TestClient, auth_headers
    ):
        resp = client.post(
            "/api/v1/printers",
            json={
                "name": "Neptune 4 Plus",
                "provider": "moonraker",
                "provider_variant": "elegoo_neptune4",
                "moonraker_url": "http://neptune.local:7125",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["provider"] == "moonraker"
        assert body["provider_variant"] == "elegoo_neptune4"


class TestOctoPrintPrinter:
    def test_create_credentials_are_redacted(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        resp = client.post(
            "/api/v1/printers",
            json={
                "name": "OctoPi",
                "provider": "octoprint",
                "octoprint_url": "http://octopi.local/",
                "octoprint_api_key": "secret-key",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["provider"] == "octoprint"
        assert body["octoprint_url"] == "http://octopi.local"
        assert body["has_octoprint_api_key"] is True
        assert "octoprint_api_key" not in body
        row = db_session.exec(select(Printer).where(Printer.name == "OctoPi")).one()
        assert row.octoprint_api_key == "secret-key"

    def test_create_requires_every_api_key_field(
        self, client: TestClient, auth_headers
    ):
        resp = client.post(
            "/api/v1/printers",
            json={"name": "OctoPi", "provider": "octoprint"},
            headers=auth_headers,
        )
        assert resp.status_code == 422


class TestElegooCentauriPrinter:
    def test_create_original_carbon_without_access_code(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        resp = client.post(
            "/api/v1/printers",
            json={
                "name": "Centauri Carbon",
                "provider": "elegoo_centauri",
                "provider_variant": "elegoo_centauri_carbon",
                "elegoo_centauri_host": "192.168.1.50",
                "elegoo_centauri_mainboard_id": "mainboard-123",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["provider"] == "elegoo_centauri"
        assert body["provider_variant"] == "elegoo_centauri_carbon"
        assert body["elegoo_centauri_host"] == "192.168.1.50"
        assert body["elegoo_centauri_mainboard_id"] == "mainboard-123"
        saved = db_session.get_one(Printer, body["id"])
        assert saved.elegoo_centauri_mainboard_id == "mainboard-123"
        assert not saved.elegoo_centauri_access_code
        assert body["capabilities"]["can_live_status"] is True
        assert body["capabilities"]["can_upload"] is True

    def test_create_carbon_2_redacts_access_code(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        resp = client.post(
            "/api/v1/printers",
            json={
                "name": "Centauri Carbon 2",
                "provider": "elegoo_centauri",
                "provider_variant": "elegoo_centauri_carbon_2",
                "elegoo_centauri_host": "192.168.1.51",
                "elegoo_centauri_access_code": "ABC123",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["has_elegoo_centauri_access_code"] is True
        assert "elegoo_centauri_access_code" not in body
        row = db_session.exec(
            select(Printer).where(Printer.name == "Centauri Carbon 2")
        ).one()
        assert row.elegoo_centauri_access_code == "ABC123"

    def test_carbon_2_requires_access_code(self, client: TestClient, auth_headers):
        resp = client.post(
            "/api/v1/printers",
            json={
                "name": "Centauri Carbon 2",
                "provider": "elegoo_centauri",
                "provider_variant": "elegoo_centauri_carbon_2",
                "elegoo_centauri_host": "192.168.1.51",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 422
