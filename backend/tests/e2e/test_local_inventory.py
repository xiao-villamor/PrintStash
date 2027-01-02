"""E2E: a fresh installation tracks a physical roll without Spoolman.

An administrator installs PrintStash, registers a 1,000 g roll on a 200 g spool and
later puts it on the scale. The scale reads 825 g, so 625 g of filament remain. A new
session must read that balance back with the movements that explain it. If this goes
red, an operator without Spoolman either cannot register a roll, or sees a weight
that disappears or cannot be traced after reloading.
"""

from __future__ import annotations

from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.modules.work import events
from tests.e2e._backup_helpers import setup_and_login, sign_in
from tests.e2e._jobs import create_backup
from tests.factories import bearer, build_user

CREATE_OPERATION = UUID("00000000-0000-4000-8000-000000000001")
WEIGH_OPERATION = UUID("00000000-0000-4000-8000-000000000002")
WEIGH_REASON = "Weighed after a long print"


class TestLocalInventory:
    @pytest.mark.asyncio
    async def test_weighed_roll_keeps_its_balance_history_after_reload(
        self, api, tmp_path
    ) -> None:
        headers = await setup_and_login(api, tmp_path)
        fresh = await api.get("/api/v1/inventory", headers=headers)
        assert fresh.status_code == 200, fresh.text
        assert fresh.json() == {"source": "unconfigured", "spools": []}

        created = await api.post(
            "/api/v1/inventory/spools",
            json={
                "operation_id": str(CREATE_OPERATION),
                "name": "Workshop PLA",
                "material": "PLA",
                "color_hex": "FF6A13",
                "vendor": "Example Filaments",
                "location": "Shelf A",
                "tare_g": 200,
                "initial_g": 1000,
                "remaining_g": 1000,
            },
            headers=headers,
        )
        assert created.is_success, created.text
        spool = created.json()
        weighed = await api.post(
            f"/api/v1/inventory/spools/{spool['id']}/weigh",
            json={
                "revision": spool["revision"],
                "operation_id": str(WEIGH_OPERATION),
                "kind": "gross",
                "grams": 825,
                "reason": WEIGH_REASON,
            },
            headers=headers,
        )
        assert weighed.is_success, weighed.text

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://app",
            headers={"Origin": "http://app"},
        ) as reloaded:
            reloaded_headers = await sign_in(reloaded)
            inventory = await reloaded.get(
                "/api/v1/inventory", headers=reloaded_headers
            )
            history = await reloaded.get(
                f"/api/v1/inventory/spools/{spool['id']}/history",
                headers=reloaded_headers,
            )

        assert inventory.status_code == 200, inventory.text
        assert inventory.json() == {
            "source": "local",
            "spools": [
                {
                    "id": spool["id"],
                    "label_ref": spool["label_ref"],
                    "specifications": None,
                    "remaining_m": None,
                    "in_progress_g": None,
                    "revision": weighed.json()["revision"],
                    "name": "Workshop PLA",
                    "material": "PLA",
                    "color_hex": "FF6A13",
                    "vendor": "Example Filaments",
                    "location": "Shelf A",
                    "tare_g": 200,
                    "initial_g": 1000,
                    "remaining_g": 625,
                    "archived": False,
                }
            ],
        }
        assert history.status_code == 200, history.text
        movements = sorted(history.json(), key=lambda movement: movement["id"])
        assert [
            (movement["kind"], movement["delta_g"], movement["balance_g"])
            for movement in movements
        ] == [("opening", 1000, 1000), ("gross", -375, 625)]
        assert movements[-1]["reason"] == WEIGH_REASON

    @pytest.mark.asyncio
    async def test_restores_the_backed_up_spool_ledger(self, api, tmp_path) -> None:
        headers = await setup_and_login(api, tmp_path)
        created = await api.post(
            "/api/v1/inventory/spools",
            json={
                "operation_id": str(CREATE_OPERATION),
                "name": "Partly used PETG",
                "material": "PETG",
                "color_hex": None,
                "vendor": None,
                "location": None,
                "tare_g": None,
                "initial_g": 1000,
                "remaining_g": 350,
            },
            headers=headers,
        )
        assert created.is_success, created.text
        spool = created.json()
        path = f"/api/v1/inventory/spools/{spool['id']}"
        backup = await create_backup(api, headers)
        adjusted = await api.post(
            f"{path}/weigh",
            json={
                "revision": spool["revision"],
                "operation_id": str(WEIGH_OPERATION),
                "kind": "adjust",
                "grams": -30,
                "reason": "Test print",
            },
            headers=headers,
        )
        assert adjusted.is_success, adjusted.text
        assert adjusted.json()["remaining_g"] == 320

        restored = await api.post(
            f"/api/v1/backups/{backup['backup_id']}/restore", headers=headers
        )
        assert restored.status_code == 200, restored.text
        headers = await sign_in(api)
        inventory = await api.get("/api/v1/inventory", headers=headers)
        assert inventory.json() == {"source": "local", "spools": [spool]}
        history = await api.get(f"{path}/history", headers=headers)
        assert [entry["balance_g"] for entry in history.json()] == [350]

    def test_printer_receives_committed_spool_events(self, e2e_db, app):
        admin = build_user(e2e_db, "spool-admin", superuser=True)
        headers = bearer(admin)
        client = TestClient(app)
        bus = app.state.event_bus
        with client.websocket_connect("/api/v1/spool", headers=headers) as ws:
            ws.portal.call(bus.start)
            events.bind(bus)
            try:
                created = client.post(
                    "/api/v1/inventory/spools",
                    headers=headers,
                    json={
                        "operation_id": str(CREATE_OPERATION),
                        "name": "Blue",
                        "material": "PLA",
                        "initial_g": 1000,
                        "remaining_g": 800,
                    },
                )
                assert created.status_code == 201, created.text
                notice = ws.receive_json()
                assert notice["type"] == "added"
                assert notice["resource"] == "spool"
                assert notice["payload"]["id"] == created.json()["id"]
                used = client.put(
                    f"/api/v1/spool/{created.json()['id']}/use",
                    headers=headers,
                    json={"use_weight": 15},
                )
                assert used.status_code == 200, used.text
                updated = ws.receive_json()
                assert updated["type"] == "updated"
                assert updated["payload"] == used.json()
                assert updated["payload"]["remaining_weight"] == 785
            finally:
                events.bind(None)
                ws.portal.call(bus.stop)
