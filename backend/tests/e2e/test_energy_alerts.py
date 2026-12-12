"""The application exposes only redacted internal notices after a periodic pass."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.db.models.energy import (
    EnergyBinding,
    EnergyConnection,
    EnergyHealth,
    EnergyProvider,
)
from app.modules.printing.energy import alerts
from tests.factories import build_printer

START = datetime(2026, 1, 15, 12)


class TestEnergyAlerts:
    def test_admin_round_trip(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(alerts, "utcnow", lambda: START)
        printer = build_printer(db_session)
        connection = EnergyConnection(
            name="private-connection",
            provider=EnergyProvider.HOME_ASSISTANT,
            health=EnergyHealth.CONNECTED,
        )
        db_session.add(connection)
        db_session.flush()
        assert connection.id is not None
        db_session.add(
            EnergyBinding(
                connection_id=connection.id,
                connection_version=1,
                printer_id=printer.id,
                physical_id="private-outlet",
                energy_entity="sensor.private_counter",
                started_at=START,
            )
        )
        db_session.commit()
        path = f"/api/v1/printers/{printer.id}/energy-alerts"
        initial = client.get(path, headers=auth_headers)
        assert initial.status_code == 200, initial.text
        assert initial.json()["episodes"] == []
        settings = {"kind": "missing_data", "window_minutes": 5, "enabled": True}
        receipt = client.put(
            path,
            headers=auth_headers,
            json={"settings": settings, "previous_version": None},
        )
        assert receipt.status_code == 200, receipt.text
        alerts.evaluate(db_session, now=START + timedelta(minutes=5))
        db_session.commit()
        page = client.get(path, headers=auth_headers)
        assert page.status_code == 200
        assert page.json()["episodes"] == [
            {
                "kind": "missing_data",
                "opened_at": "2026-01-15T12:05:00Z",
                "recovered_at": None,
            }
        ]
        assert receipt.json() in page.json()["rules"]
        assert "private" not in page.text
