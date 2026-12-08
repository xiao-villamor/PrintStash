"""The print setup read authorizes both objects and reports plate-specific tools."""

import io
import zipfile

import pytest

from app.db.models import PrinterRole
from app.modules.printing.loaded_spool_plan import LoadedSlot
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import build_printer
from tests.integration.api.v1.printers._helpers import grant_printer, user_headers


@pytest.fixture
def prepare_route(db_session, make_model, make_file):
    package = io.BytesIO()
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr(
            "Metadata/plate_1.gcode", "; filament: 1\n; filament_type = PLA;PETG\n"
        )
        archive.writestr(
            "Metadata/plate_3.gcode", "; filament: 2\n; filament_type = PLA;PETG\n"
        )
    body = package.getvalue()
    get_backend().write_bytes(body, "prints/setup.gcode.3mf")
    file = make_file(
        make_model("Setup"),
        filename="setup.gcode.3mf",
        ftype="gcode",
        path="prints/setup.gcode.3mf",
        size_bytes=len(body),
    )
    printer = build_printer(db_session, name="Setup", moonraker_url="http://printer")
    return (
        printer,
        file.id,
        f"/api/v1/printers/{printer.id}/prepare-print?file_id={file.id}&plate_index=3",
    )


def test_setup_returns_only_the_selected_plates_tools(
    client, auth_headers, prepare_route, monkeypatch
):
    from app.api.v1 import printers

    class FeedProvider:
        async def observe_loaded_feeds(self, catalog_url):
            return (
                LoadedSlot("first", "First slot", (0,), "empty"),
                LoadedSlot("second", "Second slot", (1,), "loaded", 5, "PETG"),
                LoadedSlot("third", "Third slot", (), "loaded"),
                LoadedSlot("fourth", "Fourth slot", (), "unknown"),
            )

    class Catalog:
        base_url = "http://catalog"

        async def get_spool(self, spool_id):
            return {
                "id": spool_id,
                "filament": {"id": 2, "name": "Grey", "material": "PETG"},
                "remaining_weight": 150,
            }

    monkeypatch.setattr(printers, "_provider_client", lambda *_: FeedProvider())
    monkeypatch.setattr(printers.runtime_config, "spoolman_enabled", lambda _: True)
    monkeypatch.setattr(printers, "get_spoolman_client", lambda _: Catalog())
    _, _, url = prepare_route

    response = client.get(url, headers=auth_headers)

    assert response.status_code == 200, response.text
    data = response.json()
    assert [slot["key"] for slot in data["slots"]] == [
        "first",
        "second",
        "third",
        "fourth",
    ]
    assert [entry["requirement"]["tool_index"] for entry in data["tools"]] == [1]
    assert data["tools"][0]["match"]["state"] == "matched"
    assert data["tools"][0]["match"]["slot"]["spool_id"] == 5


def test_setup_requires_authentication(client, prepare_route):
    _, _, url = prepare_route

    assert client.get(url).status_code == 401


def test_a_viewer_cannot_read_a_print_setup(client, db_session, prepare_route):
    printer, _, url = prepare_route
    headers = user_headers(db_session, "setup-viewer")
    grant_printer(db_session, "setup-viewer", printer, PrinterRole.VIEW)

    assert client.get(url, headers=headers).status_code == 403


@pytest.mark.parametrize(("tool_index", "expected_status"), [(0, 422), (1, 201)])
def test_queue_validates_spool_tools_against_the_selected_plate(
    client, auth_headers, prepare_route, tool_index, expected_status
):
    printer, file_id, _ = prepare_route
    response = client.post(
        "/api/v1/fleet/queue",
        headers=auth_headers,
        json={
            "printer_id": printer.id,
            "file_id": file_id,
            "plate_index": 3,
            "compatibility_policy": "allow_mismatch",
            "spool_plan": [{"tool_index": tool_index, "spool_id": 5}],
        },
    )

    assert response.status_code == expected_status, response.text
