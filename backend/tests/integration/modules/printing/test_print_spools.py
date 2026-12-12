"""Each print attempt keeps the spools the operator planned for it.

A plan names one spool for the whole print or one per G-code tool. It is
recorded by every path that starts or logs an attempt, read back in a
Model's print history, and offered again when the attempt is repeated. The
attempt's single consumption spool, which cost and Spoolman write-back read,
follows the plan only when the plan names exactly one spool.
"""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.db.models import (
    CollectionRole,
    File,
    FileType,
    Model,
    Printer,
    PrinterRole,
    PrintJob,
    PrintJobSpool,
    PrintJobState,
    PrintSpoolRole,
)
from app.modules.administration import runtime_config
from app.modules.printing import print_spools, spoolman_editing
from tests.factories import (
    build_collection,
    build_material_requirement,
    build_print_job,
    build_printer,
    build_user,
    grant_collection_role,
    grant_printer_role,
)
from tests.factories.protocols import HeadersFor

RED = {"spool_id": 12, "spool_name": "PLA Red", "spool_filament_id": 4}
BLUE = {"spool_id": 15, "spool_name": "PLA Blue", "spool_filament_id": 5}


@pytest.fixture
def model(make_model) -> Model:
    return make_model("Two-colour sign")


@pytest.fixture
def two_tool_gcode(db_session: Session, make_file, model: Model) -> File:
    row = make_file(model, filename="sign.gcode", file_type=FileType.GCODE)
    build_material_requirement(db_session, row, tool_index=0, color_hex="#FF0000")
    build_material_requirement(db_session, row, tool_index=1, color_hex="#0000FF")
    return row


@pytest.fixture
def printer(db_session: Session) -> Printer:
    return build_printer(db_session, name="Voron", moonraker_url="http://10.0.0.1:7125")


def _log(client: TestClient, headers, model: Model, file: File, **body):
    return client.post(
        f"/api/v1/models/{model.id}/print-jobs",
        headers=headers,
        json={"file_id": file.id, "printer_name": "Garage Prusa", **body},
    )


def _history(client: TestClient, headers, model: Model) -> list[dict]:
    response = client.get(f"/api/v1/models/{model.id}/print-jobs", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _planned(tool_index: int | None, spool: dict) -> dict:
    return {"tool_index": tool_index, **spool}


class TestRecordedPlan:
    def test_reads_a_per_tool_plan_in_tool_order(
        self, client, auth_headers, model, two_tool_gcode
    ):
        _log(
            client,
            auth_headers,
            model,
            two_tool_gcode,
            spool_plan=[_planned(1, BLUE), _planned(0, RED)],
        )

        listed = _history(client, auth_headers, model)[0]

        assert listed["planned_spools"] == [_planned(0, RED), _planned(1, BLUE)]
        assert listed["reported_spools"] == []

    def test_records_a_legacy_spool_as_a_whole_print_plan(
        self, client, auth_headers, model, two_tool_gcode
    ):
        created = _log(client, auth_headers, model, two_tool_gcode, **RED).json()

        assert created["planned_spools"] == [_planned(None, RED)]
        assert created["spool_id"] == RED["spool_id"]

    def test_says_an_attempt_without_a_plan_has_none(
        self, client, auth_headers, model, two_tool_gcode
    ):
        created = _log(client, auth_headers, model, two_tool_gcode).json()

        assert created["planned_spools"] == []
        assert created["spool_id"] is None

    def test_keeps_each_attempt_of_one_revision_apart(
        self, client, auth_headers, model, two_tool_gcode
    ):
        _log(client, auth_headers, model, two_tool_gcode, spool_plan=[_planned(0, RED)])
        _log(
            client, auth_headers, model, two_tool_gcode, spool_plan=[_planned(0, BLUE)]
        )

        plans = [job["planned_spools"] for job in _history(client, auth_headers, model)]

        assert sorted(plans, key=lambda plan: plan[0]["spool_id"]) == [
            [_planned(0, RED)],
            [_planned(0, BLUE)],
        ]


class TestConsumptionSpool:
    def test_follows_a_plan_that_names_one_spool(
        self, client, auth_headers, model, two_tool_gcode
    ):
        # Two filaments mapped to one loaded spool consume from that spool.
        created = _log(
            client,
            auth_headers,
            model,
            two_tool_gcode,
            spool_plan=[_planned(0, RED), _planned(1, RED)],
        ).json()

        assert (created["spool_id"], created["spool_name"]) == (12, "PLA Red")

    def test_stays_empty_for_a_plan_of_several_spools(
        self, client, auth_headers, model, two_tool_gcode
    ):
        created = _log(
            client,
            auth_headers,
            model,
            two_tool_gcode,
            spool_plan=[_planned(0, RED), _planned(1, BLUE)],
        ).json()

        assert created["spool_id"] is None


class TestPlanValidation:
    @pytest.mark.parametrize(
        ("plan", "code"),
        [
            pytest.param(
                [_planned(0, RED), _planned(0, BLUE)],
                "spool_plan_duplicate_tool",
                id="duplicate-tool",
            ),
            pytest.param([_planned(2, RED)], "spool_plan_unknown_tool", id="unknown"),
            pytest.param(
                [_planned(None, RED), _planned(0, BLUE)],
                "spool_plan_mixes_whole_print_and_tools",
                id="whole-print-with-tools",
            ),
        ],
    )
    def test_refuses_a_plan_that_does_not_fit_the_revision(
        self, client, db_session, auth_headers, model, two_tool_gcode, plan, code
    ):
        response = _log(client, auth_headers, model, two_tool_gcode, spool_plan=plan)

        assert response.status_code == 422, response.text
        assert response.json()["detail"] == code
        assert db_session.exec(select(PrintJob)).all() == []

    def test_refuses_both_plan_forms_at_once(
        self, client, auth_headers, model, two_tool_gcode
    ):
        response = _log(
            client,
            auth_headers,
            model,
            two_tool_gcode,
            spool_plan=[_planned(0, RED)],
            **BLUE,
        )

        assert response.status_code == 422
        assert "spool_plan_conflicts_with_spool_id" in response.text

    @pytest.mark.parametrize(
        "entry",
        [
            pytest.param({**RED, "spool_id": 0}, id="spool-id-zero"),
            pytest.param({**RED, "tool_index": -1}, id="negative-tool"),
            pytest.param({**RED, "spool_name": "x" * 257}, id="label-too-long"),
        ],
    )
    def test_refuses_an_invalid_planned_spool(
        self, client, auth_headers, model, two_tool_gcode, entry
    ):
        response = _log(client, auth_headers, model, two_tool_gcode, spool_plan=[entry])

        assert response.status_code == 422

    def test_refuses_a_plan_beyond_the_spool_bound(
        self, client, auth_headers, model, two_tool_gcode
    ):
        plan = [_planned(index, RED) for index in range(65)]

        response = _log(client, auth_headers, model, two_tool_gcode, spool_plan=plan)

        assert response.status_code == 422


@pytest.fixture
def selection_target(db_session: Session) -> str:
    runtime_config.set_spoolman_config(
        db_session, base_url="http://fixture-spoolman.invalid"
    )
    runtime_config.set_spoolman_enabled(db_session, True)
    edit, config = spoolman_editing.read(db_session)
    target = spoolman_editing.inventory_target(edit, config)
    assert target is not None
    return target


@pytest.fixture
def local_spool_inventory(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.printing.spoolman import SpoolmanClient

    async def list_spools(_client: SpoolmanClient, *, include_archived: bool = False):
        return [
            {
                "id": spool["spool_id"],
                "name": spool["spool_name"],
                "remaining_weight": 100,
                "filament": {
                    "id": spool["spool_filament_id"],
                    "material": "PLA",
                    "color_hex": color,
                },
            }
            for spool, color in ((RED, "#FF0000"), (BLUE, "#0000FF"))
        ]

    monkeypatch.setattr(SpoolmanClient, "list_spools", list_spools)


class TestQueuedPlan:
    def test_records_the_plan_of_a_queued_attempt(
        self, client, auth_headers, two_tool_gcode, printer
    ):
        response = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={
                "file_id": two_tool_gcode.id,
                "printer_id": printer.id,
                "compatibility_policy": "allow_mismatch",
                "spool_plan": [_planned(0, RED), _planned(1, BLUE)],
            },
        )
        assert response.status_code == 201, response.text

        spools = client.get(
            f"/api/v1/fleet/queue/{response.json()['id']}/spools",
            headers=auth_headers,
        )

        assert spools.json() == {
            "planned": [_planned(0, RED), _planned(1, BLUE)],
            "reported": [],
        }

    @pytest.mark.usefixtures("local_spool_inventory")
    def test_admin_queue_retains_verified_inventory_provenance(
        self,
        client,
        auth_headers,
        two_tool_gcode,
        printer,
        selection_target,
    ):
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={
                "file_id": two_tool_gcode.id,
                "printer_id": printer.id,
                "spool_plan": [_planned(0, RED), _planned(1, RED)],
                "spool_selection_target": selection_target,
            },
        )

        assert queued.status_code == 201, queued.text
        plan = client.get(
            f"/api/v1/fleet/queue/{queued.json()['id']}/spools", headers=auth_headers
        )
        assert plan.json()["selection_target"] == selection_target

    @pytest.mark.usefixtures("local_spool_inventory")
    def test_distinct_spool_queue_retains_verified_inventory_provenance(
        self,
        client,
        auth_headers,
        two_tool_gcode,
        printer,
        selection_target,
    ):
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={
                "file_id": two_tool_gcode.id,
                "printer_id": printer.id,
                "spool_plan": [_planned(0, RED), _planned(1, BLUE)],
                "spool_selection_target": selection_target,
            },
        )

        assert queued.status_code == 201, queued.text
        assert queued.json()["spool_id"] is None
        plan = client.get(
            f"/api/v1/fleet/queue/{queued.json()['id']}/spools", headers=auth_headers
        )
        assert plan.json()["selection_target"] == selection_target

    def test_distinct_spool_queue_rejects_a_stale_target(
        self,
        client,
        db_session,
        auth_headers,
        two_tool_gcode,
        printer,
        selection_target,
    ):
        runtime_config.set_spoolman_config(
            db_session, base_url="http://new-target.invalid"
        )

        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={
                "file_id": two_tool_gcode.id,
                "printer_id": printer.id,
                "spool_plan": [_planned(0, RED), _planned(1, BLUE)],
                "spool_selection_target": selection_target,
            },
        )

        assert queued.status_code == 412, queued.text
        assert queued.json()["detail"] == "spool_selection_target_changed"
        assert db_session.exec(select(PrintJob)).all() == []

    def test_operator_cannot_admit_verified_inventory_plan(
        self,
        client,
        db_session,
        headers_for,
        model,
        two_tool_gcode,
        printer,
        selection_target,
    ):
        operator = build_user(db_session, username="print-operator")
        collection = build_collection(db_session, "Scoped print artifacts")
        model.collection_id = collection.id
        db_session.commit()
        grant_collection_role(db_session, operator, collection, CollectionRole.EDIT)
        grant_printer_role(db_session, operator, printer, PrinterRole.PRINT)

        queued = client.post(
            "/api/v1/fleet/queue",
            headers=headers_for(operator),
            json={
                "file_id": two_tool_gcode.id,
                "printer_id": printer.id,
                "strategy": "manual",
                "spool_id": RED["spool_id"],
                "spool_selection_target": selection_target,
            },
        )

        assert queued.status_code == 403, queued.text
        assert queued.json()["detail"] == "spoolman_permission_denied"
        assert db_session.exec(select(PrintJob)).all() == []

    @pytest.mark.usefixtures("local_spool_inventory")
    def test_batch_keeps_the_verified_target_for_every_copy(
        self,
        client,
        db_session,
        auth_headers,
        two_tool_gcode,
        printer,
        selection_target,
    ):
        response = client.post(
            "/api/v1/fleet/batches",
            headers=auth_headers,
            json={
                "file_id": two_tool_gcode.id,
                "printer_id": printer.id,
                "strategy": "manual",
                "quantity": 2,
                "spool_id": RED["spool_id"],
                "spool_selection_target": selection_target,
            },
        )

        assert response.status_code == 201, response.text
        jobs = db_session.exec(
            select(PrintJob).where(PrintJob.batch_id == response.json()["id"])
        ).all()
        assert len(jobs) == 2
        assert all(job.spool_selection_target == selection_target for job in jobs)

    def test_refuses_a_queued_plan_for_an_unknown_tool(
        self, client, db_session, auth_headers, two_tool_gcode, printer
    ):
        response = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={
                "file_id": two_tool_gcode.id,
                "printer_id": printer.id,
                "spool_plan": [_planned(3, RED)],
            },
        )

        assert response.status_code == 422
        assert response.json()["detail"] == "spool_plan_unknown_tool"
        assert db_session.exec(select(PrintJob)).all() == []

    def test_records_a_batch_spool_as_each_copy_plan(
        self, client, db_session, auth_headers, two_tool_gcode, printer
    ):
        response = client.post(
            "/api/v1/fleet/batches",
            headers=auth_headers,
            json={
                "file_id": two_tool_gcode.id,
                "quantity": 2,
                "strategy": "manual",
                "printer_id": printer.id,
                "compatibility_policy": "allow_mismatch",
                **RED,
            },
        )
        assert response.status_code == 201, response.text

        rows = db_session.exec(select(PrintJobSpool)).all()

        assert len(rows) == 2
        assert {(row.role, row.tool_index, row.spool_id) for row in rows} == {
            (PrintSpoolRole.PLANNED, None, 12)
        }


@contextmanager
def _uploads(tmp_path):
    """A vault that holds the G-code, and a printer that accepts uploads."""
    local = tmp_path / "sign.gcode"
    local.write_text("G28\n")

    class Vault:
        def exists(self, _path):
            return True

        @contextmanager
        def local_path(self, _path):
            yield local

    with (
        patch("app.api.v1.printers.get_backend", return_value=Vault()),
        patch(
            "app.modules.printing.moonraker.MoonrakerClient.upload_gcode",
            new_callable=AsyncMock,
            return_value={"result": "ok"},
        ) as upload,
    ):
        yield upload


class TestSentPlan:
    def test_records_the_plan_of_a_sent_attempt(
        self, client, auth_headers, two_tool_gcode, printer, tmp_path
    ):
        with _uploads(tmp_path):
            response = client.post(
                f"/api/v1/printers/{printer.id}/send",
                headers=auth_headers,
                json={
                    "file_id": two_tool_gcode.id,
                    "start_print": False,
                    "spool_plan": [_planned(1, BLUE), _planned(0, RED)],
                },
            )
        assert response.status_code == 200, response.text

        spools = client.get(
            f"/api/v1/fleet/queue/{response.json()['id']}/spools",
            headers=auth_headers,
        )

        assert spools.json() == {
            "planned": [_planned(0, RED), _planned(1, BLUE)],
            "reported": [],
        }

    def test_upload_only_preserves_the_verified_selection_for_later_start(
        self,
        client,
        auth_headers,
        two_tool_gcode,
        printer,
        tmp_path,
        selection_target,
    ):
        with _uploads(tmp_path):
            response = client.post(
                f"/api/v1/printers/{printer.id}/send",
                headers=auth_headers,
                json={
                    "file_id": two_tool_gcode.id,
                    "start_print": False,
                    "spool_plan": [_planned(0, RED), _planned(1, RED)],
                    "spool_selection_target": selection_target,
                },
            )

        assert response.status_code == 200, response.text
        plan = client.get(
            f"/api/v1/fleet/queue/{response.json()['id']}/spools", headers=auth_headers
        )
        assert plan.json()["selection_target"] == selection_target

    def test_refuses_a_sent_plan_before_uploading(
        self, client, db_session, auth_headers, two_tool_gcode, printer, tmp_path
    ):
        with _uploads(tmp_path) as upload:
            response = client.post(
                f"/api/v1/printers/{printer.id}/send",
                headers=auth_headers,
                json={
                    "file_id": two_tool_gcode.id,
                    "start_print": False,
                    "spool_plan": [_planned(4, RED)],
                },
            )

        assert response.status_code == 422
        assert response.json()["detail"] == "spool_plan_unknown_tool"
        upload.assert_not_awaited()
        assert db_session.exec(select(PrintJob)).all() == []


class TestAttemptSpoolsRead:
    def test_hides_an_attempt_on_a_printer_the_caller_cannot_view(
        self,
        client,
        db_session: Session,
        headers_for: HeadersFor,
        two_tool_gcode,
        printer,
    ):
        job = build_print_job(db_session, two_tool_gcode, printer=printer)
        outsider = build_user(db_session, username="outsider")

        response = client.get(
            f"/api/v1/fleet/queue/{job.id}/spools", headers=headers_for(outsider)
        )

        assert response.status_code == 403
        assert response.json()["detail"] == "printer_permission_denied"

    def test_reads_an_attempt_for_a_printer_viewer(
        self,
        client,
        db_session: Session,
        headers_for: HeadersFor,
        two_tool_gcode,
        printer,
    ):
        job = build_print_job(
            db_session, two_tool_gcode, printer=printer, state=PrintJobState.COMPLETED
        )
        viewer = build_user(db_session, username="viewer")
        grant_printer_role(db_session, viewer, printer, PrinterRole.VIEW)

        response = client.get(
            f"/api/v1/fleet/queue/{job.id}/spools", headers=headers_for(viewer)
        )

        assert response.status_code == 200, response.text
        assert response.json() == {"planned": [], "reported": []}

    def test_refuses_an_attempt_that_does_not_exist(self, client, auth_headers):
        response = client.get("/api/v1/fleet/queue/999999/spools", headers=auth_headers)

        assert response.status_code == 404

    @pytest.mark.parametrize("surface", ["activity", "queue"])
    def test_hides_unverified_metadata_from_legacy_spoolman_reports(
        self, client, db_session, auth_headers, model, two_tool_gcode, printer, surface
    ):
        job = build_print_job(
            db_session, two_tool_gcode, printer=printer, state=PrintJobState.COMPLETED
        )
        assert job.id is not None
        legacy = PrintJobSpool(
            print_job_id=job.id,
            role=PrintSpoolRole.REPORTED,
            provider="spoolman",
            **RED,
        )
        other = PrintJobSpool(
            print_job_id=job.id,
            role=PrintSpoolRole.REPORTED,
            provider="filaman",
            **BLUE,
        )
        db_session.add_all([legacy, other])
        db_session.commit()

        if surface == "activity":
            [entry] = _history(client, auth_headers, model)
            reported = entry["reported_spools"]
        else:
            response = client.get(
                f"/api/v1/fleet/queue/{job.id}/spools", headers=auth_headers
            )
            assert response.status_code == 200, response.text
            reported = response.json()["reported"]

        assert reported == [
            {"provider": "filaman", **BLUE},
            {
                "provider": "spoolman",
                "spool_id": RED["spool_id"],
                "spool_name": None,
                "spool_filament_id": None,
            },
        ]
        db_session.refresh(legacy)
        assert (legacy.spool_name, legacy.spool_filament_id) == (
            RED["spool_name"],
            RED["spool_filament_id"],
        )

    @pytest.mark.usefixtures("local_spool_inventory")
    def test_report_read_preserves_verified_plan_metadata(
        self,
        client,
        db_session,
        auth_headers,
        two_tool_gcode,
        printer,
        selection_target,
    ):
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={
                "file_id": two_tool_gcode.id,
                "printer_id": printer.id,
                "compatibility_policy": "allow_mismatch",
                "spool_plan": [_planned(0, BLUE)],
                "spool_selection_target": selection_target,
            },
        )
        assert queued.status_code == 201, queued.text
        job_id = queued.json()["id"]
        db_session.add(
            PrintJobSpool(
                print_job_id=job_id,
                role=PrintSpoolRole.REPORTED,
                provider="spoolman",
                spool_id=BLUE["spool_id"],
                spool_name=RED["spool_name"],
                spool_filament_id=RED["spool_filament_id"],
            )
        )
        db_session.commit()

        response = client.get(
            f"/api/v1/fleet/queue/{job_id}/spools", headers=auth_headers
        )

        assert response.status_code == 200, response.text
        assert response.json()["planned"] == [_planned(0, BLUE)]
        assert response.json()["selection_target"] == selection_target


class TestReportReconciliation:
    @pytest.mark.parametrize(
        ("provider", "expected_metadata"),
        [("spoolman", (None, None)), ("filaman", ("PLA Blue", 5))],
    )
    def test_reconciles_report_metadata_by_provider(
        self, db_session, two_tool_gcode, printer, provider, expected_metadata
    ):
        job = build_print_job(
            db_session, two_tool_gcode, printer=printer, state=PrintJobState.COMPLETED
        )
        assert job.id is not None
        job_id = job.id
        print_spools.stage_reports(
            db_session,
            {
                job_id: [
                    print_spools.ReportedSpool(
                        provider, print_spools.SpoolSnapshot(15, None, None)
                    )
                ]
            },
        )
        db_session.commit()

        print_spools.stage_reports(
            db_session,
            {
                job_id: [
                    print_spools.ReportedSpool(
                        provider, print_spools.SpoolSnapshot(**BLUE)
                    )
                ]
            },
        )
        db_session.commit()

        row = db_session.exec(
            select(PrintJobSpool).where(PrintJobSpool.print_job_id == job_id)
        ).one()
        assert (row.spool_name, row.spool_filament_id) == expected_metadata
