"""An administrator can register a stock K1 on the LAN without enabling controls."""

import pytest

from app.db.models import PrinterProvider, PrinterRole
from tests.factories import build_printer
from tests.integration.api.v1.printers._helpers import grant_printer, user_headers

CONNECTION = {
    "name": "K1 on LAN",
    "provider": "creality_lan",
    "creality_url": "ws://printer.invalid:9999/",
    "model_name": "Creality K1",
}


@pytest.fixture(autouse=True)
def _share_printer_db(threaded_hub_db: None) -> None:
    """The live monitor uses a second database connection during setup."""


class TestCrealityLan:
    def test_persists_the_monitor_address(self, client, auth_headers):
        response = client.post(
            "/api/v1/printers", json=CONNECTION, headers=auth_headers
        )

        assert response.status_code == 201, response.text
        printer = response.json()
        assert printer["provider"] == "creality_lan"
        assert printer["creality_url"] == "ws://printer.invalid:9999"
        assert printer["capabilities"]["can_live_status"] is True
        assert printer["capabilities"]["can_upload"] is False
        assert printer["capabilities"]["can_start"] is False
        url = f"/api/v1/printers/{printer['id']}"
        changed = client.patch(
            url, json={"creality_url": "ws://k1.invalid:9999"}, headers=auth_headers
        )
        assert changed.status_code == 200
        assert changed.json()["edit_version"] > printer["edit_version"]
        saved = client.get(url, headers=auth_headers).json()
        assert saved["creality_url"] == "ws://k1.invalid:9999"
        assert saved["model_name"] == "Creality K1"

    @pytest.mark.parametrize(
        "value",
        [
            None,
            " ",
            "ws://private:secret@device:9999",
            "http://device:9999",
            "ws://device:0",
            "ws://device:9999/other",
        ],
    )
    def test_rejects_invalid_connection_details(self, client, auth_headers, value):
        response = client.post(
            "/api/v1/printers",
            headers=auth_headers,
            json={**CONNECTION, "creality_url": value},
        )
        assert response.status_code == 422
        assert "secret" not in response.text

    @pytest.mark.parametrize(
        ("provider", "field"), [("creality_lan", "creality_url"), ("duet", "duet_url")]
    )
    def test_protects_the_address(self, client, db_session, provider, field):
        printer = build_printer(db_session, provider=PrinterProvider(provider))
        headers = user_headers(db_session, "viewer")
        grant_printer(db_session, "viewer", printer, PrinterRole.VIEW)
        endpoint = f"/api/v1/printers/{printer.id}"

        response = client.get(endpoint, headers=headers)

        assert response.status_code == 200
        assert response.json()[field] is None
        assert response.json()["has_duet_password"] is False
        assert "duet_password" not in response.json()
        assert (
            client.patch(
                endpoint, headers=headers, json={field: getattr(printer, field)}
            ).status_code
            == 403
        )
