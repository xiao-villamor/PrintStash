"""GET /api/v1/fleet/spool-levels: loaded-spool amounts for the caller's printers.

The Spoolman inventory is administrator-only. This route lets anyone who can
see a printer see how full its recorded spools are, and nothing else: no other
spool, no printer outside the caller's grants, and no level for a recorded
number whose filament no longer matches the current inventory.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.db.models import PrinterRole
from app.modules.printing import spool_levels, spoolman
from tests.factories import (
    build_material_slot,
    build_printer,
    build_system_config,
    grant_printer_role,
)
from tests.factories.protocols import HeadersFor, MakeUser

INVENTORY = [
    {"id": 1, "remaining_weight": 812.0, "used_weight": 188.0, "filament": {"id": 10}},
    {"id": 2, "remaining_weight": 120.0, "used_weight": 880.0, "filament": {"id": 20}},
    {"id": 3, "remaining_weight": 999.0, "used_weight": 1.0, "filament": {"id": 30}},
]


@pytest.fixture(autouse=True)
def fresh_cache() -> Iterator[None]:
    spool_levels.reset_cache()
    yield
    spool_levels.reset_cache()


@pytest.fixture
def inventory_reads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []

    async def list_spools(self: Any, *, include_archived: bool = False) -> list[dict]:
        calls.append(1)
        return INVENTORY

    monkeypatch.setattr(spoolman.SpoolmanClient, "list_spools", list_spools)
    return calls


def _connect(session: Session) -> None:
    build_system_config(
        session, spoolman_enabled=True, spoolman_base_url="http://spoolman.test"
    )


class TestFleetSpoolLevels:
    def test_a_viewer_reads_the_level_of_each_spool_loaded_in_a_granted_printer(
        self,
        client: TestClient,
        db_session: Session,
        make_user: MakeUser,
        headers_for: HeadersFor,
        inventory_reads: list[int],
    ) -> None:
        _connect(db_session)
        viewer = make_user()
        printer = build_printer(db_session)
        grant_printer_role(db_session, viewer, printer, PrinterRole.VIEW)
        build_material_slot(
            db_session, printer, slot_key="tool0", spool_id=1, spool_filament_id=10
        )
        db_session.commit()

        response = client.get(
            "/api/v1/fleet/spool-levels", headers=headers_for(viewer, scope="read")
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["status"], body["levels"]) == (
            "available",
            [
                {
                    "printer_id": printer.id,
                    "slot_key": "tool0",
                    "spool_id": 1,
                    "remaining_weight": 812.0,
                    "used_weight": 188.0,
                }
            ],
        )
        assert body["read_at"] is not None

    def test_omits_printers_outside_the_callers_grants(
        self,
        client: TestClient,
        db_session: Session,
        make_user: MakeUser,
        headers_for: HeadersFor,
        inventory_reads: list[int],
    ) -> None:
        _connect(db_session)
        viewer = make_user()
        granted = build_printer(db_session, name="Granted")
        hidden = build_printer(db_session, name="Hidden")
        grant_printer_role(db_session, viewer, granted, PrinterRole.VIEW)
        build_material_slot(db_session, granted, spool_id=1, spool_filament_id=10)
        build_material_slot(db_session, hidden, spool_id=2, spool_filament_id=20)
        db_session.commit()

        body = client.get(
            "/api/v1/fleet/spool-levels", headers=headers_for(viewer, scope="read")
        ).json()

        assert [level["spool_id"] for level in body["levels"]] == [1]

    def test_withholds_a_level_whose_filament_differs_from_the_recorded_one(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        inventory_reads: list[int],
    ) -> None:
        _connect(db_session)
        printer = build_printer(db_session)
        # Same number, different filament: possibly another inventory's spool #2.
        build_material_slot(
            db_session, printer, slot_key="moved", spool_id=2, spool_filament_id=99
        )
        # No recorded filament: nothing to verify the number against.
        build_material_slot(db_session, printer, slot_key="bare", spool_id=3)
        db_session.commit()

        body = client.get("/api/v1/fleet/spool-levels", headers=auth_headers).json()

        assert (body["status"], body["levels"]) == ("available", [])

    def test_reports_not_configured_without_reading_spoolman(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        inventory_reads: list[int],
    ) -> None:
        printer = build_printer(db_session)
        build_material_slot(db_session, printer, spool_id=1, spool_filament_id=10)
        db_session.commit()

        body = client.get("/api/v1/fleet/spool-levels", headers=auth_headers).json()

        assert (body["status"], body["levels"], inventory_reads) == (
            "not_configured",
            [],
            [],
        )

    def test_reports_unavailable_when_spoolman_fails(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _connect(db_session)
        printer = build_printer(db_session)
        build_material_slot(db_session, printer, spool_id=1, spool_filament_id=10)
        db_session.commit()

        async def failing(self: Any, *, include_archived: bool = False) -> list[dict]:
            raise spoolman.SpoolmanError(
                "down", code=spoolman.SpoolmanFailure.UNREACHABLE
            )

        monkeypatch.setattr(spoolman.SpoolmanClient, "list_spools", failing)

        body = client.get("/api/v1/fleet/spool-levels", headers=auth_headers).json()

        assert (body["status"], body["levels"]) == ("unavailable", [])

    def test_reuses_one_inventory_read_within_a_minute(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        inventory_reads: list[int],
    ) -> None:
        _connect(db_session)
        printer = build_printer(db_session)
        build_material_slot(db_session, printer, spool_id=1, spool_filament_id=10)
        db_session.commit()

        for _ in range(3):
            client.get("/api/v1/fleet/spool-levels", headers=auth_headers)

        assert len(inventory_reads) == 1

    def test_requires_authentication(self, client: TestClient) -> None:
        assert client.get("/api/v1/fleet/spool-levels").status_code == 401
