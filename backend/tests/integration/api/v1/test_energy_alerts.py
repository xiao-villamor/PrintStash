"""Administrative HTTP contract for the printer alert router."""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.modules.identity.auth import create_access_token
from tests.factories.protocols import MakePrinter, MakeUser

MISSING = {"kind": "missing_data", "enabled": True, "window_minutes": 5}
COST = {
    "kind": "cost_deviation",
    "enabled": True,
    "window_minutes": 15,
    "min_coverage_percent": 80,
    "threshold": 25,
    "references": [{"currency": "EUR", "amount_per_hour": "0.001"}],
}


@pytest.fixture
def url(db_session: Session, make_printer: MakePrinter) -> str:
    printer = make_printer()
    db_session.commit()
    return f"/api/v1/printers/{printer.id}/energy-alerts"


class TestEnergyAlerts:
    @pytest.mark.parametrize(
        ("admin", "scope", "read_status", "write_status"),
        [(None, None, 401, 401), (False, "write", 403, 403), (True, "read", 200, 401)],
    )
    def test_requires_admin(
        self,
        client: TestClient,
        url: str,
        db_session: Session,
        make_user: MakeUser,
        admin: bool | None,
        scope: str | None,
        read_status: int,
        write_status: int,
    ) -> None:
        headers = {}
        if admin is not None and scope is not None:
            user = make_user(superuser=admin)
            db_session.commit()
            assert user.id is not None
            headers = {
                "Authorization": f"Bearer {create_access_token(user.id, user.username, scope=scope)}"
            }
        assert client.get(url, headers=headers).status_code == read_status
        assert (
            client.put(
                url,
                headers=headers,
                json={"previous_version": None, "settings": MISSING},
            ).status_code
            == write_status
        )

    def test_stale_edit(
        self, client: TestClient, url: str, auth_headers: dict[str, str]
    ) -> None:
        create = {"previous_version": None, "settings": MISSING}
        response = client.put(url, headers=auth_headers, json=create)
        assert response.status_code == 200, response.text
        assert response.json() == {"version": 1, "settings": MISSING}
        stale = create | {"settings": MISSING | {"enabled": False}}
        response = client.put(url, headers=auth_headers, json=stale)
        assert response.status_code == 409
        updated = stale | {"previous_version": 1}
        response = client.put(url, headers=auth_headers, json=updated)
        assert response.status_code == 200, response.text
        page = client.get(url, headers=auth_headers).json()
        assert [rule for rule in page["rules"] if rule["version"] is not None] == [
            {"version": 2, "settings": updated["settings"]},
        ]

    @pytest.mark.parametrize(
        "change",
        [
            {"window_minutes": 4},
            {"window_minutes": 1441},
            {"threshold": 0},
            {"min_coverage_percent": 101},
            {"references": []},
            {"references": COST["references"] * 2},
            {"references": [{"currency": "eur", "amount_per_hour": "1"}]},
            {"references": [{"currency": "EUR", "amount_per_hour": "0"}]},
            {"references": [{"currency": "EUR", "amount_per_hour": "0.0000001"}]},
        ],
    )
    def test_validates_configuration(
        self, client: TestClient, url: str, auth_headers: dict[str, str], change: dict
    ) -> None:
        response = client.put(
            url,
            headers=auth_headers,
            json={"previous_version": None, "settings": COST | change},
        )
        assert response.status_code == 422, response.text
        assert all(
            rule["version"] is None
            for rule in client.get(url, headers=auth_headers).json()["rules"]
        )

    def test_hides_trashed_printer(
        self,
        client: TestClient,
        make_printer: MakePrinter,
        db_session: Session,
        auth_headers: dict[str, str],
    ) -> None:
        printer = make_printer(trashed=True)
        db_session.commit()
        url = f"/api/v1/printers/{printer.id}/energy-alerts"
        assert client.get(url, headers=auth_headers).status_code == 404
        assert (
            client.put(
                url,
                headers=auth_headers,
                json={"previous_version": None, "settings": MISSING},
            ).status_code
            == 404
        )
