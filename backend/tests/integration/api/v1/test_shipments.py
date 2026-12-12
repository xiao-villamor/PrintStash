"""Administrative HTTP journey from a shipment draft to dispatch."""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from tests.factories import build_user
from tests.factories.identity import bearer
from tests.factories.shipment_lots import (
    MakeClosedLot,
)
from tests.factories.shipment_lots import (
    make_closed_lot as make_closed_lot,
)

BASE = "/api/v1/shipments"


def command_headers(headers: dict[str, str], key: str) -> dict[str, str]:
    return headers | {"Idempotency-Key": key}


@pytest.fixture
def mixed_draft(make_closed_lot: MakeClosedLot) -> dict:
    lot_a = make_closed_lot("EUR", 2, 4_000_000)
    lot_b = make_closed_lot("EUR", 1, 3_000_000)
    return {
        "currency": "EUR",
        "reference": "Order 42",
        "items": [{"lot_id": lot_b, "quantity": 1}, {"lot_id": lot_a, "quantity": 2}],
        "lines": [
            {
                "kind": "fixed",
                "category": "packaging",
                "label": "Box",
                "amount": "1.00",
            },
            {
                "kind": "fixed",
                "category": "shipping",
                "label": "Postage",
                "amount": "4.01",
            },
        ],
    }


def create_url(
    client: TestClient, headers: dict[str, str], draft: dict, key: str = "create"
) -> str:
    response = client.post(BASE, headers=command_headers(headers, key), json=draft)
    assert response.status_code == 201, response.text
    return f"{BASE}/{response.json()['id']}"


def reviewed(
    client: TestClient, url: str, headers: dict[str, str], payload: dict | None = None
) -> dict:
    response = client.post(f"{url}/preview", headers=headers, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def confirm_payload(review: dict) -> dict:
    return {key: review[key] for key in ("version", "preview_hash")}


class TestShipments:
    def test_mixed_currency_is_rejected(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_closed_lot: MakeClosedLot,
    ) -> None:
        eur = make_closed_lot("EUR", 1, 2_000_000)
        jpy = make_closed_lot("JPY", 1, 3_000_000)
        result = client.post(
            BASE,
            headers=command_headers(auth_headers, "mixed"),
            json={
                "currency": "EUR",
                "items": [{"lot_id": lot_id, "quantity": 1} for lot_id in (eur, jpy)],
            },
        )
        assert result.status_code == 422
        assert result.json()["detail"] == "shipment_currency_mismatch"
        assert client.get(BASE, headers=auth_headers).json()["items"] == []

    def test_read_token_cannot_create(
        self, client: TestClient, db_session: Session
    ) -> None:
        admin = build_user(db_session, superuser=True)
        db_session.commit()
        response = client.post(
            BASE,
            headers=command_headers(bearer(admin, scope="read"), "no-write"),
            json={"currency": "EUR", "items": [{"lot_id": 1, "quantity": 1}]},
        )
        assert response.status_code == 401
        assert response.json()["detail"] == "insufficient_scope"

    def test_mixed_shipment_posts_1201(
        self, client: TestClient, auth_headers: dict[str, str], mixed_draft: dict
    ) -> None:
        url = create_url(client, auth_headers, mixed_draft)
        for action in ("reserve", "dispatch"):
            review = reviewed(client, url, auth_headers)
            response = client.post(
                f"{url}/{action}",
                headers=command_headers(auth_headers, action),
                json=confirm_payload(review),
            )
            assert response.status_code == 200, response.text
        persisted = client.get(url, headers=auth_headers).json()
        assert persisted == response.json()
        assert persisted["state"] == "dispatched"
        receipt = persisted["receipt"]["allocation"]
        assert receipt["total_minor_units"] == "1201"
        assert receipt["manufacturing"]["minor_units"] == "700"
        assert [row["allocation"]["minor_units"] for row in receipt["lines"]] == [
            "100",
            "401",
        ]
        assert [
            [
                position["minor_units_per_position"]
                for position in row["allocation"]["positions"]
            ]
            for row in receipt["lines"]
        ] == [["34", "33", "33"], ["134", "133"]]
        history = client.get(
            f"{url}/history", headers=auth_headers, params={"limit": 2}
        ).json()
        assert [row["change"]["operation"] for row in history["items"]] == [
            "create",
            "reserve",
        ]
        assert history["next_cursor"] == 2
        assert client.get(
            f"{url}/history", headers=auth_headers, params={"cursor": 2}
        ).json() == {
            "items": [persisted],
            "next_cursor": None,
        }

    def test_confirmation_replay_returns_original_receipt(
        self, client: TestClient, auth_headers: dict[str, str], mixed_draft: dict
    ) -> None:
        url = create_url(client, auth_headers, mixed_draft)
        reserve = confirm_payload(reviewed(client, url, auth_headers))
        headers = command_headers(auth_headers, "reserve")
        first = client.post(f"{url}/reserve", headers=headers, json=reserve)
        assert first.status_code == 200, first.text
        review = reviewed(client, url, auth_headers)
        dispatched = client.post(
            f"{url}/dispatch",
            headers=command_headers(auth_headers, "dispatch"),
            json=confirm_payload(review),
        )
        assert dispatched.status_code == 200, dispatched.text
        replay = client.post(f"{url}/reserve", headers=headers, json=reserve)
        assert replay.status_code == 200
        assert replay.json() == first.json()
        assert client.get(url, headers=auth_headers).json() == dispatched.json()

    def test_expense_change_conflicts_under_same_key(
        self, client: TestClient, auth_headers: dict[str, str], mixed_draft: dict
    ) -> None:
        url = create_url(client, auth_headers, mixed_draft)
        headers = command_headers(auth_headers, "patch")
        first = client.patch(
            url, headers=headers, json={"version": 1, "lines": mixed_draft["lines"][:1]}
        )
        assert first.status_code == 200, first.text
        changed = [mixed_draft["lines"][0] | {"amount": "2.00"}]
        conflict = client.patch(
            url, headers=headers, json={"version": 1, "lines": changed}
        )
        assert conflict.status_code == 409
        assert conflict.json()["detail"] == "shipment_idempotency_conflict"
        assert client.get(url, headers=auth_headers).json() == first.json()

    def test_preview_is_read_only(
        self, client: TestClient, auth_headers: dict[str, str], mixed_draft: dict
    ) -> None:
        url = create_url(client, auth_headers, mixed_draft)
        initial = client.get(url, headers=auth_headers).json()
        assert reviewed(client, url, auth_headers) == reviewed(
            client, url, auth_headers
        )
        assert client.get(url, headers=auth_headers).json() == initial
        lot_id = mixed_draft["items"][0]["lot_id"]
        stock = client.get(
            f"{BASE}/availability", headers=auth_headers, params={"lot_id": lot_id}
        ).json()
        assert stock["free"] == stock["accepted"] == 1
        assert stock["reserved"] == stock["committed"] == 0

    @pytest.mark.parametrize(
        ("field", "value", "status", "detail"),
        [
            ("version", 2, 412, "shipment_version_conflict"),
            ("preview_hash", "0" * 64, 409, "shipment_preview_changed"),
        ],
    )
    def test_precondition_refuses_stale_confirmation(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        mixed_draft: dict,
        field: str,
        value: str | int,
        status: int,
        detail: str,
    ) -> None:
        url = create_url(client, auth_headers, mixed_draft)
        body = confirm_payload(reviewed(client, url, auth_headers))
        result = client.post(
            f"{url}/reserve",
            headers=command_headers(auth_headers, "reserve"),
            json=body | {field: value},
        )
        assert result.status_code == status
        assert result.json()["detail"] == detail
        assert client.get(url, headers=auth_headers).json()["state"] == "draft"

    @pytest.mark.parametrize(
        ("method", "path", "body"),
        [
            ("GET", "", None),
            ("GET", "/availability?lot_id=1", None),
            ("GET", "/1", None),
            ("GET", "/1/history", None),
            ("POST", "/1/preview", None),
            ("POST", "", {"currency": "EUR", "items": [{"lot_id": 1, "quantity": 1}]}),
            ("PATCH", "/1", {"version": 1}),
            ("POST", "/1/reserve", {"version": 1, "preview_hash": "0" * 64}),
            ("POST", "/1/dispatch", {"version": 1, "preview_hash": "0" * 64}),
            ("POST", "/1/cancel", {"version": 1}),
            (
                "POST",
                "/1/return",
                {
                    "version": 1,
                    "preview_hash": "0" * 64,
                    "kind": "return",
                    "reason": "Return",
                    "returned": [{"lot_id": 1, "start": 1, "end": 2}],
                },
            ),
            (
                "POST",
                "/1/corrections",
                {
                    "version": 1,
                    "preview_hash": "0" * 64,
                    "kind": "credit",
                    "reason": "Refund",
                    "credits": [
                        {
                            "line_id": 0,
                            "positions": [{"lot_id": 1, "start": 1, "end": 2}],
                        }
                    ],
                },
            ),
        ],
    )
    def test_shipment_routes_require_admin(
        self,
        client: TestClient,
        db_session: Session,
        method: str,
        path: str,
        body: dict | None,
    ) -> None:
        assert client.request(method, BASE + path, json=body).status_code == 401
        operator = build_user(db_session)
        db_session.commit()
        response = client.request(
            method,
            BASE + path,
            headers=command_headers(bearer(operator, scope="write"), "operator"),
            json=body,
        )
        assert response.status_code == 403, response.text

    def test_return_wire_contract_preserves_postage(
        self, client: TestClient, auth_headers: dict[str, str], mixed_draft: dict
    ) -> None:
        url = create_url(client, auth_headers, mixed_draft)
        for action in ("reserve", "dispatch"):
            review = reviewed(client, url, auth_headers)
            dispatched = client.post(
                f"{url}/{action}",
                headers=command_headers(auth_headers, action),
                json=confirm_payload(review),
            )
            assert dispatched.status_code == 200, dispatched.text
        lot_id = mixed_draft["items"][0]["lot_id"]
        selected = [{"lot_id": lot_id, "start": 1, "end": 2}]
        request = {
            "kind": "return",
            "reason": "Good condition",
            "returned": selected,
            "restocked": selected,
        }
        preview = reviewed(client, url, auth_headers, request)
        result = client.post(
            f"{url}/return",
            headers=command_headers(auth_headers, "returned"),
            json=request | confirm_payload(preview),
        )
        assert result.status_code == 200, result.text
        assert result.json()["receipt"] == dispatched.json()["receipt"]

        credit = {
            "kind": "credit",
            "reason": "Box adjustment",
            "credits": [{"line_id": 1, "positions": selected, "amount": "0.10"}],
        }
        review = reviewed(client, url, auth_headers, credit)
        corrected = client.post(
            f"{url}/corrections",
            headers=command_headers(auth_headers, "credit"),
            json=credit | confirm_payload(review),
        )
        assert corrected.status_code == 200, corrected.text
        assert corrected.json()["credited_minor_units"] == "10"
        assert (
            corrected.json()["change"]["adjustment"]["credits"][0]["allocation"][
                "minor_units"
            ]
            == "-10"
        )
        assert corrected.json()["receipt"] == dispatched.json()["receipt"]

    def test_shipment_list_paginates_by_id(
        self, client: TestClient, auth_headers: dict[str, str], mixed_draft: dict
    ) -> None:
        urls = [
            create_url(client, auth_headers, mixed_draft, key)
            for key in ("first", "second")
        ]
        ids = [int(url.rsplit("/", 1)[1]) for url in urls]
        first = client.get(BASE, headers=auth_headers, params={"limit": 1}).json()
        assert [row["id"] for row in first["items"]] == ids[:1]
        assert first["next_cursor"] == ids[0]
        second = client.get(
            BASE, headers=auth_headers, params={"cursor": ids[0]}
        ).json()
        assert [row["id"] for row in second["items"]] == ids[1:]
        assert second["next_cursor"] is None

    def test_create_replays_before_owner_is_known(
        self, client: TestClient, auth_headers: dict[str, str], mixed_draft: dict
    ) -> None:
        first = create_url(client, auth_headers, mixed_draft)
        replay = create_url(client, auth_headers, mixed_draft)
        assert replay == first
        page = client.get(BASE, headers=auth_headers).json()
        assert len(page["items"]) == 1
