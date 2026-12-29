"""Branded Moonraker presets retain the chosen model and Duet secrets stay private."""

import pytest
from sqlalchemy import text

from app.db.models import Printer

DUET = {"name": "Workshop Duet", "provider": "duet", "duet_url": "http://duet.invalid/"}
MOONRAKER = {
    "name": "Workshop",
    "provider": "moonraker",
    "moonraker_url": "http://printer.invalid:7125",
}


@pytest.fixture(autouse=True)
def _share_printer_db(threaded_hub_db: None) -> None:
    """Creating printers launches real status monitors."""


class TestPrinterPresets:
    @pytest.mark.parametrize(
        ("connection", "remains_default"),
        [
            (DUET, False),
            (
                {
                    "provider": "octoprint",
                    "octoprint_url": "http://octo.invalid",
                    "octoprint_api_key": "test-key",
                },
                True,
            ),
        ],
        ids=["monitor", "dispatch"],
    )
    def test_updates_the_default_on_a_provider_switch(
        self, client, auth_headers, connection, remains_default
    ):
        created = client.post("/api/v1/printers", headers=auth_headers, json=MOONRAKER)
        assert created.status_code == 201
        printer_id = created.json()["id"]
        default = client.patch(
            f"/api/v1/fleet/printers/{printer_id}/routing",
            headers=auth_headers,
            json={"is_default": True},
        )
        assert default.status_code == 200
        assert default.json()["is_default"]

        url = f"/api/v1/printers/{printer_id}"
        switched = client.patch(url, headers=auth_headers, json=connection)
        assert switched.status_code == 200, switched.text
        assert switched.json()["is_default"] is remains_default
        assert (
            client.get(url, headers=auth_headers).json()["is_default"]
            is remains_default
        )

    def test_clears_the_old_preset_on_a_provider_switch(self, client, auth_headers):
        created = client.post(
            "/api/v1/printers",
            headers=auth_headers,
            json={**MOONRAKER, "provider_variant": "elegoo_neptune4"},
        )
        assert created.status_code == 201
        url = f"/api/v1/printers/{created.json()['id']}"
        switched = client.patch(url, headers=auth_headers, json=DUET)
        assert switched.status_code == 200, switched.text
        saved = client.get(url, headers=auth_headers).json()
        assert saved["provider"] == "duet"
        assert saved["provider_variant"] is None

    def test_clears_a_preset_explicitly(self, client, auth_headers):
        created = client.post(
            "/api/v1/printers",
            headers=auth_headers,
            json={**MOONRAKER, "provider_variant": "snapmaker_u1"},
        )
        assert created.status_code == 201
        url = f"/api/v1/printers/{created.json()['id']}"
        changed = client.patch(
            url, headers=auth_headers, json={"provider_variant": None}
        )
        assert changed.status_code == 200, changed.text
        saved = client.get(url, headers=auth_headers).json()
        assert saved["provider"] == "moonraker"
        assert saved["provider_variant"] is None

    @pytest.mark.parametrize(
        ("variant", "detected"),
        [
            ("sovol_sv08", "Sovol SV08 family"),
            ("sovol_sv06_ace", "Sovol SV06 ACE family"),
            ("sovol_zero", "Sovol Zero"),
            ("snapmaker_u1", "Snapmaker U1"),
            ("ratrig_ratos", "RatRig with RatOS"),
            ("voron_moonraker", "Voron with Moonraker"),
            ("creality_k2", "Creality K2 family"),
            ("qidi", "QIDI"),
            ("anycubic_rinkhals", "Anycubic with Rinkhals"),
        ],
    )
    def test_persists_the_selected_variant(
        self, client, auth_headers, variant, detected
    ):
        response = client.post(
            "/api/v1/printers",
            headers=auth_headers,
            json={**MOONRAKER, "provider_variant": variant, "api_key": "example-key"},
        )
        assert response.status_code == 201, response.text
        assert "example-key" not in response.text
        saved = client.get(
            f"/api/v1/printers/{response.json()['id']}", headers=auth_headers
        ).json()
        assert saved["provider"] == "moonraker"
        assert saved["provider_variant"] == variant
        assert saved["detected_model"] == detected
        assert saved["moonraker_url"] == MOONRAKER["moonraker_url"]
        assert saved["capabilities"]["can_upload"] is True
        assert saved["has_api_key"] is True

    @pytest.mark.parametrize("variant", ["creality_k2", "qidi", "anycubic_rinkhals"])
    def test_gives_a_generic_printer_a_named_setup(self, client, auth_headers, variant):
        created = client.post("/api/v1/printers", headers=auth_headers, json=MOONRAKER)
        url = f"/api/v1/printers/{created.json()['id']}"

        changed = client.patch(
            url, headers=auth_headers, json={"provider_variant": variant}
        )

        assert changed.status_code == 200, changed.text
        saved = client.get(url, headers=auth_headers).json()
        assert saved["provider_variant"] == variant
        assert saved["moonraker_url"] == MOONRAKER["moonraker_url"]

    def test_preserves_an_explicit_model(self, client, auth_headers):
        response = client.post(
            "/api/v1/printers",
            headers=auth_headers,
            json={
                **MOONRAKER,
                "provider_variant": "sovol_sv08",
                "model_name": "Sovol SV08 MAX",
            },
        )
        assert response.status_code == 201
        assert response.json()["model_name"] == "Sovol SV08 MAX"

    @pytest.mark.parametrize("variant", ["snapmaker_u1", "creality_k2"])
    def test_rejects_nonmatching_variants(self, client, auth_headers, variant):
        extra = {"provider_variant": variant}
        response = client.post(
            "/api/v1/printers", headers=auth_headers, json={**DUET, **extra}
        )
        assert response.status_code == 422

        printer = client.post(
            "/api/v1/printers", headers=auth_headers, json=DUET
        ).json()
        url = f"/api/v1/printers/{printer['id']}"
        changed = client.patch(
            url, headers=auth_headers, json={**extra, "name": "Should not persist"}
        )
        assert changed.status_code in {400, 422}
        saved = client.get(url, headers=auth_headers).json()
        assert saved["provider_variant"] is None
        assert saved["name"] == DUET["name"]


class TestDuet:
    def test_removes_the_password_only_on_explicit_null(self, client, auth_headers):
        created = client.post(
            "/api/v1/printers",
            headers=auth_headers,
            json={**DUET, "duet_password": "temporary-password"},
        )
        assert created.status_code == 201
        url = f"/api/v1/printers/{created.json()['id']}"
        renamed = client.patch(url, headers=auth_headers, json={"name": "Controller"})
        assert renamed.status_code == 200
        assert renamed.json()["has_duet_password"]
        cleared = client.patch(url, headers=auth_headers, json={"duet_password": None})
        assert cleared.status_code == 200
        assert not client.get(url, headers=auth_headers).json()["has_duet_password"]

    def test_protects_the_password(self, client, auth_headers, db_session):
        password = "test-dsf-password"
        response = client.post(
            "/api/v1/printers",
            headers=auth_headers,
            json={**DUET, "duet_password": password},
        )
        assert response.status_code == 201, response.text
        assert password not in response.text
        printer = response.json()
        assert printer["duet_url"] == "http://duet.invalid"
        assert printer["has_duet_password"] is True
        assert "duet_password" not in printer
        assert printer["capabilities"]["can_start"] is False
        assert printer["capabilities"]["can_live_status"] is True
        url = f"/api/v1/printers/{printer['id']}"
        changed = client.patch(url, headers=auth_headers, json={"name": "Renamed"})
        assert changed.status_code == 200
        row = db_session.get(Printer, printer["id"])
        assert row.duet_password == password
        encrypted = db_session.connection().scalar(
            text("SELECT duet_password FROM printers WHERE id=:id"),
            {"id": printer["id"]},
        )
        assert encrypted and password not in encrypted
        rotated = client.patch(
            url, headers=auth_headers, json={"duet_password": "updated-code"}
        )
        assert rotated.status_code == 200
        assert "updated-code" not in rotated.text
        db_session.refresh(row)
        assert row.duet_password == "updated-code"
        diffs = (
            db_session.connection()
            .scalars(text("SELECT diff_json FROM audit_logs"))
            .all()
        )
        assert all(
            password not in diff and "updated-code" not in diff for diff in diffs
        )

    def test_allows_an_open_controller(self, client, auth_headers):
        response = client.post("/api/v1/printers", headers=auth_headers, json=DUET)
        assert response.status_code == 201
        assert response.json()["has_duet_password"] is False

    @pytest.mark.parametrize(
        "change",
        [
            {"duet_url": None},
            {"duet_url": "ftp://device.invalid"},
            {"duet_url": "http://user:secret@device.invalid"},
            {"duet_url": "http://device.invalid/machine/status"},
            {"duet_password": "  "},
            {"duet_password": "x" * 256},
        ],
    )
    def test_rejects_a_malformed_connection(self, client, auth_headers, change):
        response = client.post(
            "/api/v1/printers",
            headers=auth_headers,
            json={**DUET, "duet_password": "secret", **change},
        )
        assert response.status_code == 422
        assert "secret" not in response.text
