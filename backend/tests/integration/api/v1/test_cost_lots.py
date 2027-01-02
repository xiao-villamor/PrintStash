"""HTTP custody of manufacturing costs and immutable command receipts."""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.schemas.production_costing import JobProductionCost
from tests.factories import build_user
from tests.factories.cost_attempts import (
    recorded_attempt,
)
from tests.factories.identity import bearer

BASE = "/api/v1/cost-lots"


@pytest.fixture
def lot_url(
    client: TestClient,
    auth_headers: dict[str, str],
    db_session: Session,
) -> str:
    attempt = recorded_attempt(
        db_session,
        failed=True,
        production_cost=JobProductionCost(
            currency="EUR",
            material=0.3,
            machine=0.5,
            total=0.8,
            estimated=False,
        ),
    )
    assert attempt.id is not None
    db_session.commit()
    response = client.post(
        BASE,
        headers=auth_headers | {"Idempotency-Key": "create"},
        json={
            "reference": "Failed run",
            "currency": "EUR",
            "attempt_ids": [attempt.id],
        },
    )
    assert response.status_code == 201, response.text
    return f"{BASE}/{response.json()['id']}"


def output_request(client: TestClient, url: str, headers: dict[str, str]) -> dict:
    response = client.post(f"{url}/preview", headers=headers)
    assert response.status_code == 200, response.text
    review = response.json()
    return dict(
        version=review["version"],
        preview_hash=review["preview_hash"],
        produced_units=0,
        accepted_units=0,
    )


@pytest.fixture
def confirmed_loss(
    client: TestClient,
    lot_url: str,
    auth_headers: dict[str, str],
) -> dict:
    response = client.post(
        f"{lot_url}/confirm-output",
        headers=auth_headers | {"Idempotency-Key": "output"},
        json=output_request(client, lot_url, auth_headers),
    )
    assert response.status_code == 200, response.text
    return response.json()


def _close_payload(client: TestClient, url: str, headers: dict[str, str]) -> dict:
    response = client.post(f"{url}/preview", headers=headers)
    assert response.status_code == 200, response.text
    data = response.json()
    return {"version": data["version"], "preview_hash": data["preview_hash"]}


class TestCostLots:
    def test_key_conflicts_when_confirmation_changes(
        self, client: TestClient, lot_url: str, auth_headers: dict[str, str]
    ) -> None:
        payload = output_request(client, lot_url, auth_headers)
        headers = auth_headers | {"Idempotency-Key": "output"}
        first = client.post(f"{lot_url}/confirm-output", headers=headers, json=payload)
        assert first.status_code == 200, first.text
        refused = client.post(
            f"{lot_url}/confirm-output",
            headers=headers,
            json=payload | {"produced_units": 1},
        )
        assert refused.status_code == 409
        assert refused.json()["detail"] == "cost_lot_idempotency_conflict"
        assert client.get(lot_url, headers=auth_headers).json() == first.json()

    @pytest.mark.parametrize(
        ("method", "path", "payload"),
        [
            ("GET", "", None),
            ("GET", "/candidates", None),
            ("GET", "/1", None),
            (
                "POST",
                "",
                {"reference": "Forbidden", "currency": "EUR", "attempt_ids": []},
            ),
            ("PATCH", "/1", {"version": 1, "reference": "Forbidden"}),
            ("POST", "/1/preview", None),
            (
                "POST",
                "/1/confirm-output",
                {
                    "version": 1,
                    "preview_hash": "0" * 64,
                    "produced_units": 0,
                    "accepted_units": 0,
                },
            ),
            ("POST", "/1/close", {"version": 1, "preview_hash": "0" * 64}),
            ("POST", "/1/archive", {"version": 1}),
        ],
    )
    def test_lot_routes_require_admin(
        self,
        client: TestClient,
        db_session: Session,
        method: str,
        path: str,
        payload: dict | None,
    ) -> None:
        assert client.request(method, BASE + path, json=payload).status_code == 401
        operator = build_user(db_session)
        db_session.commit()
        headers = bearer(operator, scope="write") | {"Idempotency-Key": "operator"}
        response = client.request(method, BASE + path, headers=headers, json=payload)
        assert response.status_code == 403, response.text

    def test_loss_closes_without_positions(
        self,
        client: TestClient,
        lot_url: str,
        auth_headers: dict[str, str],
        confirmed_loss: dict,
    ) -> None:
        response = client.post(
            f"{lot_url}/close",
            headers=auth_headers | {"Idempotency-Key": "close"},
            json=_close_payload(client, lot_url, auth_headers),
        )
        assert response.status_code == 200, response.text
        readback = client.get(lot_url, headers=auth_headers).json()
        assert readback == response.json()
        assert readback["state"] == "closed"
        assert readback["accepted_units"] == confirmed_loss["accepted_units"] == 0
        receipt = readback["receipt"]
        assert receipt["total"] == "0.800000"
        assert receipt["attempts"][0]["breakdown"]["material"] == "0.300000"
        assert receipt["attempts"][0]["breakdown"]["machine"] == "0.500000"
        assert receipt["loss"]
        assert receipt["cost_per_unit"] is None
        assert receipt["positions"] == []

    def test_close_replays_original_receipt(
        self,
        client: TestClient,
        lot_url: str,
        auth_headers: dict[str, str],
        confirmed_loss: dict,
    ) -> None:
        payload = _close_payload(client, lot_url, auth_headers)
        headers = auth_headers | {"Idempotency-Key": "close"}
        first = client.post(f"{lot_url}/close", headers=headers, json=payload)
        assert first.status_code == 200, first.text
        replayed = client.post(f"{lot_url}/close", headers=headers, json=payload)
        assert replayed.status_code == 200
        assert replayed.json() == first.json()
        assert replayed.json()["version"] == confirmed_loss["version"] + 1
        assert len(replayed.json()["receipt"]["attempts"]) == 1

    @pytest.mark.parametrize(
        ("change", "detail"),
        [
            ({"version": 1}, "cost_lot_version_conflict"),
            ({"preview_hash": "0" * 64}, "cost_lot_preview_changed"),
        ],
    )
    def test_stale_close_is_refused(
        self,
        client: TestClient,
        lot_url: str,
        auth_headers: dict[str, str],
        confirmed_loss: dict,
        change: dict,
        detail: str,
    ) -> None:
        payload = _close_payload(client, lot_url, auth_headers)
        response = client.post(
            f"{lot_url}/close",
            headers=auth_headers | {"Idempotency-Key": "close"},
            json=payload | change,
        )
        assert response.status_code == 409
        assert response.json()["detail"] == detail
        assert client.get(lot_url, headers=auth_headers).json() == confirmed_loss

    def test_quantity_conflict_preserves_draft(
        self,
        client: TestClient,
        lot_url: str,
        auth_headers: dict[str, str],
    ) -> None:
        payload = output_request(client, lot_url, auth_headers)
        response = client.post(
            f"{lot_url}/confirm-output",
            headers=auth_headers | {"Idempotency-Key": "output"},
            json=payload | {"accepted_units": 1},
        )
        assert response.status_code == 422
        current = client.get(lot_url, headers=auth_headers).json()
        assert current["version"] == payload["version"]
        assert current["confirmation"] is None

    def test_pagination_preserves_unique_order(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        ids = []
        for key in ["a", "b"]:
            response = client.post(
                BASE,
                headers=auth_headers | {"Idempotency-Key": key},
                json={
                    "reference": "Same name",
                    "currency": "EUR",
                    "attempt_ids": [],
                },
            )
            assert response.status_code == 201
            ids.append(response.json()["id"])
        page = client.get(BASE, headers=auth_headers, params={"limit": 1}).json()
        assert [row["id"] for row in page["items"]] == ids[:1]
        assert page["next_cursor"] == ids[0]
        page = client.get(
            BASE,
            headers=auth_headers,
            params={"limit": 1, "cursor": page["next_cursor"]},
        ).json()
        assert [row["id"] for row in page["items"]] == ids[1:]
        assert page["next_cursor"] is None

    def test_patch_changes_draft_version(
        self, client: TestClient, lot_url: str, auth_headers: dict[str, str]
    ) -> None:
        response = client.patch(
            lot_url,
            headers=auth_headers | {"Idempotency-Key": "edit"},
            json={
                "version": 1,
                "reference": "Renamed",
            },
        )
        assert response.status_code == 200
        updated = client.get(lot_url, headers=auth_headers).json()
        assert updated["version"] == 2
        assert updated["reference"] == "Renamed"

    def test_preview_preserves_persisted_draft(
        self,
        client: TestClient,
        lot_url: str,
        auth_headers: dict[str, str],
    ) -> None:
        initial = client.get(lot_url, headers=auth_headers).json()
        first = client.post(f"{lot_url}/preview", headers=auth_headers)
        again = client.post(f"{lot_url}/preview", headers=auth_headers)
        assert first.status_code == again.status_code == 200
        assert first.json()["preview_hash"] == again.json()["preview_hash"]
        assert client.get(lot_url, headers=auth_headers).json() == initial

    def test_key_conflicts_when_expense_amount_changes(
        self,
        client: TestClient,
        lot_url: str,
        auth_headers: dict[str, str],
    ) -> None:
        route_headers = auth_headers | {"Idempotency-Key": "expense-edit"}
        line = {
            "kind": "fixed",
            "category": "consumable",
            "label": "Adhesive",
            "amount": "0.20",
        }
        original = client.patch(
            lot_url,
            headers=route_headers,
            json={"version": 1, "lot_lines": [line]},
        )
        assert original.status_code == 200, original.text
        conflict = client.patch(
            lot_url,
            headers=route_headers,
            json={"version": 1, "lot_lines": [line | {"amount": "0.40"}]},
        )
        assert conflict.status_code == 409
        assert conflict.json()["detail"] == "cost_lot_idempotency_conflict"
        assert client.get(lot_url, headers=auth_headers).json() == original.json()

    def test_candidates_keep_current_draft_only(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        lot_url: str,
        db_session: Session,
    ) -> None:
        current = client.get(lot_url, headers=auth_headers).json()
        other = recorded_attempt(db_session)
        other.remote_filename = "second%_job.gcode"
        db_session.commit()
        url = f"{BASE}/candidates"
        response = client.get(url, headers=auth_headers)
        assert response.status_code == 200
        assert [row["id"] for row in response.json()["items"]] == [other.id]
        first = client.get(
            url, params={"lot_id": current["id"], "limit": 1}, headers=auth_headers
        ).json()
        assert first["next_cursor"] == other.id
        second = client.get(
            url,
            params={"lot_id": current["id"], "cursor": other.id},
            headers=auth_headers,
        ).json()
        assert [row["id"] for row in second["items"]] == current["attempt_ids"]
        filtered = client.get(
            url, params={"lot_id": current["id"], "q": "%_"}, headers=auth_headers
        ).json()
        assert [row["id"] for row in filtered["items"]] == [other.id]

    @pytest.mark.parametrize(
        ("error", "unknown"), [("print_end_unexplained", True), ("Nozzle clog", False)]
    )
    def test_candidates_tell_an_unexplained_end_from_a_failure(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        error: str,
        unknown: bool,
    ) -> None:
        recorded_attempt(db_session, failed=True).error = error
        db_session.commit()

        [row] = client.get(f"{BASE}/candidates", headers=auth_headers).json()["items"]

        assert row["outcome_unknown"] is unknown

    def test_candidates_search_file_names_outside_ascii(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        found = recorded_attempt(db_session)
        found.remote_filename = "Шестерня.gcode"
        other = recorded_attempt(db_session)
        other.remote_filename = "Крышка.gcode"
        db_session.commit()

        response = client.get(
            f"{BASE}/candidates", params={"q": "шестерня"}, headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert [row["id"] for row in response.json()["items"]] == [found.id]
