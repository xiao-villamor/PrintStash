"""Monitor Flashforge over LAN without exposing credentials or enabling control."""

import pytest
from sqlalchemy import text

from app.db.models import Printer, PrinterProvider
from tests.factories import build_printer


@pytest.fixture(autouse=True)
def _use_threaded_db(threaded_hub_db: None) -> None:
    """Printer creation starts real polling before the request session closes."""


class TestFlashForge:
    @pytest.fixture
    def connection(self):
        return {
            "name": "Workshop 5M",
            "provider": "flashforge",
            "flashforge_url": "http://printer.invalid:8898/",
            "flashforge_serial": "TEST-5M",
            "flashforge_check_code": "dummy-local-code",
        }

    def test_keeps_the_check_code_private(
        self, client, auth_headers, db_session, connection
    ):
        response = client.post(
            "/api/v1/printers", json=connection, headers=auth_headers
        )

        assert response.status_code == 201, response.text
        printer = response.json()
        assert printer["provider"] == "flashforge"
        assert printer["flashforge_url"] == "http://printer.invalid:8898"
        assert printer["flashforge_serial"] == "TEST-5M"
        assert printer["has_flashforge_check_code"] is True
        assert "flashforge_check_code" not in printer
        assert printer["capabilities"]["can_live_status"] is True
        assert printer["capabilities"]["can_upload"] is False
        assert printer["capabilities"]["can_start"] is False
        code = connection["flashforge_check_code"]
        row = db_session.get(Printer, printer["id"])
        assert row.flashforge_check_code == code
        stored = db_session.connection().scalar(
            text("SELECT flashforge_check_code FROM printers WHERE id=:id"),
            {"id": printer["id"]},
        )
        assert stored and code not in stored
        diffs = (
            db_session.connection()
            .scalars(text("SELECT diff_json FROM audit_logs"))
            .all()
        )
        assert code not in response.text
        assert all(code not in diff for diff in diffs)

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("flashforge_url", None),
            ("flashforge_serial", "  "),
            ("flashforge_check_code", ""),
            ("flashforge_url", "file:///printer"),
            ("flashforge_url", "http://user:code@printer.invalid"),
            ("flashforge_url", "http://printer.invalid:99999"),
            ("flashforge_url", "http://printer.invalid/?query=yes"),
        ],
    )
    def test_requires_valid_local_connection_details(
        self, client, auth_headers, connection, field, value
    ):
        response = client.post(
            "/api/v1/printers", json={**connection, field: value}, headers=auth_headers
        )
        assert response.status_code == 422
        assert connection["flashforge_check_code"] not in response.text

    def test_rotates_the_saved_code(self, client, auth_headers, db_session, connection):
        registered = client.post(
            "/api/v1/printers", json=connection, headers=auth_headers
        )
        assert registered.status_code == 201
        printer_id = registered.json()["id"]
        endpoint = f"/api/v1/printers/{printer_id}"
        renamed = client.patch(endpoint, json={"name": "Test 5M"}, headers=auth_headers)
        assert renamed.status_code == 200
        assert (
            db_session.get(Printer, printer_id).flashforge_check_code
            == connection["flashforge_check_code"]
        )
        changed = client.patch(
            endpoint,
            json={"flashforge_check_code": "replacement-code"},
            headers=auth_headers,
        )
        assert changed.status_code == 200
        assert "replacement-code" not in changed.text
        db_session.expire_all()
        assert (
            db_session.get(Printer, printer_id).flashforge_check_code
            == "replacement-code"
        )
        assert changed.json()["edit_version"] > renamed.json()["edit_version"]
        base = renamed.json()
        stale = client.patch(
            endpoint,
            headers={
                **auth_headers,
                "If-Match": f'"printer-{printer_id}-e{base["edit_epoch"]}-v{base["edit_version"]}"',
            },
            json={"flashforge_check_code": "outdated-code"},
        )
        assert stale.status_code == 412
        db_session.expire_all()
        assert (
            db_session.get(Printer, printer_id).flashforge_check_code
            == "replacement-code"
        )

    @pytest.mark.parametrize("operation", ["post", "patch"])
    @pytest.mark.parametrize(
        "secret_field", ["flashforge_check_code", "bambu_access_code", "api_key"]
    )
    def test_redacts_rejected_connection_payloads(
        self, client, auth_headers, db_session, operation, secret_field
    ):
        endpoint = "/api/v1/printers"
        if operation == "patch":
            printer = build_printer(db_session, provider=PrinterProvider.FLASHFORGE)
            endpoint += f"/{printer.id}"
        response = client.request(
            operation,
            endpoint,
            headers=auth_headers,
            json={secret_field: ["a-secret-value"]},
        )
        assert response.status_code == 422
        assert "a-secret-value" not in response.text
        assert all(set(error) == {"type", "loc"} for error in response.json()["errors"])

    @pytest.mark.parametrize("operation", ["pause", "resume", "cancel"])
    def test_rejects_print_controls(self, client, auth_headers, db_session, operation):
        printer = build_printer(db_session, provider=PrinterProvider.FLASHFORGE)
        response = client.post(
            f"/api/v1/printers/{printer.id}/{operation}", headers=auth_headers
        )
        assert response.status_code == 409
        assert response.json()["detail"] == "operation_not_supported_for_provider"
