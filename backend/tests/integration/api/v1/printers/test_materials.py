"""Read the provider and operator material state and save manual corrections.

The manual PUT supports full replacement for callers supplying the whole
inventory and versioned merge for callers editing selected feeds or tools.
A stale edit returns 409. Invalid write intent leaves the saved state intact.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    MaterialSource,
    Printer,
    PrinterPermission,
    PrinterProvider,
    PrinterRole,
    PrinterStatus,
)
from app.db.session import get_session_factory
from app.modules.administration import runtime_config
from app.modules.printing import (
    material_reports,
    materials,
    printer_hub,
    spoolman_editing,
)
from tests.factories import build_printer, build_printer_tool
from tests.integration.api.v1.printers._helpers import grant_printer, user_headers

TOOL = {"tool_key": "tool0", "label": "Tool 0", "nozzle_diameter_mm": 0.4}
LOADED_SLOT = {
    "slot_key": "feed",
    "label": "Feed",
    "tool_key": "tool0",
    "state": "loaded",
    "material_type": "PLA",
}


@pytest.fixture
def printer(db_session: Session) -> Printer:
    row = build_printer(
        db_session,
        name="API material",
        moonraker_url="http://api-material",
        status=PrinterStatus.READY,
    )
    return row


def _state(client: TestClient, printer: Printer, headers: dict[str, str]) -> dict:
    response = client.get(
        f"/api/v1/printers/{printer.id}/material-state", headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def inventory_target(db_session: Session) -> str:
    runtime_config.set_spoolman_config(db_session, base_url="http://first.invalid")
    runtime_config.set_spoolman_enabled(db_session, True)
    target = spoolman_editing.inventory_target(*spoolman_editing.read(db_session))
    assert target is not None
    return target


class TestGetPrinterMaterialState:
    def test_reports_the_printers_whole_material_inventory(
        self, client: TestClient, auth_headers, printer: Printer
    ) -> None:
        response = client.get(
            f"/api/v1/printers/{printer.id}/material-state", headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert "tools" in response.json()
        assert "slots" in response.json()

    def test_reports_a_printer_that_does_not_exist(
        self, client: TestClient, auth_headers
    ) -> None:
        response = client.get(
            "/api/v1/printers/999999/material-state", headers=auth_headers
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "printer_not_found"

    def test_reports_a_printer_that_was_deleted(
        self, client: TestClient, db_session: Session, auth_headers, printer: Printer
    ) -> None:
        printer.deleted_at = utcnow()
        db_session.add(printer)
        db_session.commit()

        response = client.get(
            f"/api/v1/printers/{printer.id}/material-state", headers=auth_headers
        )

        assert response.status_code == 404, response.text

    def test_reports_a_printer_the_service_cannot_find(
        self,
        client: TestClient,
        auth_headers,
        printer: Printer,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from app.api.v1 import printers as printers_api

        def gone(*_args: object, **_kwargs: object):
            raise printers_api.materials.MaterialStateError("printer_not_found")

        monkeypatch.setattr(printers_api.materials, "read_material_state", gone)

        response = client.get(
            f"/api/v1/printers/{printer.id}/material-state", headers=auth_headers
        )

        # The RBAC gate passes first, so this is the service's own refusal.
        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "printer_not_found"

    def test_rejects_a_caller_with_no_role_on_the_printer(
        self, client: TestClient, db_session: Session, printer: Printer
    ) -> None:
        headers = user_headers(db_session, "material-stranger")

        response = client.get(
            f"/api/v1/printers/{printer.id}/material-state", headers=headers
        )

        assert response.status_code == 403, response.text

    def test_rejects_an_unauthenticated_caller(
        self, client: TestClient, printer: Printer
    ) -> None:
        assert (
            client.get(f"/api/v1/printers/{printer.id}/material-state").status_code
            == 401
        )


class TestReplaceManualMaterialState:
    def test_selects_an_active_local_roll_by_current_identity(
        self, client: TestClient, auth_headers, printer: Printer, make_local_spool
    ) -> None:
        roll = make_local_spool("Copper")
        (choice,) = client.get("/api/v1/spoolman/spools", headers=auth_headers).json()
        slot = {
            **LOADED_SLOT,
            "spool_id": roll.id,
            "spool_name": "Stale",
            "spool_selection_target": choice["selection_target"],
        }
        url = f"/api/v1/printers/{printer.id}/material-state/manual"
        saved = client.put(
            url, headers=auth_headers, json={"tools": [TOOL], "slots": [slot]}
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["slots"][0]["spool_name"] == "Copper"
        slot["spool_id"] = 99999
        assert (
            client.put(
                url, headers=auth_headers, json={"tools": [TOOL], "slots": [slot]}
            ).status_code
            == 409
        )
        assert _state(client, printer, auth_headers)["slots"][0]["spool_id"] == roll.id

    @pytest.mark.parametrize(
        ("shift", "suffix"),
        [(timedelta(), ""), (timedelta(), "Z"), (timedelta(hours=2), "+02:00")],
        ids=["naive-utc", "utc", "offset"],
    )
    def test_accepts_returned_version_in_equivalent_timezones(
        self,
        client: TestClient,
        auth_headers,
        printer: Printer,
        shift: timedelta,
        suffix: str,
    ) -> None:
        initial = _state(client, printer, auth_headers)
        version = datetime.fromisoformat(initial["updated_at"]).replace(tzinfo=None)
        expected = (version + shift).isoformat() + suffix

        response = client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            headers=auth_headers,
            json={"mode": "merge", "tools": [TOOL], "expected_updated_at": expected},
        )

        assert response.status_code == 200, response.text
        assert response.json()["tools"][0]["label"] == TOOL["label"]

    @pytest.mark.parametrize(
        ("shift", "suffix"),
        [(timedelta(), "+02:00"), (timedelta(microseconds=1), "Z")],
        ids=["same-wall-time", "one-microsecond"],
    )
    def test_rejects_different_instant_without_writing(
        self,
        client: TestClient,
        auth_headers,
        printer: Printer,
        shift: timedelta,
        suffix: str,
    ) -> None:
        initial = _state(client, printer, auth_headers)
        version = datetime.fromisoformat(initial["updated_at"]).replace(tzinfo=None)
        expected = (version + shift).isoformat() + suffix

        response = client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            headers=auth_headers,
            json={"mode": "merge", "tools": [TOOL], "expected_updated_at": expected},
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "material_state_changed"
        assert _state(client, printer, auth_headers) == initial

    @pytest.mark.parametrize(
        "expected", ["0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00"]
    )
    def test_rejects_an_unrepresentable_version_without_writing(
        self,
        client: TestClient,
        auth_headers,
        printer: Printer,
        expected: str,
    ) -> None:
        initial = _state(client, printer, auth_headers)
        response = client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            headers=auth_headers,
            json={"mode": "merge", "tools": [TOOL], "expected_updated_at": expected},
        )

        assert response.status_code == 422, response.text
        assert _state(client, printer, auth_headers) == initial

    @pytest.mark.usefixtures("threaded_hub_db")
    @pytest.mark.parametrize("mode", ["merge", "replace"])
    def test_refuses_a_grant_revoked_after_route_preflight(
        self,
        client: TestClient,
        auth_headers,
        db_session: Session,
        printer: Printer,
        monkeypatch,
        mode: str,
    ) -> None:
        headers = user_headers(db_session, "revoked-material-operator")
        grant_printer(
            db_session, "revoked-material-operator", printer, PrinterRole.PRINT
        )
        permission = db_session.exec(
            select(PrinterPermission).where(PrinterPermission.printer_id == printer.id)
        ).one()
        initial = _state(client, printer, auth_headers)
        save = materials.replace_manual_state

        def revoke_then_save(session, printer_id, payload, actor):
            db_session.delete(permission)
            db_session.commit()
            try:
                return save(session, printer_id, payload, actor)
            finally:
                assert not session.in_transaction()

        monkeypatch.setattr(materials, "replace_manual_state", revoke_then_save)
        response = client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            headers=headers,
            json={
                "mode": mode,
                "expected_updated_at": initial["updated_at"]
                if mode == "merge"
                else None,
                "slots": [dict(LOADED_SLOT, tool_key=None)],
            },
        )
        assert (response.status_code, response.json()) == (
            403,
            {"detail": "printer_permission_denied"},
        )
        assert _state(client, printer, auth_headers) == initial

    def test_saves_only_the_nozzle_of_a_hidden_manual_tool(
        self, client: TestClient, auth_headers, db_session: Session, printer: Printer
    ) -> None:
        url = f"/api/v1/printers/{printer.id}/material-state/manual"
        client.put(
            url, headers=auth_headers, json={"tools": [dict(TOOL, label="Left nozzle")]}
        ).raise_for_status()
        build_printer_tool(
            db_session,
            printer,
            source=MaterialSource.MOONRAKER_SPOOLMAN,
            label="Provider tool",
        )
        initial = _state(client, printer, auth_headers)
        assert [row["label"] for row in initial["tools"]] == ["Provider tool"]
        response = client.put(
            url,
            headers=auth_headers,
            json={
                "mode": "merge",
                "expected_updated_at": initial["updated_at"],
                "tools": [{"tool_key": "tool0", "nozzle_diameter_mm": 0.6}],
            },
        )
        assert response.status_code == 200, response.text
        assert [row["label"] for row in response.json()["tools"]] == ["Provider tool"]

        printer.provider_material_sync_enabled = False
        db_session.commit()
        revealed = _state(client, printer, auth_headers)
        assert [
            (row["label"], row["nozzle_diameter_mm"])
            for row in revealed["tools"]
            if row["source"] == "manual"
        ] == [("Left nozzle", 0.6)]

    @pytest.mark.parametrize(
        ("existing", "merge", "entry", "expected"),
        [
            pytest.param(
                False,
                True,
                {"tool_key": "tool0", "nozzle_diameter_mm": 0.6},
                ("Tool 0", 0.6),
                id="create",
            ),
            pytest.param(
                True,
                True,
                dict(TOOL, label="Renamed", nozzle_diameter_mm=0.6),
                ("Renamed", 0.6),
                id="rename",
            ),
            pytest.param(
                True,
                True,
                {"tool_key": "tool0", "nozzle_diameter_mm": None},
                ("Original", None),
                id="clear-diameter",
            ),
            pytest.param(True, False, TOOL, ("Tool 0", 0.4), id="legacy-replace"),
        ],
    )
    def test_granted_operator_updates_the_primary_tool(
        self,
        client: TestClient,
        db_session: Session,
        printer: Printer,
        existing: bool,
        merge: bool,
        entry: dict,
        expected: tuple[str, float | None],
    ) -> None:
        headers = user_headers(db_session, "current-material-operator")
        grant_printer(
            db_session, "current-material-operator", printer, PrinterRole.PRINT
        )
        if existing:
            build_printer_tool(db_session, printer, label="Original")
        payload: dict = {"tools": [entry]}
        if merge:
            current = _state(client, printer, headers)
            payload.update(mode="merge", expected_updated_at=current["updated_at"])
        response = client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            headers=headers,
            json=payload,
        )
        saved = response.raise_for_status().json()
        assert _state(client, printer, headers) == saved
        tool = saved["tools"][0]
        assert (tool["label"], tool["nozzle_diameter_mm"]) == expected

    def test_accepts_manual_save_after_an_unchanged_heartbeat(
        self, client: TestClient, auth_headers, printer: Printer, monkeypatch
    ) -> None:
        url = f"/api/v1/printers/{printer.id}/material-state/manual"
        initial = (
            client.put(
                url,
                headers=auth_headers,
                json={"tools": [TOOL], "slots": [LOADED_SLOT]},
            )
            .raise_for_status()
            .json()
        )
        received = datetime.fromisoformat(initial["updated_at"]) + timedelta(seconds=30)
        monkeypatch.setattr(printer_hub, "utcnow", lambda: received)
        assert isinstance(client.app, FastAPI)
        client.app.state.printer_hub._mark_status_db(
            printer.id, PrinterStatus.READY, None
        )

        saved = client.put(
            url,
            headers=auth_headers,
            json={
                "expected_updated_at": initial["updated_at"],
                "tools": [TOOL],
                "slots": [
                    LOADED_SLOT,
                    {**LOADED_SLOT, "slot_key": "second", "material_type": "ABS"},
                ],
            },
        )

        assert saved.status_code == 200, saved.text
        state = _state(client, printer, auth_headers)
        by_key = {slot["slot_key"]: slot for slot in state["slots"]}
        assert by_key["feed"]["observed_at"] == initial["slots"][0]["observed_at"]
        assert by_key["second"]["material_type"] == "ABS"

    def test_rejects_a_manual_save_after_provider_material_changes(
        self, client: TestClient, auth_headers, db_session: Session, monkeypatch
    ) -> None:
        printer = build_printer(db_session, provider=PrinterProvider.BAMBU_LAN)
        url = f"/api/v1/printers/{printer.id}/material-state/manual"
        initial = (
            client.put(
                url,
                headers=auth_headers,
                json={"tools": [TOOL], "slots": [LOADED_SLOT]},
            )
            .raise_for_status()
            .json()
        )
        received = datetime.fromisoformat(initial["updated_at"]) + timedelta(seconds=30)
        monkeypatch.setattr(material_reports, "utcnow", lambda: received)
        assert printer.id is not None
        material_reports.record_material_report(
            get_session_factory(),
            printer.id,
            [{"slot_key": "tracked", "state": "loaded", "material_type": "PETG"}],
        )

        rejected = client.put(
            url,
            headers=auth_headers,
            json={
                "expected_updated_at": initial["updated_at"],
                "tools": [TOOL],
                "slots": [],
            },
        )

        assert (rejected.status_code, rejected.json()) == (
            409,
            {"detail": "material_state_changed"},
        )
        state = _state(client, printer, auth_headers)
        by_key = {slot["slot_key"]: slot for slot in state["slots"]}
        assert by_key["feed"] == initial["slots"][0]
        assert by_key["tracked"]["source"] == "bambu_ams"
        assert by_key["tracked"]["material_type"] == "PETG"

    def test_saves_a_current_tracked_selection(
        self,
        client: TestClient,
        auth_headers,
        printer: Printer,
        inventory_target,
        monkeypatch,
    ) -> None:
        before = datetime(2026, 1, 1, tzinfo=UTC)
        after = datetime(2026, 1, 2, tzinfo=UTC)
        url = f"/api/v1/printers/{printer.id}/material-state/manual"
        selected = {**LOADED_SLOT, "spool_id": 7, "spool_name": "Current spool"}
        history = {
            **LOADED_SLOT,
            "slot_key": "history",
            "spool_id": 8,
            "spool_name": "Earlier spool",
        }
        monkeypatch.setattr(materials, "utcnow", lambda: before)
        client.put(
            url,
            headers=auth_headers,
            json={"tools": [TOOL], "slots": [selected, history]},
        ).raise_for_status()
        monkeypatch.setattr(materials, "utcnow", lambda: after)

        updated = client.put(
            url,
            headers=auth_headers,
            json={
                "tools": [TOOL],
                "slots": [
                    {**selected, "spool_selection_target": inventory_target},
                    history,
                ],
            },
        )

        assert updated.status_code == 200, updated.text
        by_key = {slot["slot_key"]: slot for slot in updated.json()["slots"]}
        assert datetime.fromisoformat(by_key["feed"]["observed_at"]) == after
        assert datetime.fromisoformat(by_key["history"]["observed_at"]) == before
        assert by_key["history"]["spool_name"] == "Earlier spool"
        assert "spool_selection_target" not in by_key["feed"]

    @pytest.mark.parametrize("kind", ["missing-id", "mixed-targets"])
    def test_rejects_an_invalid_spool_proof(
        self, client: TestClient, auth_headers, printer: Printer, inventory_target, kind
    ) -> None:
        selected = {**LOADED_SLOT, "spool_selection_target": inventory_target}
        if kind == "missing-id":
            slots = [selected]
        else:
            slots = [
                {**selected, "spool_id": 7},
                {
                    **selected,
                    "slot_key": "second",
                    "spool_id": 8,
                    "spool_selection_target": f"spoolman-target-e{'a' * 32}-v1",
                },
            ]
        initial = _state(client, printer, auth_headers)
        response = client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            headers=auth_headers,
            json={"tools": [TOOL], "slots": slots},
        )

        assert (response.status_code, response.json()) == (
            422,
            {"detail": "spool_selection_unverified"},
        )
        assert _state(client, printer, auth_headers) == initial

    def test_rejects_a_spool_proof_without_current_authority(
        self,
        client: TestClient,
        db_session: Session,
        printer: Printer,
        inventory_target,
    ) -> None:
        headers = user_headers(db_session, "material-printer-operator")
        grant_printer(
            db_session, "material-printer-operator", printer, PrinterRole.PRINT
        )
        initial = _state(client, printer, headers)
        response = client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            headers=headers,
            json={
                "tools": [TOOL],
                "slots": [
                    {
                        **LOADED_SLOT,
                        "spool_id": 7,
                        "spool_selection_target": inventory_target,
                    }
                ],
            },
        )

        assert (response.status_code, response.json()) == (
            403,
            {"detail": "spool_selection_unverified"},
        )
        assert _state(client, printer, headers) == initial

    @pytest.mark.parametrize("change", ["url", "key", "disabled"])
    def test_rejects_a_stale_spool_target(
        self,
        client: TestClient,
        auth_headers,
        db_session: Session,
        printer: Printer,
        inventory_target,
        change,
    ) -> None:
        initial = _state(client, printer, auth_headers)
        if change == "url":
            runtime_config.set_spoolman_config(
                db_session, base_url="http://second.invalid"
            )
        elif change == "key":
            runtime_config.set_spoolman_config(db_session, api_key="replacement")
        else:
            runtime_config.set_spoolman_enabled(db_session, False)
        response = client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            headers=auth_headers,
            json={
                "tools": [TOOL],
                "slots": [
                    {
                        **LOADED_SLOT,
                        "spool_id": 7,
                        "spool_selection_target": inventory_target,
                    }
                ],
            },
        )

        assert (response.status_code, response.json()) == (
            412,
            {"detail": "spool_selection_target_changed"},
        )
        assert _state(client, printer, auth_headers) == initial

    def test_accepts_legacy_tracked_labels_without_proof(
        self, client: TestClient, db_session: Session, printer: Printer
    ) -> None:
        headers = user_headers(db_session, "legacy-material-operator")
        grant_printer(
            db_session, "legacy-material-operator", printer, PrinterRole.PRINT
        )
        response = client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            headers=headers,
            json={
                "tools": [TOOL],
                "slots": [{**LOADED_SLOT, "spool_id": 7, "spool_name": "Historical"}],
            },
        )

        assert response.status_code == 200, response.text
        [slot] = response.json()["slots"]
        assert (slot["spool_id"], slot["spool_name"]) == (7, "Historical")

    def test_records_what_the_operator_loaded(
        self, client: TestClient, auth_headers, printer: Printer
    ) -> None:
        state = _state(client, printer, auth_headers)

        response = client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            headers=auth_headers,
            json={
                "expected_updated_at": state["updated_at"],
                "tools": [TOOL],
                "slots": [LOADED_SLOT],
            },
        )

        assert response.status_code == 200, response.text
        assert [row["material_type"] for row in response.json()["slots"]] == ["PLA"]

    def test_replaces_the_operators_previous_answer_rather_than_merging(
        self, client: TestClient, auth_headers, printer: Printer
    ) -> None:
        state = _state(client, printer, auth_headers)
        client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            headers=auth_headers,
            json={
                "expected_updated_at": state["updated_at"],
                "tools": [TOOL],
                "slots": [LOADED_SLOT],
            },
        )

        response = client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            headers=auth_headers,
            json={"tools": [TOOL], "slots": []},
        )

        # A merge would leave a slot the operator meant to clear still claiming PLA.
        assert response.status_code == 200, response.text
        assert response.json()["slots"] == []

    def test_refuses_a_write_based_on_a_stale_read(
        self, client: TestClient, auth_headers, printer: Printer
    ) -> None:
        state = _state(client, printer, auth_headers)
        client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            headers=auth_headers,
            json={
                "expected_updated_at": state["updated_at"],
                "tools": [TOOL],
                "slots": [LOADED_SLOT],
            },
        )

        response = client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            headers=auth_headers,
            json={"expected_updated_at": state["updated_at"]},
        )

        # Clobbering somebody else's correction is how a machine prints into the
        # wrong filament.
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "material_state_changed"

    def test_refuses_two_slots_with_the_same_key(
        self, client: TestClient, auth_headers, printer: Printer
    ) -> None:
        response = client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            headers=auth_headers,
            json={
                "slots": [
                    {"slot_key": "same", "label": "One"},
                    {"slot_key": "same", "label": "Two"},
                ]
            },
        )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "material_slot_duplicate"

    def test_refuses_a_slot_pointing_at_a_tool_that_is_not_there(
        self, client: TestClient, auth_headers, printer: Printer
    ) -> None:
        response = client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            headers=auth_headers,
            json={
                "tools": [TOOL],
                "slots": [{"slot_key": "feed", "label": "Feed", "tool_key": "tool9"}],
            },
        )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "material_slot_tool_unknown"

    def test_refuses_a_loaded_slot_with_no_material(
        self, client: TestClient, auth_headers, printer: Printer
    ) -> None:
        response = client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            headers=auth_headers,
            json={
                "tools": [TOOL],
                "slots": [
                    {
                        "slot_key": "feed",
                        "label": "Feed",
                        "tool_key": "tool0",
                        "state": "loaded",
                    }
                ],
            },
        )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "loaded_material_type_required"

    def test_reports_a_printer_that_does_not_exist(
        self, client: TestClient, auth_headers
    ) -> None:
        response = client.put(
            "/api/v1/printers/999999/material-state/manual",
            headers=auth_headers,
            json={"tools": [], "slots": []},
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "printer_not_found"

    def test_rejects_a_caller_who_may_only_view_the_printer(
        self, client: TestClient, db_session: Session, printer: Printer
    ) -> None:
        headers = user_headers(db_session, "material-viewer")
        grant_printer(db_session, "material-viewer", printer, PrinterRole.VIEW)

        response = client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            headers=headers,
            json={"tools": [], "slots": []},
        )

        assert response.status_code == 403, response.text

    def test_rejects_an_unauthenticated_caller(
        self, client: TestClient, printer: Printer
    ) -> None:
        response = client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            json={"tools": [], "slots": []},
        )

        assert response.status_code == 401, response.text

    def test_reports_a_printer_the_service_cannot_find(
        self,
        client: TestClient,
        auth_headers,
        printer: Printer,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from app.api.v1 import printers as printers_api

        def gone(*_args: object, **_kwargs: object):
            raise printers_api.materials.MaterialStateError("printer_not_found")

        monkeypatch.setattr(printers_api.materials, "replace_manual_state", gone)

        response = client.put(
            f"/api/v1/printers/{printer.id}/material-state/manual",
            headers=auth_headers,
            json={"tools": [], "slots": []},
        )

        assert response.status_code == 404, response.text

    def test_merge_persists_one_feed_without_replacing_manual_state(
        self, client: TestClient, auth_headers, printer: Printer
    ) -> None:
        url = f"/api/v1/printers/{printer.id}/material-state/manual"
        seed = client.put(
            url, headers=auth_headers, json={"tools": [TOOL], "slots": [LOADED_SLOT]}
        )
        assert seed.status_code == 200, seed.text
        original = seed.json()
        saved = client.put(
            url,
            headers=auth_headers,
            json={
                "mode": "merge",
                "expected_updated_at": original["updated_at"],
                "tools": [],
                "slots": [
                    {**LOADED_SLOT, "slot_key": "new-feed", "material_type": "PETG"}
                ],
            },
        )
        persisted = _state(client, printer, auth_headers)
        assert persisted["tools"] == original["tools"]
        assert {
            row["slot_key"]: row["material_type"] for row in persisted["slots"]
        } == {
            LOADED_SLOT["slot_key"]: "PLA",
            "new-feed": "PETG",
        }
        assert saved.status_code == 200, saved.text
        assert saved.json() == persisted

    @pytest.mark.parametrize(
        ("changes", "status", "code"),
        [
            (
                {"expected_updated_at": None},
                400,
                "material_state_version_required",
            ),
            (
                {"expected_updated_at": "2000-01-01T00:00:00"},
                409,
                "material_state_changed",
            ),
            (
                {"mode": "replace", "removed_slot_keys": ["feed"]},
                400,
                "material_slot_removal_requires_merge",
            ),
            (
                {"removed_slot_keys": ["feed", " feed "]},
                400,
                "material_slot_duplicate",
            ),
            (
                {"removed_slot_keys": ["feed"], "slots": [LOADED_SLOT]},
                400,
                "material_slot_duplicate",
            ),
            (
                {"tools": [TOOL, {"tool_key": "tool0", "nozzle_diameter_mm": 0.6}]},
                400,
                "material_slot_duplicate",
            ),
            (
                {"slots": [{**LOADED_SLOT, "tool_key": "unknown"}]},
                400,
                "material_slot_tool_unknown",
            ),
        ],
    )
    def test_rejects_invalid_merge_without_altering_saved_state(
        self, client: TestClient, auth_headers, printer: Printer, changes, status, code
    ) -> None:
        url = f"/api/v1/printers/{printer.id}/material-state/manual"
        seed = client.put(
            url, headers=auth_headers, json={"tools": [TOOL], "slots": [LOADED_SLOT]}
        )
        assert seed.status_code == 200, seed.text
        original = seed.json()

        refused = client.put(
            url,
            headers=auth_headers,
            json={
                "mode": "merge",
                "expected_updated_at": original["updated_at"],
                **changes,
            },
        )

        assert refused.status_code == status, refused.text
        assert refused.json() == {"detail": code}
        assert _state(client, printer, auth_headers) == original
