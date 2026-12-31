"""Sending a library revision to a printer.

This is the app's one write into somebody else's storage, so it refuses more than it
accepts. The caller needs the operator role **on that printer**; the file has to be
G-code, live, and actually present in the vault; and the printer has to be in a state that
can receive it. Every one of those is checked before a byte leaves, because a partial
upload to a machine's SD card is something the operator has to go and clean up by hand.

The material gate is the subtle one: sending PETG G-code to a machine loaded with PLA
produces a failed print and a blocked nozzle, so a mismatch is refused unless it is
explicitly overridden.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from sqlmodel import Session, select

from app.core.security import (
    ApiKeyOperation,
    DelegatedMCPIdentity,
    McpPrinterOperation,
    delegated_mcp_identity,
)
from app.db.models import (
    FileType,
    OperatorGateState,
    PrinterRole,
    PrintJob,
    PrintJobState,
)
from app.modules.printing.printer_jobs import PrinterJobError
from app.modules.printing.printer_provider import MoonrakerProvider, ProviderError
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import (
    a_gcode_artifact,
    build_file,
    build_model,
    build_print_job,
    build_printer,
)


@pytest.fixture
def send_422(app: FastAPI) -> Draft202012Validator:
    document = app.openapi()
    operation = document["paths"]["/api/v1/printers/{printer_id}/send"]["post"]
    schema = operation["responses"]["422"]["content"]["application/json"]["schema"]
    return Draft202012Validator({**schema, "components": document["components"]})


class TestSendRefusalSchema:
    def test_publishes_out_of_range_printer_refusal(
        self, client, auth_headers, db_session, send_422
    ):
        response = client.post(
            f"/api/v1/printers/{2**63}/send",
            json={"file_id": 1},
            headers=auth_headers,
        )

        assert response.status_code == 422, response.text
        assert response.json() == {"detail": "integer_out_of_range"}
        assert db_session.exec(select(PrintJob)).all() == []
        send_422.validate(response.json())

    @pytest.mark.parametrize(
        ("fields", "reason"),
        [
            pytest.param({"spool_id": 0}, "spool_id_invalid", id="legacy"),
            pytest.param(
                {"spool_plan": [{"spool_id": 1}, {"spool_id": 2, "tool_index": 0}]},
                "spool_plan_mixes_whole_print_and_tools",
                id="mixed",
            ),
            pytest.param(
                {"spool_plan": [{"spool_id": 1, "tool_index": 0}] * 2},
                "spool_plan_duplicate_tool",
                id="duplicate",
            ),
            pytest.param(
                {"spool_plan": [{"spool_id": 1, "tool_index": 0}]},
                "spool_plan_unknown_tool",
                id="unknown",
            ),
        ],
    )
    def test_publishes_spool_refusals(
        self,
        client,
        auth_headers,
        make_printer,
        make_model,
        make_file,
        send_422,
        fields,
        reason,
    ):
        artifact = make_file(make_model(), file_type=FileType.GCODE)
        printer = make_printer()

        response = client.post(
            f"/api/v1/printers/{printer.id}/send",
            json={"file_id": artifact.id, **fields},
            headers=auth_headers,
        )

        assert response.status_code == 422, response.text
        assert response.json() == {"detail": reason}
        send_422.validate(response.json())

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param({}, id="missing"),
            pytest.param({"detail": []}, id="fastapi-default"),
            pytest.param({"detail": "unknown"}, id="unknown-reason"),
            pytest.param({"detail": "spool_id_invalid", "errors": []}, id="mixed"),
            pytest.param({"detail": "request_validation_failed"}, id="missing-errors"),
            pytest.param(
                {"detail": "request_validation_failed", "errors": []}, id="empty"
            ),
            pytest.param(
                {"detail": "request_validation_failed", "errors": [{}]}, id="malformed"
            ),
        ],
    )
    def test_rejects_invalid_refusal_shapes(self, send_422, body):
        assert not send_422.is_valid(body)


class TestSendToPrinter:
    def test_send_requires_auth(self, client: TestClient, db_session: Session):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        resp = client.post(
            f"/api/v1/printers/{p.id}/send",
            json={"file_id": 1, "start_print": False},
        )
        assert resp.status_code == 401

    def test_send_non_gcode_rejected(
        self, client: TestClient, auth_headers, db_session: Session
    ):

        m = build_model(db_session, name="Model", slug="model-stl", hash="k" * 64)

        f = build_file(
            db_session,
            m,
            path="/data/model.stl",
            filename="model.stl",
            file_type="stl",
            version=1,
            size_bytes=100,
            sha256="l" * 64,
        )

        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        resp = client.post(
            f"/api/v1/printers/{p.id}/send",
            json={"file_id": f.id, "start_print": False},
            headers=auth_headers,
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "file_not_gcode"

    def test_send_busy_bambu_creates_no_job(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        """The Bambu ready-state guard must run before creating a PrintJob."""

        m = build_model(
            db_session, name="Model", slug="model-bambu-send", hash="m" * 64
        )

        f = build_file(
            db_session,
            m,
            path="/data/part.gcode",
            filename="part.gcode",
            file_type="gcode",
            version=1,
            size_bytes=4,
            sha256="n" * 64,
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
                json={"file_id": f.id, "start_print": False},
                headers=auth_headers,
            )

        assert resp.status_code == 409, resp.json()
        assert resp.json()["detail"] == "printer_busy"
        jobs = db_session.exec(
            select(PrintJob).where(PrintJob.printer_id == p.id)
        ).all()
        assert jobs == []

    def test_send_404_printer(self, client: TestClient, auth_headers):
        resp = client.post(
            "/api/v1/printers/99999/send",
            json={"file_id": 1, "start_print": False},
            headers=auth_headers,
        )
        assert resp.status_code == 404

    def test_send_404_file(self, client: TestClient, auth_headers, db_session: Session):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        resp = client.post(
            f"/api/v1/printers/{p.id}/send",
            json={"file_id": 99999, "start_print": False},
            headers=auth_headers,
        )
        assert resp.status_code == 404

    def test_send_rejects_path_traversal_remote_filename(
        self, client: TestClient, auth_headers, send_422
    ):
        resp = client.post(
            "/api/v1/printers/1/send",
            json={"file_id": 1, "remote_filename": "../escape.gcode"},
            headers=auth_headers,
        )
        assert resp.status_code == 422
        assert resp.json()["detail"] == "request_validation_failed"
        send_422.validate(resp.json())

    def test_send_provider_crash_returns_stable_error(
        self, client: TestClient, auth_headers, db_session: Session, tmp_path
    ):

        local = tmp_path / "bracket.gcode"
        local.write_text("G28\n")
        m = build_model(
            db_session, name="Bracket", slug="send-crash-bracket", hash="t" * 64
        )
        f = build_file(
            db_session,
            m,
            path="/data/bracket.gcode",
            filename="bracket.gcode",
            file_type="gcode",
            version=1,
            size_bytes=4,
            sha256="u" * 64,
        )
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )
        db_session.refresh(f)
        db_session.refresh(p)

        class FakeBackend:
            def exists(self, _path):
                return True

            @contextmanager
            def local_path(self, _path):
                yield local

        with (
            patch("app.api.v1.printers.get_backend", return_value=FakeBackend()),
            patch(
                "app.modules.printing.moonraker.MoonrakerClient.upload_gcode",
                new_callable=AsyncMock,
            ) as mock_upload,
        ):
            mock_upload.side_effect = RuntimeError("secret provider stack")
            resp = client.post(
                f"/api/v1/printers/{p.id}/send",
                json={"file_id": f.id, "start_print": False},
                headers=auth_headers,
            )

        assert resp.status_code == 502
        assert resp.json()["detail"] == "provider_error"
        assert "secret provider stack" not in resp.text
        job = db_session.exec(select(PrintJob).where(PrintJob.printer_id == p.id)).one()
        assert job.state == PrintJobState.FAILED

    @pytest.mark.usefixtures("moonraker_that_has_not_printed")
    @pytest.mark.parametrize("start_print", [False, True])
    def test_send_records_printer_file_inventory(
        self,
        client: TestClient,
        auth_headers,
        db_session: Session,
        tmp_path,
        start_print: bool,
    ):
        from app.db.models import PrinterFile

        local = tmp_path / "bracket.gcode"
        local.write_text("G28\n")
        m = build_model(db_session, name="Bracket", slug="send-bracket", hash="s" * 64)
        f = build_file(
            db_session,
            m,
            path="/data/bracket.gcode",
            filename="bracket.gcode",
            file_type="gcode",
            version=1,
            size_bytes=4,
            sha256="d" * 64,
        )
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )
        db_session.refresh(f)
        db_session.refresh(p)

        class FakeBackend:
            def exists(self, _path):
                return True

            @contextmanager
            def local_path(self, _path):
                yield local

        with (
            patch("app.api.v1.printers.get_backend", return_value=FakeBackend()),
            patch(
                "app.modules.printing.moonraker.MoonrakerClient.upload_gcode",
                new_callable=AsyncMock,
            ) as mock_upload,
            patch(
                "app.modules.printing.printer_provider.MoonrakerProvider.start",
                new_callable=AsyncMock,
            ) as mock_start,
        ):
            mock_upload.return_value = {"result": "ok"}
            resp = client.post(
                f"/api/v1/printers/{p.id}/send",
                json={"file_id": f.id, "start_print": start_print},
                headers=auth_headers,
            )

        assert resp.status_code == 200
        expected = PrintJobState.STARTED if start_print else PrintJobState.COMPLETED
        assert resp.json()["state"] == expected.value
        db_session.expire_all()
        acknowledged = db_session.get_one(PrintJob, resp.json()["id"])
        assert acknowledged.state is expected
        if start_print:
            assert acknowledged.start_requested_at is not None
            assert acknowledged.start_confirmed_at is not None
            assert acknowledged.start_requested_at <= acknowledged.start_confirmed_at
            mock_start.assert_awaited_once()
        else:
            assert acknowledged.start_requested_at is None
            assert acknowledged.start_confirmed_at is None
            mock_start.assert_not_awaited()
        row = db_session.exec(
            select(PrinterFile).where(PrinterFile.printer_id == p.id)
        ).one()
        assert row.file_id == f.id
        assert row.remote_filename == f"bracket__vault-f{f.id}-{'d' * 12}.gcode"
        assert row.matched_by == "upload_history"
        mock_upload.assert_awaited_once()
        assert mock_upload.await_args.args[1] == row.remote_filename

    def _gcode_file(self, db_session: Session, suffix: str = ""):

        m = build_model(
            db_session,
            name=f"M{suffix}",
            slug=f"m{suffix}",
            hash=(f"{suffix or '0'}" * 64)[:64],
        )
        f = build_file(
            db_session,
            m,
            path=f"/data/part{suffix}.gcode",
            filename=f"part{suffix}.gcode",
            file_type="gcode",
            version=1,
            size_bytes=10,
            sha256=(f"{suffix or '1'}" * 64)[:64],
        )
        return m, f

    def test_send_rejected_when_provider_cannot_upload(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        # Every registered provider currently supports upload, so there's no
        # real fixture for "provider without upload" — force the gate the
        # /send route actually checks (capabilities.can_upload) instead.
        from app.modules.printing.printer_provider import ElegooCentauriProvider

        _, f = self._gcode_file(db_session, "eleg")
        p = build_printer(
            db_session,
            name="Centauri",
            provider="elegoo_centauri",
            moonraker_url="",
            provider_variant="elegoo_centauri_carbon",
            elegoo_centauri_host="192.168.1.60",
        )

        no_upload = replace(ElegooCentauriProvider.capabilities, supported=frozenset())
        with patch.object(ElegooCentauriProvider, "capabilities", no_upload):
            resp = client.post(
                f"/api/v1/printers/{p.id}/send",
                json={"file_id": f.id, "start_print": False},
                headers=auth_headers,
            )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "operation_not_supported_for_provider"

    def test_send_ready_check_provider_error_502(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        _, f = self._gcode_file(db_session, "rdy")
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
                side_effect=ProviderError("boom", code="printer_offline"),
            ),
        ):
            resp = client.post(
                f"/api/v1/printers/{p.id}/send",
                json={"file_id": f.id, "start_print": False},
                headers=auth_headers,
            )
        assert resp.status_code == 502
        assert resp.json()["detail"] == "printer_offline"

    def test_send_appends_gcode_extension_when_missing(
        self, client: TestClient, auth_headers, db_session: Session, tmp_path
    ):
        _, f = self._gcode_file(db_session, "ext")
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        local = tmp_path / "part.gcode"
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
                "app.modules.printing.moonraker.MoonrakerClient.upload_gcode",
                new_callable=AsyncMock,
                return_value={"result": "ok"},
            ),
        ):
            resp = client.post(
                f"/api/v1/printers/{p.id}/send",
                json={
                    "file_id": f.id,
                    "start_print": False,
                    "remote_filename": "no_extension",
                },
                headers=auth_headers,
            )
        assert resp.status_code == 200
        assert resp.json()["remote_filename"] == "no_extension.gcode"

    def test_send_file_blob_missing_returns_410(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        _, f = self._gcode_file(db_session, "blob")
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        class FakeBackend:
            def exists(self, _path):
                return False

        with patch("app.api.v1.printers.get_backend", return_value=FakeBackend()):
            resp = client.post(
                f"/api/v1/printers/{p.id}/send",
                json={"file_id": f.id, "start_print": False},
                headers=auth_headers,
            )
        assert resp.status_code == 410
        assert resp.json()["detail"] == "file_blob_missing"

    def test_send_file_role_404_when_model_deleted(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        from app.core.time import utcnow

        m, f = self._gcode_file(db_session, "del")
        m.deleted_at = utcnow()
        db_session.add(m)
        db_session.commit()
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        resp = client.post(
            f"/api/v1/printers/{p.id}/send",
            json={"file_id": f.id, "start_print": False},
            headers=auth_headers,
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "file_not_found"

    @pytest.mark.parametrize("operation", ["send", "start"])
    def test_checks_printer_access_before_a_trashed_revision(
        self,
        client,
        make_user,
        headers_for,
        make_printer,
        make_model,
        make_file,
        operation,
    ):
        artifact = make_file(make_model(), file_type=FileType.GCODE, trashed=True)

        response = client.post(
            f"/api/v1/printers/{make_printer().id}/{operation}",
            json={"file_id": artifact.id, "remote_filename": "part.gcode"},
            headers=headers_for(make_user()),
        )

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "printer_permission_denied"

    @pytest.mark.parametrize("operation", ["send", "start"])
    @pytest.mark.parametrize(
        ("trashed", "status", "detail"),
        [
            pytest.param(False, 403, "collection_permission_denied", id="live"),
            pytest.param(True, 404, "file_not_found", id="trashed"),
        ],
    )
    def test_refuses_a_revision_outside_the_callers_collections(
        self,
        client,
        db_session,
        make_user,
        headers_for,
        make_printer,
        grant_printer_role,
        make_collection,
        make_model,
        make_file,
        operation,
        trashed,
        status,
        detail,
    ):
        operator = make_user()
        printer = make_printer()
        grant_printer_role(operator, printer, PrinterRole.PRINT)
        artifact = make_file(
            make_model(collection=make_collection()),
            file_type=FileType.GCODE,
            trashed=trashed,
        )

        response = client.post(
            f"/api/v1/printers/{printer.id}/{operation}",
            json={"file_id": artifact.id, "remote_filename": "part.gcode"},
            headers=headers_for(operator),
        )

        assert response.status_code == status, response.text
        assert response.json()["detail"] == detail
        assert db_session.exec(select(PrintJob)).all() == []

    def test_denies_direct_send_to_a_delegated_mcp_credential(
        self, client, make_user, make_printer, make_model, make_file
    ):
        """MCP prints through the queue; every grant together still excludes send."""
        owner = make_user(superuser=True)
        artifact = make_file(make_model(), file_type=FileType.GCODE)
        printer = make_printer()
        token = delegated_mcp_identity.set(
            DelegatedMCPIdentity(
                user_id=owner.id,
                auth_version=owner.auth_version,
                expires_at=int(time()) + 600,
                operations=frozenset(ApiKeyOperation),
                administration=True,
                printer_operations=frozenset(McpPrinterOperation),
            )
        )
        try:
            response = client.post(
                f"/api/v1/printers/{printer.id}/send", json={"file_id": artifact.id}
            )
        finally:
            delegated_mcp_identity.reset(token)

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "mcp_permission_denied"

    def test_send_provider_error_marks_job_failed(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        _, f = self._gcode_file(db_session, "pe")
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        with (
            patch(
                "app.api.v1.printers.get_backend",
                return_value=type(
                    "FB", (), {"exists": staticmethod(lambda _p: True)}
                )(),
            ),
            patch(
                "app.modules.printing.dispatch.transfer_artifact",
                new_callable=AsyncMock,
                side_effect=ProviderError("boom", code="printer_offline"),
            ),
        ):
            resp = client.post(
                f"/api/v1/printers/{p.id}/send",
                json={"file_id": f.id, "start_print": False},
                headers=auth_headers,
            )
        assert resp.status_code == 502
        assert resp.json()["detail"] == "printer_offline"
        job = db_session.exec(select(PrintJob).where(PrintJob.printer_id == p.id)).one()
        assert job.state == PrintJobState.FAILED
        assert job.error == "printer_offline"

    def test_send_printer_job_error_marks_job_failed(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        _, f = self._gcode_file(db_session, "pje")
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        with (
            patch(
                "app.api.v1.printers.get_backend",
                return_value=type(
                    "FB", (), {"exists": staticmethod(lambda _p: True)}
                )(),
            ),
            patch(
                "app.modules.printing.dispatch.transfer_artifact",
                new_callable=AsyncMock,
                side_effect=PrinterJobError("dispatch_failed"),
            ),
        ):
            resp = client.post(
                f"/api/v1/printers/{p.id}/send",
                json={"file_id": f.id, "start_print": False},
                headers=auth_headers,
            )
        assert resp.status_code == 502
        assert resp.json()["detail"] == "dispatch_failed"
        job = db_session.exec(select(PrintJob).where(PrintJob.printer_id == p.id)).one()
        assert job.state == PrintJobState.FAILED
        assert job.error == "dispatch_failed"

    def test_send_preserves_a_business_failure_from_transfer(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        from app.core.errors import ErrorKind, OperationError

        _, f = self._gcode_file(db_session, "http")
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        with (
            patch(
                "app.api.v1.printers.get_backend",
                return_value=type(
                    "FB", (), {"exists": staticmethod(lambda _p: True)}
                )(),
            ),
            patch(
                "app.modules.printing.dispatch.transfer_artifact",
                new_callable=AsyncMock,
                side_effect=OperationError("dispatch_refused", kind=ErrorKind.CONFLICT),
            ),
        ):
            resp = client.post(
                f"/api/v1/printers/{p.id}/send",
                json={"file_id": f.id, "start_print": False},
                headers=auth_headers,
            )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "dispatch_refused"

    def test_refuses_to_start_a_print_the_loaded_material_cannot_do(
        self, client: TestClient, auth_headers, db_session: Session, monkeypatch
    ):
        from app.api.v1 import printers as printers_api

        _, f = self._gcode_file(db_session, "mism")
        p = build_printer(
            db_session, name="Loaded PLA", moonraker_url="http://pla.local:7125"
        )
        monkeypatch.setattr(
            printers_api.materials,
            "compatibility_for_printer",
            lambda *_a, **_k: SimpleNamespace(verdict="mismatch"),
        )

        response = client.post(
            f"/api/v1/printers/{p.id}/send",
            headers=auth_headers,
            json={"file_id": f.id, "start_print": True},
        )

        # PETG G-code into a machine loaded with PLA is a failed print and a
        # blocked nozzle, so it needs an explicit override rather than a warning.
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "material_mismatch_confirmation_required"

    def test_allows_a_material_mismatch_the_operator_confirmed(
        self, client: TestClient, auth_headers, db_session: Session, monkeypatch
    ):
        from app.api.v1 import printers as printers_api

        _, f = self._gcode_file(db_session, "forc")
        p = build_printer(
            db_session, name="Forced", moonraker_url="http://forced.local:7125"
        )
        monkeypatch.setattr(
            printers_api.materials,
            "compatibility_for_printer",
            lambda *_a, **_k: SimpleNamespace(verdict="mismatch"),
        )

        response = client.post(
            f"/api/v1/printers/{p.id}/send",
            headers=auth_headers,
            json={
                "file_id": f.id,
                "start_print": True,
                "compatibility_policy": "force",
            },
        )

        # Past the gate: it fails later on the missing blob, not on the material.
        assert (
            response.json().get("detail") != "material_mismatch_confirmation_required"
        )

    def test_reports_a_printer_whose_material_state_cannot_be_read(
        self, client: TestClient, auth_headers, db_session: Session, monkeypatch
    ):
        from app.api.v1 import printers as printers_api

        _, f = self._gcode_file(db_session, "unkn")
        p = build_printer(
            db_session, name="Unknown state", moonraker_url="http://unknown.local:7125"
        )

        def unreadable(*_a, **_k):
            raise printers_api.materials.MaterialStateError("printer_not_found")

        monkeypatch.setattr(
            printers_api.materials, "compatibility_for_printer", unreadable
        )

        response = client.post(
            f"/api/v1/printers/{p.id}/send",
            headers=auth_headers,
            json={"file_id": f.id, "start_print": True},
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "printer_not_found"

    def test_skips_the_material_gate_when_the_caller_is_not_starting_a_print(
        self, client: TestClient, auth_headers, db_session: Session, monkeypatch
    ):
        from app.api.v1 import printers as printers_api

        _, f = self._gcode_file(db_session, "noch")
        p = build_printer(
            db_session, name="Upload only", moonraker_url="http://upload.local:7125"
        )
        checked: list[object] = []
        monkeypatch.setattr(
            printers_api.materials,
            "compatibility_for_printer",
            lambda *a, **k: checked.append(a) or SimpleNamespace(verdict="mismatch"),
        )

        client.post(
            f"/api/v1/printers/{p.id}/send",
            headers=auth_headers,
            json={"file_id": f.id, "start_print": False},
        )

        # Uploading a file to keep it on the machine is not printing it.
        assert checked == []


@pytest.mark.usefixtures("moonraker_that_has_not_printed")
class TestSendToAnUnreleasedBed:
    @pytest.fixture
    def printer(self, db_session: Session):
        printer = build_printer(db_session, operator_release_required=True)
        build_print_job(
            db_session,
            a_gcode_artifact(db_session, "On the bed"),
            printer=printer,
            state=PrintJobState.COMPLETED,
            source="vault",
            operator_gate_state=OperatorGateState.PENDING,
        )
        return printer

    @pytest.fixture
    def provider(self, monkeypatch):
        calls = SimpleNamespace(
            upload=AsyncMock(return_value="next.gcode"),
            start=AsyncMock(return_value={"result": "ok"}),
        )
        monkeypatch.setattr(MoonrakerProvider, "upload", calls.upload)
        monkeypatch.setattr(MoonrakerProvider, "start", calls.start)
        return calls

    @pytest.mark.parametrize(
        ("start_print", "status", "uploads"),
        [
            pytest.param(True, 409, 0, id="send-to-print"),
            pytest.param(False, 200, 1, id="only-send"),
        ],
    )
    def test_the_bed_stops_only_a_print(
        self,
        client: TestClient,
        auth_headers,
        db_session: Session,
        printer,
        provider,
        start_print: bool,
        status: int,
        uploads: int,
    ):
        artifact = a_gcode_artifact(db_session, "Next plate")
        get_backend().write_bytes(b"G28\n", artifact.path)

        response = client.post(
            f"/api/v1/printers/{printer.id}/send",
            headers=auth_headers,
            json={"file_id": artifact.id, "start_print": start_print},
        )

        assert response.status_code == status, response.text
        assert provider.upload.await_count == uploads
        provider.start.assert_not_awaited()
        if start_print:
            assert response.json() == {"detail": "bed_release_required"}
        assert len(db_session.exec(select(PrintJob)).all()) == 1 + uploads
