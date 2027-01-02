"""Logging a print charges the chosen physical spool exactly once.

A rejected stock change must leave neither a partial history entry nor a
deduction. Failed prints can still use real filament.
"""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.db.models import FileType, PrintJob
from tests.factories import build_file, build_model, build_printer
from tests.factories.protocols import MakeLocalSpool


@pytest.fixture
def usage(
    client: TestClient,
    auth_headers,
    db_session: Session,
    make_local_spool: MakeLocalSpool,
):
    model = build_model(db_session)
    file = build_file(db_session, model, file_type=FileType.GCODE)
    printer = build_printer(db_session)
    spool = make_local_spool("Copper", remaining_g=100, specifications={"price": 20})
    roll = client.get("/api/v1/inventory", headers=auth_headers).json()["spools"][0]
    return f"/api/v1/models/{model.id}/print-jobs", {
        "file_id": file.id,
        "printer_id": printer.id,
        "local_usage": {
            "spool_id": spool.id,
            "revision": roll["revision"],
            "label_ref": roll["label_ref"],
            "grams": 12.345,
        },
    }


class TestLocalPrintUsage:
    @pytest.mark.parametrize("state", ["completed", "failed", "cancelled"])
    def test_charges_one_recorded_print(
        self, client: TestClient, auth_headers, db_session: Session, usage, state
    ):
        path, payload = usage
        payload["state"] = state
        saved = client.post(path, headers=auth_headers, json=payload)
        assert saved.status_code == 200, saved.text
        assert saved.json()["spool_name"] == "Copper"
        assert client.post(path, headers=auth_headers, json=payload).status_code == 409
        job = db_session.exec(select(PrintJob)).one()
        assert job.filament_used_g == 12.345
        assert job.spool_selection_target is not None
        assert job.spool_selection_target.startswith("local-target-e")
        assert job.cost == (0.2469 if state == "completed" else None)
        history = client.get(
            f"/api/v1/inventory/spools/{job.spool_id}/history", headers=auth_headers
        ).json()
        assert history[0]["reason"] == f"Print #{job.id}"
        assert history[0]["balance_g"] == 87.655
        assert len(history) == 2

    @pytest.mark.parametrize(
        ("change", "code"),
        [
            ({"grams": 101}, 422),
            ({"grams": 0}, 422),
            ({"label_ref": "f" * 32}, 409),
            ({"revision": 42}, 409),
        ],
    )
    def test_rejected_usage_leaves_no_print(
        self, client: TestClient, auth_headers, db_session: Session, usage, change, code
    ):
        path, payload = usage
        payload["local_usage"].update(change)
        assert client.post(path, headers=auth_headers, json=payload).status_code == code
        assert db_session.exec(select(PrintJob)).all() == []
        assert (
            client.get("/api/v1/inventory", headers=auth_headers).json()["spools"][0][
                "remaining_g"
            ]
            == 100
        )

    @pytest.mark.parametrize(
        "conflict", [{"state": "queued"}, {"spool_id": 7}, {"spool_plan": []}]
    )
    def test_local_usage_requires_one_finished_print(
        self, client: TestClient, auth_headers, usage, conflict
    ):
        path, payload = usage
        assert (
            client.post(path, headers=auth_headers, json=payload | conflict).status_code
            == 422
        )

    def test_archived_roll_cannot_be_charged(
        self, client: TestClient, auth_headers, usage
    ):
        path, payload = usage
        local = payload["local_usage"]
        archived = client.patch(
            f"/api/v1/inventory/spools/{local['spool_id']}",
            headers=auth_headers,
            json={"revision": local["revision"], "archived": True},
        )
        local["revision"] = archived.json()["revision"]
        assert client.post(path, headers=auth_headers, json=payload).status_code == 409
