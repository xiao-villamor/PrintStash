"""A printer client sees local balances in Spoolman units without losing stock on retries."""

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tests.factories.protocols import MakeLocalSpool

SPOOLS = "/api/v1/spool"
KEY = "4483abef-5d46-4742-9ec8-0e22e3a71d11"


class TestSpoolCompatibility:
    def test_rejects_oversized_pages(self, client: TestClient, auth_headers):
        response = client.get(SPOOLS, params={"limit": 1001}, headers=auth_headers)
        assert response.status_code == 422

    def test_lists_active_rolls_by_default(
        self, client: TestClient, auth_headers, make_local_spool: MakeLocalSpool
    ):
        make_local_spool("Empty", archived=True)
        roll = make_local_spool("Ocean", vendor="Print", remaining_g=500)
        response = client.get(SPOOLS, headers=auth_headers)
        assert response.status_code == 200
        [item] = response.json()
        assert item["id"] == roll.id
        assert item["filament"]["vendor"]["name"] == "Print"
        assert item["remaining_weight"] == 500
        assert item["remaining_length"] is None
        page = client.get(
            SPOOLS,
            params={"allow_archived": True, "limit": 1, "offset": 1},
            headers=auth_headers,
        )
        assert page.json() == [item]

    @pytest.mark.parametrize(
        ("report", "expected"),
        [({"use_length": 1000}, 96.073), ({"use_weight": 3.5}, 96.5)],
    )
    def test_replaying_usage_debits_once(
        self,
        client: TestClient,
        auth_headers,
        make_local_spool: MakeLocalSpool,
        report,
        expected,
    ):
        roll = make_local_spool(
            "Ocean",
            remaining_g=100,
            specifications={"diameter_mm": 2, "density_g_cm3": 1.25},
        )
        path = f"{SPOOLS}/{roll.id}"
        headers = {**auth_headers, "Idempotency-Key": KEY}
        for _ in range(2):
            used = client.put(f"{path}/use", headers=headers, json=report)
            assert used.status_code == 200, used.text
            assert used.json()["remaining_weight"] == expected
        assert client.get(path, headers=auth_headers).json() == used.json()
        assert (
            client.put(
                f"{path}/use", headers=headers, json={"use_weight": 1}
            ).status_code
            == 409
        )

    @pytest.mark.parametrize(
        "report",
        [
            {"use_length": 1000},
            {"use_weight": 101},
            {"use_weight": -1},
            {"use_weight": 0.0001},
            {"use_weight": 1, "use_length": 1},
            {},
        ],
    )
    def test_invalid_usage_preserves_stock(
        self, client: TestClient, auth_headers, make_local_spool: MakeLocalSpool, report
    ):
        roll = make_local_spool("Unknown geometry", remaining_g=100)
        path = f"{SPOOLS}/{roll.id}"
        assert (
            client.put(f"{path}/use", headers=auth_headers, json=report).status_code
            == 422
        )
        assert client.get(path, headers=auth_headers).json()["remaining_weight"] == 100

    def test_requires_inventory_authority(self, client: TestClient, user_headers):
        assert client.get(SPOOLS).status_code == 401
        assert client.get(SPOOLS, headers=user_headers(scope="read")).status_code == 403
        assert (
            client.put(
                f"{SPOOLS}/1/use",
                headers=user_headers(scope="write"),
                json={"use_weight": 1},
            ).status_code
            == 403
        )


class TestSpoolSocket:
    def test_refuses_missing_credentials(self, client: TestClient):
        with (
            pytest.raises(WebSocketDisconnect) as closed,
            client.websocket_connect(SPOOLS),
        ):
            pytest.fail("Unauthenticated spool stream")
        assert closed.value.code == 1008

    def test_refuses_members(self, client: TestClient, user_headers):
        with (
            pytest.raises(WebSocketDisconnect) as closed,
            client.websocket_connect(SPOOLS, headers=user_headers(scope="read")),
        ):
            pytest.fail("Member received the administrator spool stream")
        assert closed.value.code == 1008
