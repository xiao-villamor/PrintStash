"""Scheduled checks require a signed-in reader and an unambiguous UTC boundary."""

import pytest
from fastapi.testclient import TestClient

ALERTS = "/api/v1/fleet/print-alerts"


class TestPrintAlerts:
    def test_requires_a_session(self, client: TestClient) -> None:
        response = client.get(ALERTS, params={"after": "2026-01-02T03:04:05Z"})

        assert response.status_code == 401

    @pytest.mark.parametrize(
        "after", ["2026-01-02T03:04:05", "0001-01-01T00:00:00+01:00"]
    )
    def test_rejects_an_invalid_boundary(
        self, client: TestClient, auth_headers, after
    ) -> None:
        response = client.get(ALERTS, headers=auth_headers, params={"after": after})

        assert response.status_code == 422

    def test_accepts_an_offset(self, client: TestClient, auth_headers) -> None:
        response = client.get(
            ALERTS, headers=auth_headers, params={"after": "2026-01-02T03:04:05+05:30"}
        )

        assert response.status_code == 200
        assert response.json() == {"alerts": [], "has_more": False}
