"""Persist native HTTP monitors without returning credentials to operators."""

import pytest
from sqlalchemy import text

from app.db.models import Printer, PrinterProvider, PrinterRole
from tests.integration.api.v1.printers._helpers import grant_printer, user_headers

SECRET = "demo-one-time-pass"
ROOT = "/api/v1/printers"
CONNECTIONS = {
    "ultimaker": {"ultimaker_url": "http://um.invalid/"},
    "raise3d": {
        "raise3d_url": "http://raise.invalid:10800/",
        "raise3d_password": SECRET,
    },
}


@pytest.fixture(autouse=True)
def _share_printer_db(threaded_hub_db: None) -> None:
    """The monitor connects through another database session at registration."""


class TestHttpMonitors:
    @pytest.mark.parametrize(
        "provider,address,missing",
        [
            (
                PrinterProvider.FLASHFORGE,
                "http://ff.invalid:8898",
                "flashforge_check_code",
            ),
            (PrinterProvider.RAISE3D, "http://pro2.invalid:10800", "raise3d_password"),
        ],
    )
    def test_edits_metadata_after_restore(
        self, client, auth_headers, db_session, make_printer, provider, address, missing
    ):
        connection = {f"{provider.value}_url": address, missing: None}
        if provider == PrinterProvider.FLASHFORGE:
            connection["flashforge_serial"] = "Workshop"
        printer = make_printer(provider=provider, **connection)
        url = f"{ROOT}/{printer.id}"
        headers = user_headers(db_session, "manager")
        grant_printer(db_session, "manager", printer, PrinterRole.ADMIN)
        edited = client.patch(url, headers=headers, json={"name": "Restored"})
        assert edited.status_code == 200, edited.text
        saved = client.get(url, headers=auth_headers).json()
        assert saved["name"] == "Restored"
        assert saved[f"has_{missing}"] is False
        moved = client.patch(
            url,
            headers=auth_headers,
            json={f"{provider.value}_url": address.replace("invalid", "local")},
        )
        assert moved.status_code == 400
        assert (
            client.get(url, headers=auth_headers).json()[f"{provider.value}_url"]
            == address
        )

    @pytest.mark.parametrize("provider", CONNECTIONS)
    def test_persists_monitor_changes(self, client, auth_headers, db_session, provider):
        connection = CONNECTIONS[provider]
        address = f"{provider}_url"
        created = client.post(
            ROOT,
            headers=auth_headers,
            json={"name": "Workshop", "provider": provider, **connection},
        )
        assert created.status_code == 201, created.text
        initial = created.json()
        assert initial[address] == connection[address].removesuffix("/")
        assert initial["has_raise3d_password"] is (provider == "raise3d")
        assert "raise3d_password" not in initial
        assert SECRET not in created.text
        assert initial["capabilities"]["can_live_status"] is True
        assert initial["capabilities"]["can_start"] is False
        assert initial["capabilities"]["can_upload"] is False
        endpoint = f"{ROOT}/{initial['id']}"
        changed = client.patch(
            endpoint, headers=auth_headers, json={address: "http://new.invalid"}
        )
        assert changed.status_code == 200
        assert changed.json()["edit_version"] > initial["edit_version"]
        saved = client.get(endpoint, headers=auth_headers).json()
        assert saved[address] == "http://new.invalid"
        row = db_session.get(Printer, initial["id"])
        assert row.raise3d_password == connection.get("raise3d_password")
        headers = user_headers(db_session, "viewer")
        grant_printer(db_session, "viewer", row, PrinterRole.VIEW)
        viewed = client.get(endpoint, headers=headers).json()
        assert viewed[address] is None
        assert viewed["has_raise3d_password"] is False

    def test_protects_the_developer_password(self, client, auth_headers, db_session):
        created = client.post(
            ROOT,
            headers=auth_headers,
            json={"name": "Pro2", "provider": "raise3d", **CONNECTIONS["raise3d"]},
        )
        assert created.status_code == 201
        key = created.json()["id"]
        replacement = "replacement-pass"
        response = client.patch(
            f"{ROOT}/{key}",
            headers=auth_headers,
            json={"raise3d_password": replacement},
        )
        assert response.status_code == 200
        assert response.json()["edit_version"] > created.json()["edit_version"]
        assert db_session.get(Printer, key).raise3d_password == replacement
        stored = db_session.connection().scalar(
            text("SELECT raise3d_password FROM printers WHERE id=:key"), {"key": key}
        )
        assert stored and replacement not in stored
        diffs = (
            db_session.connection()
            .scalars(text("SELECT diff_json FROM audit_logs"))
            .all()
        )
        for value in (SECRET, replacement):
            assert value not in response.text
            assert all(value not in diff for diff in diffs)

    @pytest.mark.parametrize(
        ("provider", "overrides"),
        [
            ("ultimaker", {"ultimaker_url": None}),
            ("ultimaker", {"ultimaker_url": "http://user:code@printer.invalid"}),
            ("raise3d", {"raise3d_url": None}),
            ("raise3d", {"raise3d_url": "http://printer.invalid/v1/login"}),
            ("raise3d", {"raise3d_password": None}),
            ("raise3d", {"raise3d_password": "  "}),
            ("raise3d", {"raise3d_password": "abc\ndef"}),
            ("raise3d", {"raise3d_password": "x" * 256}),
        ],
    )
    def test_rejects_bad_connection_data(
        self, client, auth_headers, provider, overrides
    ):
        response = client.post(
            ROOT,
            headers=auth_headers,
            json={
                "name": "Lab",
                "provider": provider,
                **CONNECTIONS[provider],
                **overrides,
            },
        )
        assert response.status_code == 422
        assert SECRET not in response.text
