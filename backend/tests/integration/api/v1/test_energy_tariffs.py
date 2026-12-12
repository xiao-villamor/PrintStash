"""Real authorization and persistence for printer tariff configuration."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.modules.identity.auth import create_access_token
from tests.factories.protocols import MakePrinter, MakeUser

NOW = datetime(2026, 1, 1, 12)
DAY = [{"start_minute": 0, "end_minute": 1440, "rate_per_kwh": "0.25"}]
CALENDAR = {
    "kind": "calendar",
    "previous_version": None,
    "currency": "EUR",
    "zone": "America/Los_Angeles",
    "weekdays": [DAY] * 7,
}


@pytest.fixture
def url(db_session: Session, make_printer: MakePrinter) -> str:
    printer = make_printer()
    db_session.commit()
    return f"/api/v1/printers/{printer.id}/energy-tariffs"


class TestEnergyTariffs:
    def test_explicit_deactivation_preserves_scheduled_revisions(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from app.modules.printing.energy import tariff_schedule

        now = NOW
        monkeypatch.setattr(tariff_schedule, "utcnow", lambda: now)
        assert client.get(url, headers=auth_headers).json() == {
            "latest_version": None,
            "current": None,
            "future": [],
            "has_more": False,
        }
        created = client.post(url, headers=auth_headers, json=CALENDAR)
        assert created.status_code == 201, created.text
        assert created.json()["version"] == 1
        future = (NOW + timedelta(days=1)).isoformat() + "Z"
        assert (
            client.post(
                url,
                headers=auth_headers,
                json=CALENDAR | {"previous_version": 1, "effective_at": future},
            ).status_code
            == 201
        )
        page = client.get(url, headers=auth_headers).json()
        assert page["latest_version"] == 2
        assert page["current"]["version"] == 1
        assert [row["version"] for row in page["future"]] == [2]
        assert client.post(url, headers=auth_headers, json=CALENDAR).status_code == 409
        assert (
            client.post(
                url,
                headers=auth_headers,
                json={"kind": "disabled", "previous_version": 2},
            ).status_code
            == 201
        )
        now += timedelta(days=2)
        result = client.get(url, headers=auth_headers).json()
        assert result["current"]["kind"] == "disabled"
        assert result["current"]["version"] == 3
        assert result["future"] == []

    @pytest.mark.parametrize(
        ("admin", "scope", "status"),
        [(False, "write", 403), (True, "read", 401)],
    )
    def test_mutations_require_administrative_write_scope(
        self,
        client: TestClient,
        db_session: Session,
        make_user: MakeUser,
        url: str,
        auth_headers: dict[str, str],
        admin: bool,
        scope: str,
        status: int,
    ) -> None:
        user = make_user(superuser=admin)
        db_session.commit()
        assert user.id is not None
        token = create_access_token(user.id, user.username, scope=scope)
        headers = {"Authorization": f"Bearer {token}"}
        assert client.get(url).status_code == 401
        assert client.post(url, json=CALENDAR).status_code == 401
        assert client.get(url, headers=headers).status_code == (200 if admin else 403)
        assert client.post(url, headers=headers, json=CALENDAR).status_code == status
        assert client.get(url, headers=auth_headers).json()["latest_version"] is None

    @pytest.mark.parametrize(
        "change",
        [
            {"effective_at": "2025-12-31T12:00:00Z"},
            {"effective_at": "2026-01-02T12:00:00"},
            {"zone": "invalid/zone"},
            {
                "weekdays": [
                    [{"start_minute": 1, "end_minute": 1440, "rate_per_kwh": "0"}]
                ]
                * 7
            },
            {
                "weekdays": [
                    [{"start_minute": 0, "end_minute": 1440, "rate_per_kwh": 0.25}]
                ]
                * 7
            },
        ],
    )
    def test_rejects_backdating_or_invalid_schedule(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        url: str,
        monkeypatch: pytest.MonkeyPatch,
        change: dict,
    ) -> None:
        from app.modules.printing.energy import tariff_schedule

        monkeypatch.setattr(tariff_schedule, "utcnow", lambda: NOW)
        response = client.post(url, headers=auth_headers, json=CALENDAR | change)
        assert response.status_code == 422, response.text
        assert client.get(url, headers=auth_headers).json()["latest_version"] is None

    def test_paginated_future_revisions_apply_at_boundary(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from app.modules.printing.energy import tariff_schedule

        now = NOW
        monkeypatch.setattr(tariff_schedule, "utcnow", lambda: now)
        for version in (1, 2):
            effective = NOW + timedelta(days=version)
            response = client.post(
                url,
                headers=auth_headers,
                json=CALENDAR
                | {
                    "previous_version": version - 1 or None,
                    "effective_at": effective.isoformat() + "Z",
                },
            )
            assert response.status_code == 201, response.text
        page = client.get(url, headers=auth_headers, params={"limit": 1}).json()
        assert page["current"] is None
        assert page["has_more"]
        assert [row["version"] for row in page["future"]] == [1]
        page = client.get(url, headers=auth_headers, params={"after_version": 1}).json()
        assert not page["has_more"]
        assert [row["version"] for row in page["future"]] == [2]
        now += timedelta(days=1)
        page = client.get(url, headers=auth_headers).json()
        assert page["current"]["version"] == 1
        assert [row["version"] for row in page["future"]] == [2]

    def test_trashed_printer_does_not_admit_tariff_changes(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_printer: MakePrinter,
        db_session: Session,
    ) -> None:
        printer = make_printer(trashed=True)
        db_session.commit()
        url = f"/api/v1/printers/{printer.id}/energy-tariffs"
        assert client.get(url, headers=auth_headers).status_code == 404
        assert client.post(url, headers=auth_headers, json=CALENDAR).status_code == 404
