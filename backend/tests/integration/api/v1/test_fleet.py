"""Sending a job to a farm of printers, and every reason a printer is skipped.

The fleet endpoints decide which physical machine a print goes to. Getting that
wrong wastes filament at best and starts a print on a machine somebody is
servicing at worst, so most of this file is about the states that make a printer
*ineligible* — drain mode, an active maintenance window, a material the loaded
spool cannot do, an operator gate that has not been released.

Two properties are asserted repeatedly because they are what make a scheduler
safe rather than merely correct:

**Dispatch happens once.** A job claimed by two workers is a job printed twice.
The claim is a conditional write, and the scheduler re-checks eligibility *after*
claiming — a printer put into drain between selection and dispatch must not
receive the job it was already chosen for.

**The scheduler does not block the event loop.** It runs inside the API process,
so a query budget and a threadpool boundary are part of its contract: a fleet
sweep that blocks stalls every request in flight, which looks like the whole
application hanging rather than like a slow scheduler.

Queue order is the third theme. `queue_position` is what the scheduler reads, and
reordering, priority lanes and deletion all have to leave a total order behind.
"""

from __future__ import annotations

import asyncio
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from printstash_core.printers import LastRun
from sqlalchemy import event
from sqlmodel import Session, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    Collection,
    CollectionRole,
    FeedHoldReason,
    File,
    FileRevisionStatus,
    FileType,
    JobKind,
    JobPriority,
    Metadata,
    Model,
    OperatorGateState,
    Printer,
    PrinterDispatchLease,
    PrinterPermission,
    PrinterRole,
    PrinterStatus,
    PrintJob,
    PrintJobState,
    PrintVerdict,
    RestoreHoldReason,
    RoutingStrategy,
    User,
)
from app.db.models.energy import Quantity
from app.modules.identity.auth import create_access_token
from app.modules.printing import (
    dispatch_leases,
    fleet,
    maintenance,
    printer_jobs,
)
from app.modules.printing.observations import LivePrintObservation
from app.modules.printing.printer_files import build_traceable_remote_filename
from app.modules.printing.printer_provider import PrinterProviderClient
from tests._statements import StatementLog
from tests.factories import (
    a_gcode_artifact,
    build_collection,
    build_design_version,
    build_filament_profile,
    build_file,
    build_material_requirement,
    build_material_slot,
    build_metadata,
    build_model,
    build_print_job,
    build_print_review,
    build_printer,
    build_printer_maintenance_log,
    build_printer_maintenance_window,
    build_printer_profile,
    build_printer_tool,
    build_user,
    grant_collection_role,
    grant_printer_role,
    printer_config,
)
from tests.factories.energy_meters import Meter
from tests.factories.printers import record_observation
from tests.factories.protocols import HeadersFor, MakePrinter, MakeUser
from tests.fakes.printer_hub import build_hub


def _provider_builder(provider: PrinterProviderClient):
    return lambda _printer: provider


def _unused_provider_builder(_printer: Printer) -> PrinterProviderClient:
    raise AssertionError("provider construction should not be reached")


class TestCreateQueueJobRouting:
    """Where a queued job lands when the caller does not name a printer."""

    def test_routes_a_job_with_no_named_printer_to_the_least_busy_one(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
    ) -> None:
        printer = build_printer(
            db_session,
            name="Farm A",
            moonraker_url="http://farm-a.local",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")

        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        )

        assert queued.status_code == 201, queued.text
        assert queued.json()["printer_id"] == printer.id
        assert queued.json()["routing_strategy"] == "least_busy"
        assert queued.json()["state"] == "queued"

    def test_shows_the_job_it_queued_in_the_queue(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
    ) -> None:
        build_printer(
            db_session,
            name="Farm A",
            moonraker_url="http://farm-a.local",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        ).json()

        response = client.get("/api/v1/fleet/queue", headers=auth_headers)

        # A job accepted with a 201 and then absent from the queue is the worst
        # of both: the operator believes it is scheduled and nothing will run it.
        assert response.status_code == 200, response.text
        assert [job["id"] for job in response.json()] == [queued["id"]]

    def test_reports_the_default_printer_with_its_drain_state(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
    ) -> None:
        # Built in this order because the *first* printer registered becomes the
        # fleet default, which is what this test asserts moves.
        first = build_printer(
            db_session,
            name="First",
            moonraker_url="http://first",
            status=PrinterStatus.READY,
        )
        second = build_printer(
            db_session,
            name="Second",
            moonraker_url="http://second",
            status=PrinterStatus.READY,
        )

        configured = client.patch(
            f"/api/v1/fleet/printers/{first.id}/routing",
            headers=auth_headers,
            json={"is_default": True, "drain_mode": True, "drain_reason": "Service"},
        )
        assert configured.status_code == 200
        assert configured.json()["is_default"] is True
        assert configured.json()["drain_mode"] is True

        client.patch(
            f"/api/v1/fleet/printers/{second.id}/routing",
            headers=auth_headers,
            json={"is_default": True},
        )
        printers = client.get("/api/v1/printers", headers=auth_headers).json()
        assert {row["id"] for row in printers if row["is_default"]} == {second.id}

        client.patch(
            f"/api/v1/fleet/printers/{second.id}/routing",
            headers=auth_headers,
            json={"drain_mode": True, "drain_reason": "Nozzle"},
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "default"},
        )
        assert queued.status_code == 201
        assert queued.json()["printer_id"] == second.id
        assert queued.json()["blocked_reason"] == "default_printer_unavailable"

    @pytest.mark.parametrize("strategy", ["manual", "default", "least_busy"])
    def test_names_the_error_that_keeps_a_job_waiting(
        self, client, auth_headers, db_session, make_printer, strategy
    ):
        printer = make_printer(status=PrinterStatus.ERROR, is_default=True)
        artifact = a_gcode_artifact(db_session, "Waits for a person")

        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={
                "file_id": artifact.id,
                "strategy": strategy,
                **({"printer_id": printer.id} if strategy == "manual" else {}),
            },
        )

        assert queued.status_code == 201
        assert queued.json()["blocked_reason"] == "printer_reports_error"

    @pytest.mark.parametrize(
        ("details", "other"),
        [
            pytest.param({"drain_mode": True}, None, id="also-drained"),
            pytest.param({}, PrinterStatus.PRINTING, id="another-printer-works"),
            pytest.param(
                {"last_error": "provider_config_invalid: no access code"},
                None,
                id="printstash-cannot-connect",
            ),
        ],
    )
    def test_an_error_is_not_named_when_it_is_not_what_blocks(
        self, client, auth_headers, db_session, make_printer, details, other
    ):
        make_printer(status=PrinterStatus.ERROR, **details)
        if other is not None:
            make_printer(status=other)
        artifact = a_gcode_artifact(db_session, "Waits for something else")

        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        )

        assert queued.json()["blocked_reason"] == "no_eligible_printer"

    def test_blocks_routing_onto_a_printer_inside_a_maintenance_window(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
    ) -> None:
        printer = build_printer(
            db_session,
            name="Maintained",
            moonraker_url="http://maintained",
            status=PrinterStatus.READY,
        )
        now = utcnow()

        window = client.post(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-windows",
            headers=auth_headers,
            json={
                "starts_at": (now - timedelta(minutes=5)).isoformat(),
                "ends_at": (now + timedelta(minutes=30)).isoformat(),
                "reason": "Nozzle replacement",
            },
        )
        assert window.status_code == 201

        artifact = a_gcode_artifact(db_session, "Queue cube")
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        )
        assert queued.status_code == 201
        assert queued.json()["printer_id"] is None
        assert queued.json()["blocked_reason"] == "no_eligible_printer"

        logged = client.post(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-log",
            headers=auth_headers,
            json={"category": "nozzle", "note": "Installed 0.4 mm hardened nozzle"},
        )
        assert logged.status_code == 201
        history = client.get(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-log",
            headers=auth_headers,
        )
        assert history.status_code == 200
        assert history.json()[0]["note"] == "Installed 0.4 mm hardened nozzle"
        log_id = history.json()[0]["id"]
        edited = client.patch(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-log/{log_id}",
            headers=auth_headers,
            json={"note": "Installed and calibrated 0.4 mm hardened nozzle"},
        )
        assert edited.status_code == 200
        assert "calibrated" in edited.json()["note"]
        assert (
            client.delete(
                f"/api/v1/fleet/printers/{printer.id}/maintenance-log/{log_id}",
                headers=auth_headers,
            ).status_code
            == 204
        )
        assert (
            client.delete(
                f"/api/v1/fleet/printers/{printer.id}/maintenance-windows/{window.json()['id']}",
                headers=auth_headers,
            ).status_code
            == 204
        )

    def test_absorbed_jobs_are_excluded_from_routing_counts(
        self, db_session: Session
    ) -> None:
        printer = build_printer(
            db_session,
            name="Count scope",
            moonraker_url="http://count-scope",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            remote_filename="absorbed.gcode",
            state=PrintJobState.PRINTING,
            source="external",
            dedupe_absorbed_at=utcnow(),
            dedupe_survivor_id=1,
        )

        from app.modules.printing.fleet import _active_counts, build_routing_snapshot

        assert build_routing_snapshot(db_session).active_counts == {}
        assert _active_counts(db_session) == {}

    def test_enqueue_404_for_missing_file(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        resp = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": 99999, "strategy": "least_busy"},
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "file_not_found"

    def test_enqueue_400_for_non_gcode_file(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        model = build_model(
            db_session, name="Not gcode", slug="not-gcode", hash="c" * 64
        )
        stl = build_file(
            db_session,
            model,
            path="queue/cube.stl",
            filename="cube.stl",
            file_type=FileType.STL,
            version=1,
            size_bytes=10,
            sha256="d" * 64,
        )

        resp = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": stl.id, "strategy": "least_busy"},
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "file_not_gcode"

    def test_enqueue_blocks_when_no_format_compatible_printer_exists(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        model = build_model(
            db_session, name="Binary gcode", slug="binary-gcode", hash="e" * 64
        )
        bgcode = build_file(
            db_session,
            model,
            path="queue/cube.bgcode",
            filename="cube.bgcode",
            file_type=FileType.GCODE,
            version=1,
            size_bytes=10,
            sha256="f" * 64,
        )
        build_printer(
            db_session,
            name="Text-only queue printer",
            moonraker_url="http://text-only",
            status=PrinterStatus.READY,
        )

        resp = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": bgcode.id, "strategy": "least_busy"},
        )
        assert resp.status_code == 201
        assert resp.json()["blocked_reason"] == "no_format_compatible_printer"


class TestListQueueJobs:
    """Reading and reordering the queue."""

    @pytest.mark.parametrize(
        ("evidence", "exact"),
        [
            ("project_archived", True),
            ("gcode_archived", True),
            ("legacy_archived", False),
        ],
    )
    def test_preserves_unassigned_job_evidence(
        self,
        client,
        auth_headers,
        make_print_job,
        make_file,
        make_model,
        evidence,
        exact,
    ):
        job = make_print_job(
            make_file(make_model()), source="external", artifact_evidence=evidence
        )
        response = client.get("/api/v1/fleet/queue", headers=auth_headers)
        assert response.status_code == 200
        [row] = response.json()
        assert row["id"] == job.id
        assert row["printer_id"] is None
        assert "stock_held" not in row
        assert row["artifact_evidence"] == evidence
        assert (row["reproducibility"]["level"] == "exact") is exact

    @pytest.mark.parametrize(
        ("role", "state", "asked"),
        [
            pytest.param(PrinterRole.PRINT, PrintJobState.COMPLETED, True, id="print"),
            pytest.param(PrinterRole.VIEW, PrintJobState.COMPLETED, False, id="view"),
            pytest.param(PrinterRole.PRINT, PrintJobState.FAILED, False, id="failed"),
        ],
    )
    def test_asks_how_a_print_came_out_only_who_may_answer(
        self,
        client: TestClient,
        db_session: Session,
        make_user: MakeUser,
        headers_for: HeadersFor,
        role: PrinterRole,
        state: PrintJobState,
        asked: bool,
    ) -> None:
        printer = _fleet_printer(db_session, "Reviewed")
        build_print_job(
            db_session,
            a_gcode_artifact(db_session, "Reviewed cube"),
            printer=printer,
            state=state,
            operator_gate_state=OperatorGateState.PENDING,
        )
        member = make_user()
        grant_printer_role(db_session, member, printer, role)

        [row] = client.get("/api/v1/fleet/queue", headers=headers_for(member)).json()

        assert row["can_review"] is asked

    def test_a_judged_print_keeps_its_verdict_after_the_bed_is_free(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        job = build_print_job(
            db_session,
            a_gcode_artifact(db_session, "Judged cube"),
            printer=_fleet_printer(db_session, "Judged"),
            state=PrintJobState.CANCELLED,
            started_at=utcnow(),
        )
        build_print_review(db_session, job, verdict=PrintVerdict.GOOD)

        [row] = client.get("/api/v1/fleet/queue", headers=auth_headers).json()

        assert row["state"] == "cancelled"
        assert row["review"]["verdict"] == "good"
        assert row["can_review"] is False

    def test_keeps_a_total_queue_order_through_a_reorder_then_a_delete(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
    ) -> None:
        build_printer(
            db_session,
            name="Queue",
            moonraker_url="http://queue",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        first = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        ).json()
        second = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        ).json()

        moved = client.patch(
            f"/api/v1/fleet/queue/{second['id']}",
            headers=auth_headers,
            json={"queue_position": 1},
        )
        assert moved.status_code == 200
        queue = client.get("/api/v1/fleet/queue", headers=auth_headers).json()
        assert [row["id"] for row in queue[:2]] == [second["id"], first["id"]]

        changed_lane = client.patch(
            f"/api/v1/fleet/queue/{first['id']}",
            headers=auth_headers,
            json={"priority": "rush"},
        )
        assert changed_lane.status_code == 200
        assert changed_lane.json()["queue_position"] == 1
        returned_to_lane = client.patch(
            f"/api/v1/fleet/queue/{first['id']}",
            headers=auth_headers,
            json={"priority": "normal"},
        )
        assert returned_to_lane.status_code == 200
        assert returned_to_lane.json()["queue_position"] == 2

        deleted = client.delete(
            f"/api/v1/fleet/queue/{first['id']}", headers=auth_headers
        )
        assert deleted.status_code == 200
        assert deleted.json()["state"] == "cancelled"
        queue = client.get("/api/v1/fleet/queue", headers=auth_headers).json()
        assert first["id"] not in {row["id"] for row in queue}
        assert queue[0]["queue_position"] == 1

    def test_returns_the_requested_page_of_terminal_history(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
    ) -> None:
        printer = build_printer(
            db_session,
            name="History",
            moonraker_url="http://history",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        for index in range(12):
            build_print_job(
                db_session,
                artifact,
                printer=printer,
                remote_filename=f"history-{index}.gcode",
                state=PrintJobState.COMPLETED,
                finished_at=utcnow() + timedelta(seconds=index),
            )
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        ).json()

        response = client.get(
            "/api/v1/fleet/queue?history_limit=3&history_offset=3",
            headers=auth_headers,
        )

        assert response.status_code == 200
        body = response.json()
        assert body[0]["id"] == queued["id"]
        assert [row["remote_filename"] for row in body[1:]] == [
            "history-8.gcode",
            "history-7.gcode",
            "history-6.gcode",
        ]

    def test_queue_history_applies_rbac_before_pagination(
        self,
        client: TestClient,
        db_session: Session,
    ) -> None:
        visible = printer_config("Visible", moonraker_url="http://visible")
        hidden = printer_config("Hidden", moonraker_url="http://hidden")
        user = build_user(
            db_session, username="queue-viewer", password="Password123", active=True
        )
        db_session.add(visible)
        db_session.add(hidden)
        db_session.commit()
        db_session.refresh(visible)
        db_session.refresh(hidden)
        db_session.refresh(user)
        db_session.add(
            PrinterPermission(
                user_id=user.id,
                printer_id=visible.id,
                role=PrinterRole.VIEW,
            )
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        now = utcnow()
        for index, printer in enumerate((hidden, visible, hidden, visible)):
            build_print_job(
                db_session,
                artifact,
                printer=printer,
                remote_filename=f"rbac-{index}.gcode",
                state=PrintJobState.COMPLETED,
                finished_at=now + timedelta(seconds=index),
            )
        token = create_access_token(
            user.id,
            user.username,
            scope="write",
            auth_version=user.auth_version,
        )

        response = client.get(
            "/api/v1/fleet/queue?history_limit=2",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 200
        assert [row["remote_filename"] for row in response.json()] == [
            "rbac-3.gcode",
            "rbac-1.gcode",
        ]

    def test_queue_reads_artifact_types_by_batch(
        self,
        client,
        auth_headers,
        make_print_job,
        make_file,
        make_model,
        make_printer,
        sql_statements,
    ):
        printer = make_printer()
        model = make_model()
        counts = []
        for i in range(24):
            artifact = make_file(model)
            state = PrintJobState.COMPLETED if i % 4 == 0 else PrintJobState.QUEUED
            make_print_job(artifact, printer=printer, state=state)
            if i in (7, 23):
                params = {"history_limit": 1, "history_offset": 1}
                client.get("/api/v1/fleet/queue", headers=auth_headers, params=params)
                with sql_statements.recording():
                    response = client.get(
                        "/api/v1/fleet/queue", headers=auth_headers, params=params
                    )
                assert response.status_code == 200
                assert len(response.json()) == (7 if i == 7 else 19)
                counts.append(sql_statements.count)
        assert counts[0] == counts[1]


class TestJobNames:
    """A job is called what its file is called, whatever the printer can store."""

    @pytest.fixture
    def named_job(self, db_session: Session):
        def build(
            printer: Printer | None, filename: str = "窄边花盆_最终版.gcode", **job
        ) -> PrintJob:
            collection = build_collection(db_session, f"Orders {filename}")
            model = build_model(db_session, filename, collection_id=collection.id)
            artifact = build_file(db_session, model, filename=filename)
            remote = build_traceable_remote_filename(
                artifact, plate_index=job.get("plate_index")
            )
            return build_print_job(
                db_session, artifact, printer=printer, remote_filename=remote, **job
            )

        return build

    def test_queue_names_a_job_after_its_chinese_file(
        self, client: TestClient, auth_headers, db_session: Session, named_job
    ) -> None:
        job = named_job(build_printer(db_session))

        (row,) = client.get("/api/v1/fleet/queue", headers=auth_headers).json()

        assert row["display_name"] == "窄边花盆_最终版.gcode"
        assert row["model_name"] == db_session.get_one(Model, job.model_id).name
        assert row["remote_filename"] == job.remote_filename

    def test_a_new_job_answers_with_its_name(
        self, client: TestClient, auth_headers, db_session: Session
    ) -> None:
        build_printer(db_session)
        artifact = build_file(
            db_session, build_model(db_session), filename="花盆.gcode"
        )

        response = client.post(
            "/api/v1/fleet/batches",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy", "quantity": 2},
        )

        assert response.status_code == 201, response.text
        assert {row["display_name"] for row in response.json()["jobs"]} == {
            "花盆.gcode"
        }

    def test_printer_history_names_a_job_after_its_file(
        self, client: TestClient, auth_headers, db_session: Session, named_job
    ) -> None:
        printer = build_printer(db_session)
        job = named_job(printer, state=PrintJobState.COMPLETED)

        (row,) = client.get(
            f"/api/v1/printers/{printer.id}/jobs", headers=auth_headers
        ).json()

        assert row["display_name"] == "窄边花盆_最终版.gcode"
        assert row["model_name"] == db_session.get_one(Model, job.model_id).name

    def test_summary_names_jobs_after_their_files(
        self, client: TestClient, auth_headers, db_session: Session, named_job
    ) -> None:
        printer = build_printer(db_session, status=PrinterStatus.PRINTING)
        running = named_job(printer, "花盆.gcode", state=PrintJobState.PRINTING)
        named_job(printer, "书架.gcode")
        record_observation(
            db_session,
            printer,
            {
                "print_stats": {
                    "state": "printing",
                    "filename": running.remote_filename,
                },
                "virtual_sdcard": {"progress": 0.5},
            },
        )

        (row,) = client.get("/api/v1/fleet/summary", headers=auth_headers).json()[
            "printers"
        ]

        assert row["current_job_id"] == running.id
        assert (row["current_job_name"], row["next_job_name"]) == (
            "花盆.gcode",
            "书架.gcode",
        )

    def test_a_reader_without_the_collection_gets_the_delivery_name(
        self,
        client: TestClient,
        db_session: Session,
        named_job,
        make_user: MakeUser,
        headers_for: HeadersFor,
    ) -> None:
        printer = build_printer(db_session)
        named_job(printer, "花盆 PLA.gcode")
        viewer = make_user()
        grant_printer_role(db_session, viewer, printer, PrinterRole.VIEW)
        headers = headers_for(viewer, scope="read")

        (job,) = client.get("/api/v1/fleet/queue", headers=headers).json()
        (row,) = client.get("/api/v1/fleet/summary", headers=headers).json()["printers"]

        assert job["display_name"] == "PLA.gcode"
        assert job["model_name"] is None
        assert row["next_job_name"] == "PLA.gcode"

    def test_a_reader_of_the_collection_gets_the_file_name(
        self,
        client: TestClient,
        db_session: Session,
        named_job,
        make_user: MakeUser,
        headers_for: HeadersFor,
    ) -> None:
        printer = build_printer(db_session)
        queued = named_job(printer, "花盆 PLA.gcode")
        viewer = make_user()
        grant_printer_role(db_session, viewer, printer, PrinterRole.VIEW)
        model = db_session.get(Model, queued.model_id)
        assert model is not None and model.collection_id is not None
        collection = db_session.get(Collection, model.collection_id)
        assert collection is not None
        grant_collection_role(db_session, viewer, collection, CollectionRole.VIEW)

        (job,) = client.get(
            "/api/v1/fleet/queue", headers=headers_for(viewer, scope="read")
        ).json()

        assert job["display_name"] == "花盆 PLA.gcode"
        assert job["model_name"] == model.name

    def test_summary_reads_names_by_batch(
        self,
        client: TestClient,
        auth_headers,
        db_session: Session,
        named_job,
        sql_statements: StatementLog,
    ) -> None:
        counts = []
        for index in range(12):
            printer = build_printer(db_session, name=f"Printer {index}")
            named_job(printer, f"花盆{index}.gcode")
            if index in (1, 11):
                client.get("/api/v1/fleet/summary", headers=auth_headers)
                with sql_statements.recording():
                    response = client.get("/api/v1/fleet/summary", headers=auth_headers)
                assert len(response.json()["printers"]) == index + 1
                counts.append(sql_statements.count)

        assert counts[0] == counts[1]


class TestQueueScheduler:
    """The loop that actually sends a queued job to a printer."""

    def test_scheduler_dispatches_queued_job_once(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        tmp_path: Path,
    ) -> None:
        printer = build_printer(
            db_session,
            name="Dispatch",
            moonraker_url="http://dispatch",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        ).json()

        class Backend:
            def exists(self, _key: str) -> bool:
                return True

            @contextmanager
            def local_path(self, _key: str):
                target = tmp_path / "queued-artifact.gcode"
                target.write_text("G28\n")
                yield target

        provider = AsyncMock()
        from app.modules.printing.printer_provider import capabilities_for_provider

        provider.capabilities = capabilities_for_provider(printer.provider)
        provider.last_run = AsyncMock(
            return_value=LastRun(state="standby", filename=None, history_empty=True)
        )
        with (
            patch(
                "app.modules.printing.printer_jobs.get_backend", return_value=Backend()
            ),
        ):
            from app.modules.printing.printer_jobs import dispatch_next

            assert (
                asyncio.run(dispatch_next(_provider_builder(provider))) == queued["id"]
            )
            assert asyncio.run(dispatch_next(_provider_builder(provider))) is None

        job = client.get("/api/v1/fleet/queue", headers=auth_headers).json()[0]
        assert job["state"] == "started"
        assert job["dispatch_attempts"] == 1
        db_session.expire_all()
        acknowledged = db_session.get_one(PrintJob, queued["id"])
        assert acknowledged.state is PrintJobState.STARTED
        assert acknowledged.start_requested_at is not None
        assert acknowledged.start_confirmed_at is not None
        assert acknowledged.start_requested_at <= acknowledged.start_confirmed_at
        provider.upload.assert_awaited_once()
        provider.start.assert_awaited_once()

    def test_a_second_job_waits_for_the_dispatched_run_to_finish(
        self,
        db_session: Session,
    ) -> None:
        from app.core.time import utcnow
        from app.modules.printing.dispatch_leases import DispatchAttempt
        from app.modules.printing.printer_jobs import _claim_next_sync

        printer = build_printer(db_session, status=PrinterStatus.READY)
        artifact = a_gcode_artifact(db_session, "Spare parts")
        current = build_print_job(
            db_session,
            artifact,
            printer=printer,
            dispatch_claimed_at=utcnow(),
            state=PrintJobState.STARTED,
        )
        waiting = build_print_job(
            db_session,
            artifact,
            printer=printer,
            routing_strategy="manual",
            state=PrintJobState.QUEUED,
        )
        assert _claim_next_sync() is None
        db_session.refresh(waiting)
        assert waiting.state == PrintJobState.QUEUED
        current.state = PrintJobState.COMPLETED
        db_session.add(current)
        db_session.commit()
        assert _claim_next_sync() == DispatchAttempt(waiting.id, 1)

    def test_scheduler_rechecks_drain_before_dispatch(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
    ) -> None:
        printer = build_printer(
            db_session,
            name="Drain",
            moonraker_url="http://drain",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={
                "file_id": artifact.id,
                "strategy": "manual",
                "printer_id": printer.id,
            },
        ).json()
        client.patch(
            f"/api/v1/fleet/printers/{printer.id}/routing",
            headers=auth_headers,
            json={"drain_mode": True, "drain_reason": "Cooling down"},
        )

        from app.modules.printing.printer_jobs import dispatch_next

        assert asyncio.run(dispatch_next(_unused_provider_builder)) is None
        job = next(
            row
            for row in client.get("/api/v1/fleet/queue", headers=auth_headers).json()
            if row["id"] == queued["id"]
        )
        assert job["state"] == "queued"
        assert job["blocked_reason"] == "printer_unavailable"

    def test_dispatched_job_reuses_same_row_through_completion(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        tmp_path: Path,
    ) -> None:
        printer = build_printer(
            db_session,
            name="Lifecycle",
            moonraker_url="http://lifecycle",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        ).json()

        class Backend:
            def exists(self, _key: str) -> bool:
                return True

            @contextmanager
            def local_path(self, _key: str):
                target = tmp_path / "lifecycle-artifact.gcode"
                target.write_text("G28\n")
                yield target

        provider = AsyncMock()
        from app.modules.printing.printer_jobs import dispatch_next
        from app.modules.printing.printer_provider import capabilities_for_provider

        provider.capabilities = capabilities_for_provider(printer.provider)
        provider.last_run = AsyncMock(
            return_value=LastRun(state="standby", filename=None, history_empty=True)
        )
        with (
            patch(
                "app.modules.printing.printer_jobs.get_backend", return_value=Backend()
            ),
        ):
            assert (
                asyncio.run(dispatch_next(_provider_builder(provider))) == queued["id"]
            )

        hub = build_hub()
        hub._sync_active_job_db(  # noqa: SLF001 - lifecycle integration seam
            printer.id,
            "printing",
            queued["remote_filename"],
            0.5,
            {},
        )
        hub._sync_active_job_db(  # noqa: SLF001 - lifecycle integration seam
            printer.id,
            "complete",
            queued["remote_filename"],
            1.0,
            {"total_duration": 120},
        )

        db_session.expire_all()
        rows = db_session.exec(
            select(PrintJob).where(
                PrintJob.remote_filename == queued["remote_filename"]
            )
        ).all()
        assert len(rows) == 1
        assert rows[0].id == queued["id"]
        assert rows[0].state == PrintJobState.COMPLETED
        assert rows[0].actual_duration_s == 120

    def test_scheduler_candidate_batch_has_a_fixed_query_budget(
        self,
        db_session: Session,
    ) -> None:
        printer = build_printer(
            db_session,
            name="Offline batch",
            moonraker_url="http://offline-batch",
            status=PrinterStatus.OFFLINE,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        for index in range(120):
            build_print_job(
                db_session,
                artifact,
                printer=printer,
                remote_filename=f"batch-{index}.gcode",
                state=PrintJobState.QUEUED,
                routing_strategy=RoutingStrategy.MANUAL,
                queue_position=index + 1,
            )
        from app.modules.printing.printer_jobs import _claim_next_sync

        statements: list[str] = []
        measured_thread = threading.get_ident()

        def _record(*args) -> None:  # noqa: ANN002
            # The engine is process-wide in the suite. Ignore unrelated provider
            # pollers that may still be finishing a worker-thread transaction.
            if threading.get_ident() == measured_thread:
                statements.append(args[2])

        engine = db_session.get_bind()
        event.listen(engine, "before_cursor_execute", _record)
        try:
            assert _claim_next_sync() is None
        finally:
            event.remove(engine, "before_cursor_execute", _record)

        db_session.expire_all()
        blocked = db_session.exec(
            select(PrintJob).where(PrintJob.blocked_reason == "printer_unavailable")
        ).all()
        assert len(blocked) == 100
        # One batched Artifact-name query feeds format-aware routing; the
        # budget remains fixed for 100 candidates rather than growing per job.
        assert len(statements) <= 16

        # Previously blocked rows sort after untouched rows, so later ticks cannot
        # starve candidates beyond the bounded first page.
        assert _claim_next_sync() is None
        db_session.expire_all()
        assert (
            len(
                db_session.exec(
                    select(PrintJob).where(
                        PrintJob.blocked_reason == "printer_unavailable"
                    )
                ).all()
            )
            == 120
        )

    def test_dispatch_sql_does_not_block_the_event_loop(self, monkeypatch) -> None:
        from app.modules.printing import printer_jobs

        def _slow_claim(*_skipped: object) -> None:
            time.sleep(0.2)
            return None

        monkeypatch.setattr(printer_jobs, "_claim_next_sync", _slow_claim)

        async def _run() -> None:
            dispatch = asyncio.create_task(
                printer_jobs.dispatch_next(_unused_provider_builder)
            )
            started = time.monotonic()
            await asyncio.sleep(0.02)
            assert time.monotonic() - started < 0.1
            assert await dispatch is None

        asyncio.run(_run())

    def test_failed_dispatch_can_be_retried(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
    ) -> None:
        build_printer(
            db_session,
            name="Retry",
            moonraker_url="http://retry",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        ).json()
        from app.modules.printing.printer_jobs import dispatch_next

        assert asyncio.run(dispatch_next(_unused_provider_builder)) == queued["id"]
        retried = client.post(
            f"/api/v1/fleet/queue/{queued['id']}/retry", headers=auth_headers
        )

        assert retried.status_code == 200
        assert retried.json()["state"] == "queued"
        assert retried.json()["error"] is None
        assert retried.json()["retryable"] is False

    @pytest.mark.parametrize("pinned", [True, False], ids=["pinned", "automatic"])
    def test_a_retry_leaves_the_printer_only_under_automatic_routing(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        pinned: bool,
    ) -> None:
        from app.modules.printing.printer_jobs import dispatch_next

        failed_on = build_printer(
            db_session,
            name="Failed here",
            moonraker_url="http://failed",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        destination = (
            {"strategy": "manual", "printer_id": failed_on.id}
            if pinned
            else {"strategy": "least_busy"}
        )
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, **destination},
        ).json()
        assert queued["printer_id"] == failed_on.id
        assert asyncio.run(dispatch_next(_unused_provider_builder)) == queued["id"]
        ready = build_printer(
            db_session,
            name="Ready elsewhere",
            moonraker_url="http://ready",
            status=PrinterStatus.READY,
        )
        failed_on.status = PrinterStatus.OFFLINE
        db_session.add(failed_on)
        db_session.commit()

        retried = client.post(
            f"/api/v1/fleet/queue/{queued['id']}/retry", headers=auth_headers
        )

        assert retried.status_code == 200, retried.text
        assert retried.json()["printer_id"] == (failed_on.id if pinned else ready.id)

    def test_ambiguous_live_dispatch_cannot_be_retried_automatically(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
    ) -> None:
        build_printer(
            db_session,
            name="Ambiguous live dispatch",
            moonraker_url="http://retry",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        ).json()
        from app.modules.printing.printer_jobs import (
            DispatchOutcomeUnknownError,
            dispatch_next,
        )

        with patch(
            "app.modules.printing.printer_jobs._dispatch_claimed",
            AsyncMock(side_effect=DispatchOutcomeUnknownError()),
        ):
            assert asyncio.run(dispatch_next(_unused_provider_builder)) == queued["id"]

        db_session.expire_all()
        failed = db_session.get(PrintJob, queued["id"])
        assert failed is not None
        assert failed.error == "dispatch_outcome_unknown"
        assert failed.retryable is False
        retry = client.post(
            f"/api/v1/fleet/queue/{queued['id']}/retry", headers=auth_headers
        )
        assert retry.status_code == 400
        assert retry.json()["detail"] == "queue_job_not_retryable"

    def test_restart_reconciles_stranded_dispatch(self, db_session: Session) -> None:
        printer = build_printer(
            db_session,
            name="Restart",
            moonraker_url="http://restart",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        job = build_print_job(
            db_session,
            artifact,
            printer_id=printer.id,
            remote_filename="restart.gcode",
            state=PrintJobState.UPLOADING,
            dispatch_claimed_at=utcnow(),
        )

        from app.modules.printing.printer_jobs import reconcile_stranded_dispatches

        assert reconcile_stranded_dispatches() == 1
        db_session.expire_all()
        restored = db_session.get(PrintJob, job.id)
        assert restored is not None
        assert restored.state == PrintJobState.FAILED
        assert restored.error == "dispatch_outcome_unknown"
        assert restored.retryable is False

    def test_ambiguous_restart_cannot_be_retried_automatically(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
    ) -> None:
        printer = build_printer(
            db_session,
            name="Ambiguous",
            moonraker_url="http://ambiguous",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        job = build_print_job(
            db_session,
            artifact,
            printer_id=printer.id,
            remote_filename="ambiguous.gcode",
            state=PrintJobState.UPLOADING,
            dispatch_claimed_at=utcnow(),
        )

        from app.modules.printing.printer_jobs import reconcile_stranded_dispatches

        reconcile_stranded_dispatches()
        response = client.post(
            f"/api/v1/fleet/queue/{job.id}/retry", headers=auth_headers
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "queue_job_not_retryable"


def _user_headers(
    db_session: Session, username: str, *, is_superuser: bool = False
) -> dict[str, str]:
    user = build_user(
        db_session,
        username=username,
        password="Password123",
        active=True,
        superuser=is_superuser,
    )
    token = create_access_token(user.id, user.username, scope="write")
    return {"Authorization": f"Bearer {token}"}


def _grant_printer(
    db_session: Session, username: str, printer: Printer, role: PrinterRole
) -> None:
    user = db_session.exec(select(User).where(User.username == username)).one()
    db_session.add(PrinterPermission(user_id=user.id, printer_id=printer.id, role=role))
    db_session.commit()


def _fleet_printer(session: Session, name: str) -> Printer:
    """A registered printer, for the endpoints that need one named in the body."""
    row = build_printer(
        session, name=name, moonraker_url=f"http://{name.lower().replace(' ', '-')}"
    )
    return row


class TestCheckCompatibility:
    """`POST /fleet/compatibility` — can these printers print this file?"""

    def test_reports_a_file_that_does_not_exist(
        self, client: TestClient, auth_headers, db_session: Session
    ) -> None:
        printer = _fleet_printer(db_session, "Compatibility target")

        response = client.post(
            "/api/v1/fleet/compatibility",
            headers=auth_headers,
            json={"file_id": 999_999, "printer_ids": [printer.id]},
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "file_not_found"

    def test_reports_a_file_whose_model_is_in_the_trash(
        self, client: TestClient, auth_headers, db_session: Session
    ) -> None:
        artifact = a_gcode_artifact(db_session, "Queue cube")
        model = db_session.get(Model, artifact.model_id)
        assert model is not None
        model.deleted_at = utcnow()
        db_session.add(model)
        db_session.commit()

        printer = _fleet_printer(db_session, "Trashed model target")

        response = client.post(
            "/api/v1/fleet/compatibility",
            headers=auth_headers,
            json={"file_id": artifact.id, "printer_ids": [printer.id]},
        )

        # The bytes are still there; the library row is not, so neither is the file.
        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "file_not_found"

    def test_reports_a_printer_whose_material_state_cannot_be_read(
        self, client: TestClient, auth_headers, db_session: Session, monkeypatch
    ) -> None:
        from app.api.v1 import fleet as fleet_api

        artifact = a_gcode_artifact(db_session, "Queue cube")

        def unreadable(*_args: object, **_kwargs: object):
            raise fleet_api.materials.MaterialStateError("printer_not_found")

        monkeypatch.setattr(fleet_api.materials, "compatibility_report", unreadable)
        printer = _fleet_printer(db_session, "Unreadable state")

        response = client.post(
            "/api/v1/fleet/compatibility",
            headers=auth_headers,
            json={"file_id": artifact.id, "printer_ids": [printer.id]},
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "printer_not_found"

    def test_reports_a_compatible_verdict_for_the_printers_it_was_given(
        self, client: TestClient, auth_headers, db_session: Session
    ) -> None:
        printer = _fleet_printer(db_session, "Compatibility ready")
        artifact = a_gcode_artifact(db_session, "Queue cube")
        build_metadata(
            db_session, artifact, material_type="PLA", nozzle_diameter_mm=0.4
        )
        build_material_requirement(db_session, artifact, material_type="PLA")
        build_printer_tool(db_session, printer)
        build_material_slot(db_session, printer, material_type="PLA")

        response = client.post(
            "/api/v1/fleet/compatibility",
            headers=auth_headers,
            json={"file_id": artifact.id, "printer_ids": [printer.id]},
        )

        # The endpoint the operator's "where can I print this?" picker calls, so
        # a verdict that never reaches the response is the same as no feature.
        assert response.status_code == 200, response.text
        assert response.json()["printers"][0]["verdict"] == "compatible"


class TestCreateBatch:
    """`POST /fleet/batches` — queue N copies of one file across the fleet."""

    def test_reads_the_plates_once_away_from_the_event_loop(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_printer: MakePrinter,
        sliced_container: File,
        reads_on_the_loop: list[bool],
    ) -> None:
        printer = make_printer(status=PrinterStatus.READY)

        response = client.post(
            "/api/v1/fleet/batches",
            headers=auth_headers,
            json={
                "file_id": sliced_container.id,
                "quantity": 2,
                "strategy": "manual",
                "printer_id": printer.id,
            },
        )

        assert response.status_code == 201, response.text
        assert [job["plate_index"] for job in response.json()["jobs"]] == [10, 10]
        assert reads_on_the_loop == [False]

    def test_refuses_an_automatic_strategy_from_a_non_superuser(
        self, client: TestClient, db_session: Session
    ) -> None:
        headers = _user_headers(db_session, "batch-member")
        artifact = a_gcode_artifact(db_session, "Queue cube")

        response = client.post(
            "/api/v1/fleet/batches",
            headers=headers,
            json={"file_id": artifact.id, "quantity": 1, "strategy": "least_busy"},
        )

        # Automatic routing can pick any printer in the fleet, including ones the
        # caller has no rights on, so it is a superuser-only strategy.
        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "printer_permission_denied"

    def test_refuses_a_manual_batch_with_no_printer_from_a_non_superuser(
        self, client: TestClient, db_session: Session
    ) -> None:
        headers = _user_headers(db_session, "batch-no-printer")
        artifact = a_gcode_artifact(db_session, "Queue cube")

        response = client.post(
            "/api/v1/fleet/batches",
            headers=headers,
            json={"file_id": artifact.id, "quantity": 1, "strategy": "manual"},
        )

        assert response.status_code in (400, 403, 422), response.text

    def test_refuses_a_printer_the_caller_may_not_print_on(
        self, client: TestClient, db_session: Session
    ) -> None:
        headers = _user_headers(db_session, "batch-viewer")
        artifact = a_gcode_artifact(db_session, "Queue cube")
        printer = build_printer(
            db_session, name="Not mine", moonraker_url="http://notmine.local:7125"
        )
        _grant_printer(db_session, "batch-viewer", printer, PrinterRole.VIEW)

        response = client.post(
            "/api/v1/fleet/batches",
            headers=headers,
            json={
                "file_id": artifact.id,
                "quantity": 1,
                "strategy": "manual",
                "printer_id": printer.id,
            },
        )

        assert response.status_code == 403, response.text

    def test_checks_the_printer_role_even_for_a_superuser(
        self, client: TestClient, db_session: Session
    ) -> None:
        headers = _user_headers(db_session, "batch-admin", is_superuser=True)
        artifact = a_gcode_artifact(db_session, "Queue cube")

        response = client.post(
            "/api/v1/fleet/batches",
            headers=headers,
            json={
                "file_id": artifact.id,
                "quantity": 1,
                "strategy": "manual",
                "printer_id": 999_999,
            },
        )

        # A superuser naming a printer still goes through the same lookup, so an
        # id that does not exist is a 404 rather than a batch queued into nothing.
        assert response.status_code == 404, response.text

    def test_refuses_a_batch_the_loaded_material_cannot_print(
        self, client: TestClient, auth_headers, db_session: Session, monkeypatch
    ) -> None:
        from app.api.v1 import fleet as fleet_api

        artifact = a_gcode_artifact(db_session, "Queue cube")

        def mismatch(*_args: object, **_kwargs: object):
            raise fleet_api.fleet.FleetError("material_mismatch_confirmation_required")

        monkeypatch.setattr(fleet_api.fleet, "create_batch", mismatch)

        response = client.post(
            "/api/v1/fleet/batches",
            headers=auth_headers,
            json={"file_id": artifact.id, "quantity": 1, "strategy": "least_busy"},
        )

        # 409, not 400: the request is well formed and an override would accept it.
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "material_mismatch_confirmation_required"

    def test_rejects_an_unauthenticated_caller(
        self, client: TestClient, db_session: Session
    ) -> None:
        artifact = a_gcode_artifact(db_session, "Queue cube")

        response = client.post(
            "/api/v1/fleet/batches",
            json={"file_id": artifact.id, "quantity": 1, "strategy": "least_busy"},
        )

        assert response.status_code == 401, response.text

    def test_queues_one_job_per_requested_copy(
        self, client: TestClient, auth_headers, db_session: Session
    ) -> None:
        _fleet_printer(db_session, "Batch target")
        artifact = a_gcode_artifact(db_session, "Queue cube")

        response = client.post(
            "/api/v1/fleet/batches",
            headers=auth_headers,
            json={"file_id": artifact.id, "quantity": 2, "strategy": "least_busy"},
        )

        assert response.status_code == 201, response.text
        assert len(response.json()["jobs"]) == 2

    def test_repeating_a_request_returns_the_batch_it_created(
        self, client: TestClient, auth_headers, db_session: Session
    ) -> None:
        _fleet_printer(db_session, "Batch target")
        artifact = a_gcode_artifact(db_session, "Queue cube")
        headers = auth_headers | {"Idempotency-Key": "0a" * 16}
        payload = {"file_id": artifact.id, "quantity": 3, "strategy": "least_busy"}

        first = client.post("/api/v1/fleet/batches", headers=headers, json=payload)
        repeated = client.post("/api/v1/fleet/batches", headers=headers, json=payload)

        assert first.status_code == repeated.status_code == 201, repeated.text
        assert repeated.json() == first.json()
        assert len(db_session.exec(select(PrintJob)).all()) == 3

    def test_refuses_another_batch_under_a_used_request(
        self, client: TestClient, auth_headers, db_session: Session, app: FastAPI
    ) -> None:
        _fleet_printer(db_session, "Batch target")
        artifact = a_gcode_artifact(db_session, "Queue cube")
        headers = auth_headers | {"Idempotency-Key": "0a" * 16}
        payload = {"file_id": artifact.id, "quantity": 3, "strategy": "least_busy"}
        client.post("/api/v1/fleet/batches", headers=headers, json=payload)

        changed = client.post(
            "/api/v1/fleet/batches", headers=headers, json=payload | {"quantity": 4}
        )

        assert changed.status_code == 409, changed.text
        assert changed.json()["detail"] == "enqueue_request_conflict"
        document = app.openapi()
        response = document["paths"]["/api/v1/fleet/batches"]["post"]["responses"][
            "409"
        ]
        schema = response["content"]["application/json"]["schema"]
        validator = Draft202012Validator(
            {**schema, "components": document["components"]}
        )
        validator.validate(changed.json())
        assert not validator.is_valid({"detail": "unrecognized_conflict"})
        assert len(db_session.exec(select(PrintJob)).all()) == 3

    def test_a_repeat_requires_the_role_on_every_current_printer(
        self, client: TestClient, auth_headers, db_session: Session
    ) -> None:
        requested = _fleet_printer(db_session, "Requested")
        moved_to = _fleet_printer(db_session, "Moved to")
        artifact = a_gcode_artifact(db_session, "Queue cube")
        member = _user_headers(db_session, "batch-repeater")
        _grant_printer(db_session, "batch-repeater", requested, PrinterRole.PRINT)
        user = db_session.exec(
            select(User).where(User.username == "batch-repeater")
        ).one()
        model = db_session.get_one(Model, artifact.model_id)
        collection = build_collection(
            db_session, name="Shared", slug="shared", path="shared"
        )
        model.collection_id = collection.id
        db_session.add(model)
        db_session.commit()
        grant_collection_role(db_session, user, collection, CollectionRole.EDIT)
        headers = member | {"Idempotency-Key": "0a" * 16}
        payload = {
            "file_id": artifact.id,
            "quantity": 2,
            "strategy": "manual",
            "printer_id": requested.id,
        }
        first = client.post("/api/v1/fleet/batches", headers=headers, json=payload)
        assert first.status_code == 201, first.text
        moved = client.patch(
            f"/api/v1/fleet/queue/{first.json()['jobs'][1]['id']}",
            headers=auth_headers,
            json={"strategy": "manual", "printer_id": moved_to.id},
        )
        assert moved.json()["printer_id"] == moved_to.id, moved.text

        repeated = client.post("/api/v1/fleet/batches", headers=headers, json=payload)

        assert repeated.status_code == 403, repeated.text
        assert repeated.json()["detail"] == "printer_permission_denied"

    @pytest.mark.parametrize(
        ("route", "copies"), [("queue", {}), ("batches", {"quantity": 2})]
    )
    def test_a_repeat_with_a_newer_compatibility_proof_queues_nothing_more(
        self,
        client: TestClient,
        auth_headers,
        db_session: Session,
        route: str,
        copies: dict[str, int],
    ) -> None:
        printer = _fleet_printer(db_session, "Proof target")
        artifact = a_gcode_artifact(db_session, "Queue cube")
        headers = auth_headers | {"Idempotency-Key": "0a" * 16}
        payload = copies | {
            "file_id": artifact.id,
            "strategy": "manual",
            "printer_id": printer.id,
            "compatibility_policy": "allow_mismatch",
        }

        first, repeated = (
            client.post(
                f"/api/v1/fleet/{route}",
                headers=headers,
                json=payload | {"compatibility_confirmation": proof * 64},
            )
            for proof in "ab"
        )

        assert first.status_code == repeated.status_code == 201, repeated.text
        assert repeated.json()["id"] == first.json()["id"]
        assert len(db_session.exec(select(PrintJob)).all()) == copies.get("quantity", 1)

    def test_two_accounts_can_use_one_request_identifier(
        self, client: TestClient, auth_headers, db_session: Session
    ) -> None:
        _fleet_printer(db_session, "Batch target")
        artifact = a_gcode_artifact(db_session, "Queue cube")
        other = _user_headers(db_session, "other-admin", is_superuser=True)
        key = {"Idempotency-Key": "0a" * 16}
        payload = {"file_id": artifact.id, "quantity": 1, "strategy": "least_busy"}

        first = client.post(
            "/api/v1/fleet/batches", headers=auth_headers | key, json=payload
        )
        second = client.post("/api/v1/fleet/batches", headers=other | key, json=payload)

        assert second.status_code == 201, second.text
        assert second.json()["id"] != first.json()["id"]


class TestCreateQueueJob:
    def test_reads_the_plates_once_away_from_the_event_loop(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_printer: MakePrinter,
        sliced_container: File,
        reads_on_the_loop: list[bool],
    ) -> None:
        printer = make_printer(status=PrinterStatus.READY)

        response = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={
                "file_id": sliced_container.id,
                "strategy": "manual",
                "printer_id": printer.id,
            },
        )

        assert response.status_code == 201, response.text
        assert response.json()["plate_index"] == 10
        assert reads_on_the_loop == [False]

    def test_refuses_a_plate_the_container_does_not_have(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        make_printer: MakePrinter,
        sliced_container: File,
    ) -> None:
        printer = make_printer(status=PrinterStatus.READY)

        response = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={
                "file_id": sliced_container.id,
                "strategy": "manual",
                "printer_id": printer.id,
                "plate_index": 3,
            },
        )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "embedded_gcode_not_found"
        assert db_session.exec(select(PrintJob)).all() == []

    def test_create_queue_job_403_for_non_superuser_non_manual_strategy(
        self, client: TestClient, db_session: Session
    ) -> None:
        headers = _user_headers(db_session, "queue-member")
        artifact = a_gcode_artifact(db_session, "Queue cube")

        resp = client.post(
            "/api/v1/fleet/queue",
            headers=headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        )

        assert resp.status_code == 403
        assert resp.json()["detail"] == "printer_permission_denied"

    def test_create_queue_job_allows_non_superuser_with_printer_role(
        self, client: TestClient, db_session: Session
    ) -> None:
        printer = build_printer(
            db_session,
            name="MemberManual",
            moonraker_url="http://member-manual",
            status=PrinterStatus.READY,
        )

        collection = build_collection(
            db_session, name="Member vault", slug="member-vault", path="member-vault"
        )
        model = build_model(
            db_session,
            name="Member cube",
            slug="member-cube",
            hash="9" * 64,
            collection_id=collection.id,
        )
        artifact = build_file(
            db_session,
            model,
            path="queue/member-cube.gcode",
            filename="member-cube.gcode",
            file_type=FileType.GCODE,
            version=1,
            size_bytes=42,
            sha256="8" * 64,
        )

        headers = _user_headers(db_session, "manual-member")
        _grant_printer(db_session, "manual-member", printer, PrinterRole.PRINT)
        member = db_session.exec(
            select(User).where(User.username == "manual-member")
        ).one()
        grant_collection_role(db_session, member, collection, CollectionRole.EDIT)

        resp = client.post(
            "/api/v1/fleet/queue",
            headers=headers,
            json={
                "file_id": artifact.id,
                "strategy": "manual",
                "printer_id": printer.id,
            },
        )

        assert resp.status_code == 201
        assert resp.json()["printer_id"] == printer.id


class TestQueueError:
    def test_queue_error_maps_fleet_queue_job_not_found_to_404(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        monkeypatch,
    ) -> None:
        build_printer(
            db_session,
            name="QueueErrorMapping",
            moonraker_url="http://queue-error-mapping",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        ).json()

        # _require_queue_job_role already guarantees the job/printer exist by the
        # time the router reaches fleet.retry_queue_job, so a "queue_job_not_found"
        # FleetError from the service layer itself is otherwise unreachable through
        # the HTTP API. Force it to exercise the router's `_queue_error` 404 branch.
        def _raise(*_args, **_kwargs):
            raise fleet.FleetError("queue_job_not_found")

        monkeypatch.setattr(fleet, "retry_queue_job", _raise)
        job = db_session.get(PrintJob, queued["id"])
        job.state = PrintJobState.FAILED
        job.retryable = True
        db_session.add(job)
        db_session.commit()

        resp = client.post(
            f"/api/v1/fleet/queue/{queued['id']}/retry", headers=auth_headers
        )

        assert resp.status_code == 404
        assert resp.json()["detail"] == "queue_job_not_found"


class TestRequireQueueJobRole:
    def test_require_queue_job_role_returns_unassigned_job_for_superuser(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        artifact = a_gcode_artifact(db_session, "Queue cube")
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "default"},
        ).json()
        assert queued["printer_id"] is None  # no default printer configured

        resp = client.delete(
            f"/api/v1/fleet/queue/{queued['id']}", headers=auth_headers
        )

        assert resp.status_code == 200
        assert resp.json()["state"] == "cancelled"
        assert client.get("/api/v1/fleet/queue", headers=auth_headers).json() == []

    def test_require_queue_job_role_404_for_non_superuser_on_unassigned_job(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        artifact = a_gcode_artifact(db_session, "Queue cube")
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "default"},
        ).json()
        assert queued["printer_id"] is None

        member = _user_headers(db_session, "unassigned-member")
        resp = client.delete(f"/api/v1/fleet/queue/{queued['id']}", headers=member)

        assert resp.status_code == 404
        assert resp.json()["detail"] == "queue_job_not_found"


class TestPatchQueueJob:
    @pytest.fixture
    def queued_job(
        self, client: TestClient, auth_headers, db_session: Session, make_printer
    ) -> dict:
        make_printer()
        artifact = a_gcode_artifact(db_session, "Queue cube")
        return client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        ).json()

    @pytest.mark.parametrize(
        ("shift", "suffix"),
        [(timedelta(), ""), (timedelta(), "Z"), (timedelta(hours=2), "+02:00")],
        ids=["naive-utc", "utc", "offset"],
    )
    def test_accepts_returned_version_in_equivalent_timezones(
        self,
        client: TestClient,
        auth_headers,
        queued_job: dict,
        shift: timedelta,
        suffix: str,
    ) -> None:
        version = datetime.fromisoformat(queued_job["updated_at"]).replace(tzinfo=None)
        expected = (version + shift).isoformat() + suffix

        response = client.patch(
            f"/api/v1/fleet/queue/{queued_job['id']}",
            headers=auth_headers,
            json={"priority": "rush", "expected_updated_at": expected},
        )

        assert response.status_code == 200, response.text
        assert response.json()["priority"] == "rush"

    @pytest.mark.parametrize(
        ("shift", "suffix"),
        [(timedelta(), "+02:00"), (timedelta(microseconds=1), "Z")],
        ids=["same-wall-time", "one-microsecond"],
    )
    def test_rejects_different_instant_without_writing(
        self,
        client: TestClient,
        auth_headers,
        queued_job: dict,
        shift: timedelta,
        suffix: str,
    ) -> None:
        version = datetime.fromisoformat(queued_job["updated_at"]).replace(tzinfo=None)
        expected = (version + shift).isoformat() + suffix

        response = client.patch(
            f"/api/v1/fleet/queue/{queued_job['id']}",
            headers=auth_headers,
            json={"priority": "rush", "expected_updated_at": expected},
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "queue_job_changed"
        [saved] = client.get("/api/v1/fleet/queue", headers=auth_headers).json()
        assert saved["priority"] == queued_job["priority"]
        assert saved["updated_at"] == queued_job["updated_at"]

    @pytest.mark.parametrize(
        "expected", ["0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00"]
    )
    def test_rejects_an_unrepresentable_version_without_writing(
        self,
        client: TestClient,
        auth_headers,
        queued_job: dict,
        expected: str,
    ) -> None:
        response = client.patch(
            f"/api/v1/fleet/queue/{queued_job['id']}",
            headers=auth_headers,
            json={"priority": "rush", "expected_updated_at": expected},
        )

        assert response.status_code == 422, response.text
        [saved] = client.get("/api/v1/fleet/queue", headers=auth_headers).json()
        assert saved["priority"] == queued_job["priority"]
        assert saved["updated_at"] == queued_job["updated_at"]

    def test_patch_queue_job_404_for_missing_job(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        resp = client.patch(
            "/api/v1/fleet/queue/99999",
            headers=auth_headers,
            json={"queue_position": 1},
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "queue_job_not_found"

    def test_patch_queue_job_409_when_not_editable(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        build_printer(
            db_session,
            name="Editable",
            moonraker_url="http://editable",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        ).json()

        job = db_session.get(PrintJob, queued["id"])
        job.state = PrintJobState.PRINTING
        db_session.add(job)
        db_session.commit()

        resp = client.patch(
            f"/api/v1/fleet/queue/{queued['id']}",
            headers=auth_headers,
            json={"queue_position": 1},
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "queue_job_not_editable"

    def test_patch_queue_job_409_on_stale_expected_updated_at(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        build_printer(
            db_session,
            name="Stale",
            moonraker_url="http://stale",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        ).json()

        resp = client.patch(
            f"/api/v1/fleet/queue/{queued['id']}",
            headers=auth_headers,
            json={
                "queue_position": 1,
                "expected_updated_at": "2000-01-01T00:00:00Z",
            },
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "queue_job_changed"

    def test_patch_queue_job_400_manual_strategy_requires_printer_id(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        build_printer(
            db_session,
            name="Manual",
            moonraker_url="http://manual",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        ).json()

        resp = client.patch(
            f"/api/v1/fleet/queue/{queued['id']}",
            headers=auth_headers,
            json={"strategy": "manual"},
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "printer_id_required"

    def test_patch_queue_job_strategy_change_reroutes(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        first = printer_config(
            "RerouteA",
            moonraker_url="http://reroute-a",
            status=PrinterStatus.READY,
        )
        second = build_printer(
            db_session,
            name="RerouteB",
            moonraker_url="http://reroute-b",
            status=PrinterStatus.READY,
        )
        db_session.add_all([first, second])
        db_session.commit()
        db_session.refresh(first)
        db_session.refresh(second)
        artifact = a_gcode_artifact(db_session, "Queue cube")
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={
                "file_id": artifact.id,
                "strategy": "manual",
                "printer_id": first.id,
            },
        ).json()
        assert queued["printer_id"] == first.id

        resp = client.patch(
            f"/api/v1/fleet/queue/{queued['id']}",
            headers=auth_headers,
            json={"strategy": "manual", "printer_id": second.id},
        )
        assert resp.status_code == 200
        assert resp.json()["printer_id"] == second.id
        assert resp.json()["routing_strategy"] == "manual"

    def test_patch_queue_job_403_for_non_superuser_strategy_change(
        self, client: TestClient, db_session: Session
    ) -> None:
        printer = build_printer(
            db_session,
            name="MemberStrategy",
            moonraker_url="http://member-strategy",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")

        admin_headers = _user_headers(db_session, "strategy-admin", is_superuser=True)
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=admin_headers,
            json={
                "file_id": artifact.id,
                "strategy": "manual",
                "printer_id": printer.id,
            },
        ).json()

        member_headers = _user_headers(db_session, "strategy-member")
        _grant_printer(db_session, "strategy-member", printer, PrinterRole.PRINT)

        resp = client.patch(
            f"/api/v1/fleet/queue/{queued['id']}",
            headers=member_headers,
            json={"strategy": "least_busy"},
        )

        assert resp.status_code == 403
        assert resp.json()["detail"] == "printer_permission_denied"


class TestDeleteQueueJob:
    def test_delete_queue_job_404_for_missing_job(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        resp = client.delete("/api/v1/fleet/queue/99999", headers=auth_headers)
        assert resp.status_code == 404
        assert resp.json()["detail"] == "queue_job_not_found"

    def test_delete_queue_job_409_when_not_editable(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        build_printer(
            db_session,
            name="DeleteNotEditable",
            moonraker_url="http://delete-not-editable",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        ).json()

        job = db_session.get(PrintJob, queued["id"])
        job.state = PrintJobState.PRINTING
        db_session.add(job)
        db_session.commit()

        resp = client.delete(
            f"/api/v1/fleet/queue/{queued['id']}", headers=auth_headers
        )

        assert resp.status_code == 409
        assert resp.json()["detail"] == "queue_job_not_editable"


@pytest.fixture
def unanswered_on_a_deleted_printer(
    client: TestClient,
    auth_headers: dict[str, str],
    db_session: Session,
    make_printer,
    a_gcode_artifact,
    make_print_job,
) -> PrintJob:
    """A start nobody answered, on a printer that was deleted meanwhile."""
    printer = make_printer("Deleted", status=PrinterStatus.PRINTING)
    job = make_print_job(
        a_gcode_artifact("Orphaned cube"),
        printer=printer,
        state=PrintJobState.UPLOADING,
        start_requested_at=utcnow(),
    )
    assert dispatch_leases.acquire(db_session, printer.id, job.id)
    db_session.commit()
    deleted = client.delete(f"/api/v1/printers/{printer.id}", headers=auth_headers)
    assert deleted.status_code == 204, deleted.text
    return job


class TestDeletedPrinter:
    def test_an_unanswered_start_can_be_closed(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        unanswered_on_a_deleted_printer: PrintJob,
    ) -> None:
        job = unanswered_on_a_deleted_printer

        response = client.post(
            f"/api/v1/fleet/queue/{job.id}/resolve",
            headers=auth_headers,
            json={"resolution": "cancelled"},
        )

        assert response.status_code == 200, response.text
        assert response.json()["state"] == PrintJobState.CANCELLED
        db_session.expire_all()
        assert db_session.exec(select(PrinterDispatchLease)).all() == []

    def test_an_expired_start_can_be_resolved(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        unanswered_on_a_deleted_printer: PrintJob,
    ) -> None:
        job = unanswered_on_a_deleted_printer
        lease = db_session.exec(select(PrinterDispatchLease)).one()
        lease.acquired_at -= dispatch_leases.DISPATCH_LEASE_MAX_AGE
        db_session.commit()
        assert printer_jobs.reconcile_stranded_dispatches() == 1

        response = client.post(
            f"/api/v1/fleet/queue/{job.id}/resolve-dispatch",
            headers=auth_headers,
            json={"resolution": "did_not_print"},
        )

        assert response.status_code == 200, response.text
        db_session.expire_all()
        assert db_session.exec(select(PrinterDispatchLease)).all() == []

    @pytest.mark.parametrize(
        ("action", "resolution"),
        [("resolve", "cancelled"), ("resolve-dispatch", "did_not_print")],
    )
    def test_only_a_superuser_can_close_its_jobs(
        self,
        client: TestClient,
        db_session: Session,
        unanswered_on_a_deleted_printer: PrintJob,
        action: str,
        resolution: str,
    ) -> None:
        """The grants on a printer end with it."""
        job = unanswered_on_a_deleted_printer
        headers = _user_headers(db_session, "former-operator")
        printer = db_session.get_one(Printer, job.printer_id)
        _grant_printer(db_session, "former-operator", printer, PrinterRole.CONTROL)

        response = client.post(
            f"/api/v1/fleet/queue/{job.id}/{action}",
            headers=headers,
            json={"resolution": resolution},
        )

        assert response.status_code == 404
        assert response.json()["detail"] == "printer_not_found"
        db_session.refresh(job)
        assert job.state is PrintJobState.UPLOADING


class TestResolveActiveJob:
    def test_requires_authentication(self, client: TestClient) -> None:
        response = client.post(
            "/api/v1/fleet/queue/99999/resolve",
            json={"resolution": "failed"},
        )

        assert response.status_code == 401
        assert response.json()["detail"] == "not_authenticated"

    def test_returns_not_found_for_a_missing_job(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        response = client.post(
            "/api/v1/fleet/queue/99999/resolve",
            headers=auth_headers,
            json={"resolution": "failed"},
        )

        assert response.status_code == 404
        assert response.json()["detail"] == "queue_job_not_found"

    def test_marks_a_stale_job_failed(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_printer,
        a_gcode_artifact,
        make_print_job,
    ) -> None:
        printer = make_printer("Resolve failed")
        artifact = a_gcode_artifact("Resolve failed cube")
        job = make_print_job(artifact, printer=printer, state=PrintJobState.PAUSED)

        response = client.post(
            f"/api/v1/fleet/queue/{job.id}/resolve",
            headers=auth_headers,
            json={"resolution": "failed"},
        )

        assert response.status_code == 200, response.text
        assert response.json()["state"] == "failed"
        assert response.json()["error"] == "operator_marked_failed"

    def test_requires_control_access(
        self,
        client: TestClient,
        make_user,
        headers_for,
        grant_printer_role,
        make_printer,
        a_gcode_artifact,
        make_print_job,
    ) -> None:
        printer = make_printer("Resolve permissions")
        artifact = a_gcode_artifact("Resolve permissions cube")
        job = make_print_job(artifact, printer=printer, state=PrintJobState.PAUSED)
        member = make_user("resolve-member")
        member_headers = headers_for(member)
        grant_printer_role(member, printer, PrinterRole.PRINT)

        response = client.post(
            f"/api/v1/fleet/queue/{job.id}/resolve",
            headers=member_headers,
            json={"resolution": "failed"},
        )

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "printer_permission_denied"

    def test_rejects_an_unknown_resolution(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_printer,
        a_gcode_artifact,
        make_print_job,
    ) -> None:
        printer = make_printer("Resolve validation")
        artifact = a_gcode_artifact("Resolve validation cube")
        job = make_print_job(artifact, printer=printer, state=PrintJobState.PAUSED)

        response = client.post(
            f"/api/v1/fleet/queue/{job.id}/resolve",
            headers=auth_headers,
            json={"resolution": "completed"},
        )

        assert response.status_code == 422, response.text

    def test_refuses_a_terminal_job(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_printer,
        a_gcode_artifact,
        make_print_job,
    ) -> None:
        printer = make_printer("Resolve terminal")
        artifact = a_gcode_artifact("Resolve terminal cube")
        job = make_print_job(artifact, printer=printer, state=PrintJobState.COMPLETED)

        response = client.post(
            f"/api/v1/fleet/queue/{job.id}/resolve",
            headers=auth_headers,
            json={"resolution": "failed"},
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "queue_job_not_resolvable"


class TestRetryQueueJob:
    def test_retry_queue_job_404_for_missing_job(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        resp = client.post("/api/v1/fleet/queue/99999/retry", headers=auth_headers)
        assert resp.status_code == 404
        assert resp.json()["detail"] == "queue_job_not_found"

    def test_retry_queue_job_400_when_not_retryable(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        build_printer(
            db_session,
            name="NotRetryable",
            moonraker_url="http://not-retryable",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        ).json()

        resp = client.post(
            f"/api/v1/fleet/queue/{queued['id']}/retry", headers=auth_headers
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "queue_job_not_retryable"

    def test_retry_queue_job_404_when_manual_printer_soft_deleted(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(
            db_session,
            name="RetryPrinterGone",
            moonraker_url="http://retry-printer-gone",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        queued = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={
                "file_id": artifact.id,
                "strategy": "manual",
                "printer_id": printer.id,
            },
        ).json()

        job = db_session.get(PrintJob, queued["id"])
        job.state = PrintJobState.FAILED
        job.retryable = True
        db_session.add(job)
        printer.deleted_at = utcnow()
        db_session.add(printer)
        db_session.commit()

        resp = client.post(
            f"/api/v1/fleet/queue/{queued['id']}/retry", headers=auth_headers
        )

        # _require_queue_job_role validates job.printer_id via printer_rbac before
        # the retry route ever calls fleet.retry_queue_job, so a soft-deleted
        # printer 404s here rather than reaching the service layer.
        assert resp.status_code == 404
        assert resp.json()["detail"] == "printer_not_found"


class TestGetMaintenanceWindows:
    def test_get_maintenance_windows_404_for_missing_printer(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        resp = client.get(
            "/api/v1/fleet/printers/99999/maintenance-windows", headers=auth_headers
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "printer_not_found"

    def test_list_maintenance_windows_returns_created_window(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(
            db_session,
            name="WindowList",
            moonraker_url="http://window-list",
            status=PrinterStatus.READY,
        )
        now = utcnow()
        created = client.post(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-windows",
            headers=auth_headers,
            json={
                "starts_at": now.isoformat(),
                "ends_at": (now + timedelta(minutes=30)).isoformat(),
                "reason": "Cleaning",
            },
        )
        assert created.status_code == 201

        listed = client.get(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-windows",
            headers=auth_headers,
        )
        assert listed.status_code == 200
        assert len(listed.json()) == 1
        assert listed.json()[0]["reason"] == "Cleaning"


class TestPostMaintenanceWindow:
    def test_post_maintenance_window_404_for_missing_printer(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        now = utcnow()
        resp = client.post(
            "/api/v1/fleet/printers/99999/maintenance-windows",
            headers=auth_headers,
            json={
                "starts_at": now.isoformat(),
                "ends_at": (now + timedelta(minutes=30)).isoformat(),
            },
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "printer_not_found"

    @pytest.mark.parametrize(
        ("starts_at", "ends_at", "expected"),
        [
            ("2026-05-01T12:00:00", "2026-05-01T13:00:00Z", 201),
            ("2026-05-01T12:00:00Z", "2026-05-01T12:00:00", 422),
            ("0001-01-01T00:00:00+14:00", "2026-05-01T12:00:00Z", 422),
        ],
        ids=["mixed-offsets", "empty-range", "before-the-calendar"],
    )
    def test_compares_both_bounds_as_utc(
        self,
        app: FastAPI,
        auth_headers: dict[str, str],
        db_session: Session,
        starts_at: str,
        ends_at: str,
        expected: int,
    ) -> None:
        printer = build_printer(db_session)

        resp = TestClient(app, raise_server_exceptions=False).post(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-windows",
            headers=auth_headers,
            json={"starts_at": starts_at, "ends_at": ends_at},
        )

        assert resp.status_code == expected, resp.text


class TestPatchMaintenanceWindow:
    def test_patch_maintenance_window_404_for_missing_window(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(
            db_session,
            name="WindowMissing",
            moonraker_url="http://window-missing",
            status=PrinterStatus.READY,
        )

        resp = client.patch(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-windows/99999",
            headers=auth_headers,
            json={"reason": "Nope"},
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "maintenance_window_not_found"

    def test_patch_maintenance_window_updates_fields(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(
            db_session,
            name="WindowEdit",
            moonraker_url="http://window-edit",
            status=PrinterStatus.READY,
        )
        now = utcnow()
        created = client.post(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-windows",
            headers=auth_headers,
            json={
                "starts_at": now.isoformat(),
                "ends_at": (now + timedelta(minutes=30)).isoformat(),
            },
        ).json()

        resp = client.patch(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-windows/{created['id']}",
            headers=auth_headers,
            json={
                "starts_at": now.isoformat(),
                "ends_at": (now + timedelta(hours=1)).isoformat(),
                "reason": "Extended",
            },
        )
        assert resp.status_code == 200
        assert resp.json()["reason"] == "Extended"

    def test_extends_a_window_by_its_end_alone(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(db_session)
        window = build_printer_maintenance_window(db_session, printer)
        later = utcnow() + timedelta(days=1)

        resp = client.patch(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-windows/{window.id}",
            headers=auth_headers,
            json={"ends_at": later.isoformat()},
        )

        assert resp.status_code == 200, resp.text

    def test_reads_a_partial_edit_in_the_offset_it_was_sent_with(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(db_session)
        window = build_printer_maintenance_window(
            db_session, printer, starts_at=datetime(2026, 5, 1, 12, tzinfo=timezone.utc)
        )
        url = f"/api/v1/fleet/printers/{printer.id}/maintenance-windows/{window.id}"

        too_early = client.patch(
            url, headers=auth_headers, json={"ends_at": "2026-05-01T13:30:00+02:00"}
        )
        moved = client.patch(
            url, headers=auth_headers, json={"starts_at": "2026-05-01T14:30:00+02:00"}
        )

        assert too_early.json()["detail"] == "maintenance_window_invalid"
        assert moved.status_code == 200, moved.text
        db_session.refresh(window)
        assert ensure_utc(window.starts_at) == datetime(
            2026, 5, 1, 12, 30, tzinfo=timezone.utc
        )
        assert ensure_utc(window.ends_at) == datetime(
            2026, 5, 1, 13, tzinfo=timezone.utc
        )

    def test_patch_maintenance_window_invalid_range_404(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(
            db_session,
            name="WindowInvalid",
            moonraker_url="http://window-invalid",
            status=PrinterStatus.READY,
        )
        now = utcnow()
        created = client.post(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-windows",
            headers=auth_headers,
            json={
                "starts_at": now.isoformat(),
                "ends_at": (now + timedelta(minutes=30)).isoformat(),
            },
        ).json()

        resp = client.patch(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-windows/{created['id']}",
            headers=auth_headers,
            json={
                "starts_at": now.isoformat(),
                "ends_at": (now - timedelta(hours=1)).isoformat(),
            },
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "maintenance_window_invalid"


class TestGetMaintenanceLog:
    def test_get_maintenance_log_404_for_missing_printer(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        resp = client.get(
            "/api/v1/fleet/printers/99999/maintenance-log", headers=auth_headers
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "printer_not_found"


_invalid_log_fields = pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("category", " \t", id="blank-category"),
        pytest.param("note", "\n ", id="blank-note"),
        pytest.param("category", "x" * 64 + " ", id="long-category"),
        pytest.param("note", "x" * 4096 + " ", id="long-note"),
        pytest.param("performed_at", "0001-01-01T00:00:00+02:00", id="underflow"),
    ],
)


class TestPostMaintenanceLog:
    @pytest.mark.parametrize(
        "performed_at",
        ["2025-01-02T00:15:00.123456+02:00", "2025-01-01T22:15:00.123456"],
    )
    def test_records_the_utc_instant(
        self, client, auth_headers, db_session, performed_at
    ):
        printer = build_printer(db_session)
        url = f"/api/v1/fleet/printers/{printer.id}/maintenance-log"
        response = client.post(
            url,
            headers=auth_headers,
            json={
                "category": "x" * 64,
                "note": "n" * 4096,
                "performed_at": performed_at,
            },
        )

        assert response.status_code == 201, response.text
        assert response.json()["performed_at"] == "2025-01-01T22:15:00.123456Z"
        [saved] = client.get(url, headers=auth_headers).json()
        assert saved == response.json()

    @_invalid_log_fields
    def test_rejects_invalid_entries_without_writing(
        self, client, auth_headers, db_session, field, value
    ):
        printer = build_printer(db_session)
        url = f"/api/v1/fleet/printers/{printer.id}/maintenance-log"
        payload = {"category": "service", "note": "cleaned"}
        payload[field] = value

        response = client.post(url, headers=auth_headers, json=payload)

        assert response.status_code == 422, response.text
        assert client.get(url, headers=auth_headers).json() == []

    def test_post_maintenance_log_404_for_missing_printer(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        resp = client.post(
            "/api/v1/fleet/printers/99999/maintenance-log",
            headers=auth_headers,
            json={"category": "nozzle", "note": "test"},
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "printer_not_found"


class TestPatchMaintenanceLog:
    def test_updates_the_utc_instant(self, client, auth_headers, db_session):
        printer = build_printer(db_session)
        log = build_printer_maintenance_log(db_session, printer)
        url = f"/api/v1/fleet/printers/{printer.id}/maintenance-log"

        response = client.patch(
            f"{url}/{log.id}",
            headers=auth_headers,
            json={"performed_at": "2025-01-02T00:15:00.123456+02:00"},
        )

        assert response.status_code == 200, response.text
        assert response.json()["performed_at"] == "2025-01-01T22:15:00.123456Z"
        [saved] = client.get(url, headers=auth_headers).json()
        assert saved == response.json()

    @_invalid_log_fields
    def test_rejects_invalid_edits_atomically(
        self, client, auth_headers, db_session, field, value
    ):
        printer = build_printer(db_session)
        log = build_printer_maintenance_log(db_session, printer)
        url = f"/api/v1/fleet/printers/{printer.id}/maintenance-log"
        before = client.get(url, headers=auth_headers).json()
        assert before[0]["id"] == log.id

        response = client.patch(
            f"{url}/{log.id}",
            headers=auth_headers,
            json={field: value, "counter_value": 5},
        )

        assert response.status_code == 422, response.text
        assert client.get(url, headers=auth_headers).json() == before

    def test_patch_maintenance_log_404_for_missing_log(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(
            db_session,
            name="LogMissing",
            moonraker_url="http://log-missing",
            status=PrinterStatus.READY,
        )

        resp = client.patch(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-log/99999",
            headers=auth_headers,
            json={"note": "Nope"},
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "maintenance_log_not_found"

    def test_refuses_to_clear_a_required_field(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(db_session)
        log = build_printer_maintenance_log(db_session, printer)

        resp = client.patch(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-log/{log.id}",
            headers=auth_headers,
            json={"performed_at": None},
        )

        assert resp.status_code == 422, resp.text

    @pytest.mark.parametrize("field", ["performed_at", "category", "note"])
    def test_keeps_the_record_when_clearing_is_refused(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        field: str,
    ) -> None:
        printer = build_printer(db_session)
        log = build_printer_maintenance_log(db_session, printer)
        before = getattr(log, field)

        resp = client.patch(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-log/{log.id}",
            headers=auth_headers,
            json={field: None, "counter_value": 5},
        )

        assert resp.status_code == 422, resp.text
        db_session.refresh(log)
        assert getattr(log, field) == before
        assert log.counter_value is None

    def test_clears_the_optional_counter(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(db_session)
        log = build_printer_maintenance_log(
            db_session, printer, counter_value=5, counter_unit="h"
        )

        resp = client.patch(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-log/{log.id}",
            headers=auth_headers,
            json={"counter_value": None, "counter_unit": None},
        )

        assert resp.status_code == 200, resp.text
        assert (resp.json()["counter_value"], resp.json()["counter_unit"]) == (
            None,
            None,
        )
        assert resp.json()["note"] == log.note


class TestPrinter:
    def test_patch_routing_404_for_missing_printer(
        self, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        resp = client.patch(
            "/api/v1/fleet/printers/99999/routing",
            headers=auth_headers,
            json={"is_default": True},
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "printer_not_found"

    def test_enqueue_manual_strategy_unknown_printer_404(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        artifact = a_gcode_artifact(db_session, "Queue cube")
        resp = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "manual", "printer_id": 99999},
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "printer_not_found"

    def test_enqueue_default_strategy_without_default_printer_is_blocked(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        build_printer(
            db_session,
            name="NoDefault",
            moonraker_url="http://no-default",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")

        resp = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "default"},
        )
        assert resp.status_code == 201
        assert resp.json()["printer_id"] is None
        assert resp.json()["blocked_reason"] == "default_printer_missing"


class TestFleet:
    def test_unassigned_queue_is_visible_to_admins_before_printer_registration(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
    ) -> None:
        artifact = a_gcode_artifact(db_session, "First farm job")
        job = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        )
        assert job.status_code == 201
        queue = client.get("/api/v1/fleet/queue", headers=auth_headers).json()
        assert [(row["id"], row["blocked_reason"]) for row in queue] == [
            (job.json()["id"], "no_eligible_printer")
        ]
        summary = client.get("/api/v1/fleet/summary", headers=auth_headers).json()
        assert (
            summary["total_printers"],
            summary["queued_jobs"],
            summary["attention_jobs"],
        ) == (0, 1, 1)

    def test_printer_view_grant_excludes_unassigned_work(
        self,
        client: TestClient,
        db_session: Session,
        make_user: MakeUser,
        headers_for: HeadersFor,
    ) -> None:
        viewer = make_user()
        printer = build_printer(db_session)
        grant_printer_role(db_session, viewer, printer, PrinterRole.VIEW)
        artifact = a_gcode_artifact(db_session, "Scoped queue")
        assigned = build_print_job(db_session, artifact, printer=printer)
        build_print_job(db_session, artifact, blocked_reason="no_eligible_printer")
        headers = headers_for(viewer, scope="read")
        jobs = client.get("/api/v1/fleet/queue", headers=headers).json()
        assert [job["id"] for job in jobs] == [assigned.id]
        totals = client.get("/api/v1/fleet/summary", headers=headers).json()
        assert (totals["queued_jobs"], totals["attention_jobs"]) == (1, 0)

    def test_summary_names_a_live_print_from_the_granted_printer_cache(
        self,
        client: TestClient,
        db_session: Session,
        make_printer: MakePrinter,
        make_user: MakeUser,
        headers_for: HeadersFor,
    ) -> None:
        visible = make_printer("Granted", status=PrinterStatus.PRINTING)
        hidden = make_printer("Private", status=PrinterStatus.PRINTING)
        assert visible.id is not None and hidden.id is not None
        viewer = make_user()
        grant_printer_role(db_session, viewer, visible, PrinterRole.VIEW)
        record_observation(
            db_session,
            visible,
            {
                "print_stats": {
                    "state": "printing",
                    "filename": "Calibration/bed.gcode",
                    "remaining_minutes": 3,
                },
                "virtual_sdcard": {"progress": 0.45},
            },
        )
        record_observation(
            db_session,
            hidden,
            {"print_stats": {"state": "printing", "filename": "private.gcode"}},
        )

        response = client.get(
            "/api/v1/fleet/summary", headers=headers_for(viewer, scope="read")
        )

        assert response.status_code == 200, response.text
        rows = response.json()["printers"]
        assert [row["printer_id"] for row in rows] == [visible.id]
        assert rows[0]["current_job_name"] == "Calibration/bed.gcode"
        assert rows[0]["current_job_id"] is None
        assert rows[0]["progress"] == 0.45
        assert rows[0]["remaining_minutes"] == 3

    def test_summary_projects_only_granted_printer_readings_from_the_cache(
        self,
        client: TestClient,
        db_session: Session,
        make_printer: MakePrinter,
        make_user: MakeUser,
        headers_for: HeadersFor,
        sql_statements: StatementLog,
    ) -> None:
        visible = make_printer("Granted printer")
        hidden = make_printer("Private printer")
        assert visible.id is not None and hidden.id is not None
        viewer = make_user()
        grant_printer_role(db_session, viewer, visible, PrinterRole.VIEW)
        headers = headers_for(viewer, scope="read")
        record_observation(
            db_session,
            visible,
            {
                "extruder": {"temperature": 72.5, "target": 0},
                "heater_bed": {"temperature": 0, "target": 60},
                "fan": {"speed": 0},
                "print_stats": {"filename": "private-provider-file.gcode"},
            },
        )
        record_observation(db_session, hidden, {"extruder": {"temperature": 257}})

        with sql_statements.recording():
            response = client.get("/api/v1/fleet/summary", headers=headers)

        assert response.status_code == 200, response.text
        rows = response.json()["printers"]
        assert [row["printer_id"] for row in rows] == [visible.id]
        assert rows[0]["telemetry"] == {
            "nozzle_c": 72.5,
            "bed_c": 0.0,
            "part_fan_speed": 0.0,
        }
        assert "private-provider-file.gcode" not in response.text
        assert all(
            query.sql.startswith("SELECT") for query in sql_statements.statements
        )

        record_observation(db_session, visible, {"fan": {"speed": 0.6}})
        refreshed = client.get("/api/v1/fleet/summary", headers=headers)
        assert refreshed.json()["printers"][0]["telemetry"]["part_fan_speed"] == 0.6

    def test_summary_omits_unavailable_readings(
        self,
        db_session: Session,
        client: TestClient,
        auth_headers: dict[str, str],
        make_printer: MakePrinter,
    ) -> None:
        sparse = make_printer("Sparse")
        offline = make_printer("Offline", status=PrinterStatus.OFFLINE)
        shutdown = make_printer("Shutdown")
        no_readings = make_printer("No sensor data")
        uncached = make_printer("Uncached")
        assert sparse.id is not None and offline.id is not None
        assert shutdown.id is not None and no_readings.id is not None
        record_observation(
            db_session,
            sparse,
            {
                "extruder": {"target": 210},
                "heater_bed": {"temperature": 45},
                "fan": {"speed": -0.1},
            },
        )
        record_observation(db_session, offline, {"extruder": {"temperature": 25}})
        record_observation(
            db_session,
            shutdown,
            {
                "webhooks": {"state": "shutdown"},
                "extruder": {"temperature": 35},
            },
        )
        record_observation(
            db_session,
            no_readings,
            {
                "extruder": {"temperature": float("nan")},
                "heater_bed": {"temperature": False},
            },
        )

        response = client.get("/api/v1/fleet/summary", headers=auth_headers)

        assert response.status_code == 200, response.text
        assert {
            row["printer_id"]: row["telemetry"] for row in response.json()["printers"]
        } == {
            sparse.id: {"nozzle_c": None, "bed_c": 45.0, "part_fan_speed": None},
            offline.id: None,
            shutdown.id: None,
            no_readings.id: None,
            uncached.id: None,
        }

    def test_summary_preserves_the_identity_of_each_loaded_slot(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(db_session)
        build_material_slot(db_session, printer, slot_key="red", color_hex="#D42C2C")
        build_material_slot(
            db_session,
            printer,
            slot_key="duplicate",
            label="Right · rear",
            material_type="PETG",
            material_brand="Prusament",
            spool_filament_id=34,
            color_hex="#D42C2C",
        )
        build_material_slot(
            db_session, printer, slot_key="empty", color_hex="#333333", state="empty"
        )
        build_material_slot(db_session, printer, slot_key="colorless")

        response = client.get("/api/v1/fleet/summary", headers=auth_headers)

        assert response.status_code == 200
        slots = response.json()["printers"][0]["loaded_material_slots"]
        assert {
            row["slot_key"]: (
                row["label"],
                row["material_type"],
                row["material_brand"],
                row["spool_filament_id"],
                row["color_hex"],
            )
            for row in slots
        } == {
            "red": ("red", "PLA", None, None, "#D42C2C"),
            "duplicate": ("Right · rear", "PETG", "Prusament", 34, "#D42C2C"),
            "colorless": ("colorless", "PLA", None, None, None),
        }

    def test_summary_names_the_spool_loaded_in_each_slot(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(db_session)
        build_material_slot(
            db_session,
            printer,
            slot_key="tracked",
            spool_id=7,
            spool_name="Galaxy Black",
            remain_percent=42.5,
        )
        # AMS trays report -1 for an unknown fill level; the card gets no value.
        build_material_slot(
            db_session, printer, slot_key="unknown-fill", remain_percent=-1.0
        )
        build_material_slot(db_session, printer, slot_key="untracked")

        response = client.get("/api/v1/fleet/summary", headers=auth_headers)

        assert response.status_code == 200, response.text
        slots = response.json()["printers"][0]["loaded_material_slots"]
        assert {
            row["slot_key"]: (row["spool_id"], row["spool_name"], row["remain_percent"])
            for row in slots
        } == {
            "tracked": (7, "Galaxy Black", 42.5),
            "unknown-fill": (None, None, None),
            "untracked": (None, None, None),
        }

    def test_summary_reports_the_latest_power_of_the_bound_outlet(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(db_session)
        assert printer.id is not None
        meter = Meter(db_session, printer.id)
        binding = meter.bind()
        now = utcnow().replace(microsecond=0)
        meter.reading(
            binding, now - timedelta(minutes=2), 9_100, quantity=Quantity.POWER
        )
        meter.reading(
            binding, now - timedelta(seconds=30), 163_500, quantity=Quantity.POWER
        )
        # A newer energy counter sample is not a power reading.
        meter.reading(binding, now, 48_210_000, quantity=Quantity.ENERGY)
        db_session.commit()

        response = client.get("/api/v1/fleet/summary", headers=auth_headers)

        assert response.status_code == 200, response.text
        assert response.json()["printers"][0]["power"] == {
            "connection_name": "Private meter",
            "health": "connected",
            "watts": 163.5,
            "observed_at": (now - timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }

    def test_summary_withholds_power_older_than_ten_minutes(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(db_session)
        assert printer.id is not None
        meter = Meter(db_session, printer.id)
        binding = meter.bind()
        meter.reading(
            binding, utcnow() - timedelta(minutes=11), 9_100, quantity=Quantity.POWER
        )
        db_session.commit()

        response = client.get("/api/v1/fleet/summary", headers=auth_headers)

        power = response.json()["printers"][0]["power"]
        assert (power["connection_name"], power["watts"], power["observed_at"]) == (
            "Private meter",
            None,
            None,
        )

    def test_summary_has_no_power_for_a_printer_without_a_current_outlet(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        unbound = build_printer(db_session, name="Unbound")
        retired = build_printer(db_session, name="Retired outlet")
        assert retired.id is not None
        Meter(db_session, retired.id).bind(end=utcnow())
        db_session.commit()

        response = client.get("/api/v1/fleet/summary", headers=auth_headers)

        assert {row["name"]: row["power"] for row in response.json()["printers"]} == {
            unbound.name: None,
            retired.name: None,
        }

    def test_summarises_every_state_that_makes_a_printer_unavailable(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
    ) -> None:
        printer = build_printer(
            db_session,
            name="Summary",
            moonraker_url="http://summary",
            status=PrinterStatus.READY,
            drain_mode=True,
        )
        now = utcnow()
        client.post(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-windows",
            headers=auth_headers,
            json={
                "starts_at": (now - timedelta(minutes=1)).isoformat(),
                "ends_at": (now + timedelta(minutes=10)).isoformat(),
            },
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={
                "file_id": artifact.id,
                "strategy": "manual",
                "printer_id": printer.id,
            },
        )
        build_print_job(
            db_session,
            artifact,
            printer_id=printer.id,
            remote_filename="absorbed.gcode",
            state=PrintJobState.PRINTING,
            source="external",
            dedupe_absorbed_at=utcnow(),
            dedupe_survivor_id=1,
        )
        from app.modules.printing.fleet import _active_counts, build_routing_snapshot

        assert build_routing_snapshot(db_session).active_counts == {printer.id: 1}
        assert _active_counts(db_session) == {printer.id: 1}

        summary = client.get("/api/v1/fleet/summary", headers=auth_headers)

        assert summary.status_code == 200
        payload = summary.json()
        assert {
            key: payload[key]
            for key in (
                "total_printers",
                "queued_jobs",
                "active_jobs",
                "draining_printers",
                "maintenance_printers",
                "attention_jobs",
            )
        } == {
            "total_printers": 1,
            "queued_jobs": 1,
            "active_jobs": 0,
            "draining_printers": 1,
            "maintenance_printers": 1,
            "attention_jobs": 1,
        }
        assert payload["printers"] == [
            {
                "printer_id": printer.id,
                "name": "Summary",
                "status": "ready",
                "progress": None,
                "remaining_minutes": None,
                "group": None,
                "loaded_slots": [],
                "loaded_material_slots": [],
                "power": None,
                "telemetry": None,
                "nozzle_diameter_mm": None,
                "current_job_id": None,
                "current_job_name": None,
                "current_priority": None,
                "next_job_id": payload["printers"][0]["next_job_id"],
                "next_job_name": payload["printers"][0]["next_job_name"],
                "next_priority": "normal",
                "next_start_at": None,
                "drain_mode": True,
                "maintenance": True,
                "failure_suspected": False,
                "pending_operator_release": False,
            }
        ]

    def test_fleet_enqueue_nudges_the_dispatcher(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        monkeypatch,
    ) -> None:
        import app.modules.work as work

        build_printer(
            db_session,
            name="Wake",
            moonraker_url="http://wake",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        nudged: list[str] = []
        monkeypatch.setattr(work, "nudge", lambda name, **_: nudged.append(name))

        response = client.post(
            "/api/v1/fleet/queue",
            headers=auth_headers,
            json={"file_id": artifact.id, "strategy": "least_busy"},
        )

        assert response.status_code == 201
        assert nudged == [JobKind.PRINTING_DISPATCH]

    def test_patch_routing_maps_fleet_error_to_404(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        monkeypatch,
    ) -> None:
        printer = build_printer(
            db_session,
            name="RoutingRace",
            moonraker_url="http://routing-race",
            status=PrinterStatus.READY,
        )

        def _raise(*_args, **_kwargs):
            raise fleet.FleetError("printer_not_found")

        monkeypatch.setattr(fleet, "update_routing", _raise)

        resp = client.patch(
            f"/api/v1/fleet/printers/{printer.id}/routing",
            headers=auth_headers,
            json={"is_default": True},
        )

        assert resp.status_code == 404
        assert resp.json()["detail"] == "printer_not_found"

    def test_maps_a_fleet_error_from_the_maintenance_routes_to_a_404(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        monkeypatch,
    ) -> None:
        printer = build_printer(
            db_session,
            name="MaintenanceRace",
            moonraker_url="http://maintenance-race",
            status=PrinterStatus.READY,
        )
        now = utcnow()

        def _raise(*_args, **_kwargs):
            raise fleet.FleetError("printer_not_found")

        monkeypatch.setattr(maintenance, "list_maintenance_windows", _raise)
        resp = client.get(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-windows",
            headers=auth_headers,
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "printer_not_found"

        monkeypatch.setattr(maintenance, "create_maintenance_window", _raise)
        resp = client.post(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-windows",
            headers=auth_headers,
            json={
                "starts_at": now.isoformat(),
                "ends_at": (now + timedelta(minutes=5)).isoformat(),
            },
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "printer_not_found"

        monkeypatch.setattr(maintenance, "list_maintenance_log", _raise)
        resp = client.get(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-log", headers=auth_headers
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "printer_not_found"

        monkeypatch.setattr(maintenance, "create_maintenance_log", _raise)
        resp = client.post(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-log",
            headers=auth_headers,
            json={"category": "nozzle", "note": "test"},
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "printer_not_found"


class TestFleetOverview:
    """The Workshop sees bounded Fleet rows under independent grants.

    A focused queue result must still be actionable when opened, and
    live telemetry can be shown when a job or its Model cannot.
    """

    def test_overview_redacts_private_models(
        self,
        client,
        db_session,
        make_printer,
        make_user,
        headers_for,
        grant_printer_role,
    ):
        viewer = make_user()
        printer = make_printer()
        grant_printer_role(viewer, printer, PrinterRole.PRINT)
        collection = build_collection(db_session)
        model = build_model(
            db_session, name="Private design", collection_id=collection.id
        )
        artifact = build_file(db_session, model, filename="private-design.gcode")
        job = build_print_job(
            db_session, artifact, printer=printer, blocked_reason="printer_busy"
        )

        response = client.get("/api/v1/fleet/overview", headers=headers_for(viewer))

        assert response.status_code == 200
        assert response.json()["attention"][0]["job"] == {
            "id": job.id,
            "state": "queued",
            "model": None,
            "start_at": None,
        }
        assert "private-design" not in response.text
        assert "Private design" not in response.text

    def test_focus_respects_current_collection_authority(
        self,
        client,
        db_session,
        make_printer,
        make_user,
        headers_for,
        grant_printer_role,
    ):
        viewer = make_user()
        printer = make_printer()
        grant_printer_role(viewer, printer, PrinterRole.PRINT)
        collection = build_collection(db_session)
        model = build_model(
            db_session, name="Private design", collection_id=collection.id
        )
        artifact = build_file(db_session, model, filename="private-design.gcode")
        job = build_print_job(
            db_session, artifact, printer=printer, blocked_reason="printer_busy"
        )

        response = client.get(
            f"/api/v1/fleet/queue?focus_job_id={job.id}", headers=headers_for(viewer)
        )

        assert response.status_code == 200
        assert response.json() == []

    @pytest.mark.parametrize(
        ("role", "expected"),
        [
            (PrinterRole.VIEW, ["error", "paused"]),
            (PrinterRole.PRINT, ["error", "paused", "pending_release", "blocked"]),
            (
                PrinterRole.CONTROL,
                [
                    "dispatch_outcome_unknown",
                    "error",
                    "paused",
                    "pending_release",
                    "blocked",
                ],
            ),
        ],
    )
    def test_overview_matches_printer_action_roles(
        self,
        client,
        db_session,
        make_printer,
        make_user,
        headers_for,
        grant_printer_role,
        role,
        expected,
    ):
        viewer = make_user()
        printer = make_printer(status=PrinterStatus.PAUSED)
        errored = make_printer(status=PrinterStatus.ERROR)
        make_printer(status=PrinterStatus.ERROR)
        grant_printer_role(viewer, printer, role)
        grant_printer_role(viewer, errored, role)
        model = build_model(db_session)
        artifact = build_file(db_session, model)
        build_print_job(
            db_session, artifact, printer=printer, blocked_reason="printer_busy"
        )
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.COMPLETED,
            operator_gate_state=OperatorGateState.PENDING,
        )
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.FAILED,
            error="dispatch_outcome_unknown",
        )
        build_print_job(db_session, artifact, blocked_reason="no_eligible_printer")

        response = client.get("/api/v1/fleet/overview", headers=headers_for(viewer))

        assert response.status_code == 200
        assert [row["kind"] for row in response.json()["attention"]] == expected
        assert response.json()["attention"][0]["updated_at"].endswith("Z")
        assert {row["printer"]["id"] for row in response.json()["attention"]} == {
            printer.id,
            errored.id,
        }

    @pytest.mark.parametrize("deleted", [None, "file", "model"])
    def test_overview_resolves_only_live_authorized_model_references(
        self,
        client,
        db_session,
        make_printer,
        make_user,
        headers_for,
        grant_printer_role,
        grant_role,
        make_model_cover,
        deleted,
    ):
        viewer = make_user()
        printer = make_printer()
        grant_printer_role(viewer, printer, PrinterRole.PRINT)
        collection = build_collection(db_session)
        grant_role(viewer, collection, CollectionRole.VIEW, include_descendants=True)
        child = build_collection(db_session, "Child", parent=collection)
        model = build_model(
            db_session,
            name="Shared cover",
            collection=child,
            trashed=deleted == "model",
        )
        make_model_cover(model, filename="cover.webp")
        artifact = build_file(db_session, model, trashed=deleted == "file")
        job = build_print_job(
            db_session, artifact, printer=printer, blocked_reason="printer_busy"
        )

        response = client.get("/api/v1/fleet/overview", headers=headers_for(viewer))

        expected = (
            None
            if deleted
            else {
                "id": model.id,
                "name": model.name,
                "thumbnail_url": f"/api/v1/models/{model.id}/cover/content?v=cover.webp&size=thumbnail",
            }
        )
        assert response.json()["attention"][0]["job"] == {
            "id": job.id,
            "state": "queued",
            "model": expected,
            "start_at": None,
        }

    def test_overview_selects_next_assigned_entry(
        self,
        client,
        db_session,
        make_printer,
        auth_headers,
    ):
        printer = make_printer(status=PrinterStatus.PRINTING)
        artifact = build_file(db_session, build_model(db_session))
        timestamp = utcnow()
        build_print_job(db_session, artifact, printer=printer, queue_position=1)
        first = build_print_job(
            db_session,
            artifact,
            printer=printer,
            priority=JobPriority.RUSH,
            queue_position=2,
            created_at=timestamp,
        )
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            priority=JobPriority.RUSH,
            queue_position=2,
            created_at=timestamp,
        )
        build_print_job(
            db_session, artifact, priority=JobPriority.RUSH, queue_position=1
        )

        body = client.get("/api/v1/fleet/overview", headers=auth_headers).json()

        assert body["running"][0]["next_job"]["id"] == first.id

    def test_overview_bounds_visible_sections(
        self,
        client,
        db_session,
        make_printer,
        auth_headers,
    ):
        timestamp = utcnow()
        artifact = build_file(db_session, build_model(db_session))
        running = [
            make_printer(status=PrinterStatus.PRINTING, updated_at=timestamp)
            for _ in range(7)
        ]
        blocked = [
            build_print_job(
                db_session,
                artifact,
                printer=running[0],
                blocked_reason="printer_busy",
                updated_at=timestamp,
            )
            for _ in range(7)
        ]
        endpoint = "/api/v1/fleet/overview"
        with StatementLog().recording() as before:
            initial = client.get(endpoint, headers=auth_headers).json()
        for _ in range(25):
            build_print_job(
                db_session, artifact, state=PrintJobState.COMPLETED, printer=running[0]
            )
        with StatementLog().recording() as after:
            loaded = client.get(endpoint, headers=auth_headers).json()

        assert loaded == initial
        assert [row["printer"]["id"] for row in loaded["running"]] == [
            row.id for row in running[:6]
        ]
        assert [row["job"]["id"] for row in loaded["attention"]] == [
            row.id for row in blocked[:0:-1]
        ]
        assert after.count == before.count
        assert after.max_bound_parameters == before.max_bound_parameters

    def test_overview_keeps_unobserved_telemetry_null(
        self,
        db_session,
        client,
        make_printer,
        auth_headers,
    ):
        printer = make_printer(status=PrinterStatus.PRINTING)
        record_observation(
            db_session,
            printer,
            {
                "print_stats": {
                    "state": "printing",
                    "filename": "old.gcode",
                    "remaining_minutes": 5,
                },
                "virtual_sdcard": {"progress": 0.32},
            },
        )
        row = client.get("/api/v1/fleet/overview", headers=auth_headers).json()[
            "running"
        ][0]

        assert row["observed_at"] is None
        assert row["progress"] is None
        assert row["estimated_finish_at"] is None
        assert row["current_job"] is None

    def test_overview_anchors_provider_estimate_at_observation(
        self,
        app,
        client,
        db_session,
        make_printer,
        auth_headers,
    ):
        printer = make_printer()
        artifact = build_file(db_session, build_model(db_session), filename="run.gcode")
        job = build_print_job(
            db_session, artifact, printer=printer, state=PrintJobState.STARTED
        )
        hub = app.state.printer_hub

        async def report():
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {
                        "state": "printing",
                        "filename": "run.gcode",
                        "remaining_minutes": 4,
                    },
                    "virtual_sdcard": {"progress": 0.3},
                },
            )
            await hub._handle_status(printer.id, {"extruder": {"temperature": 200}})

        asyncio.run(report())
        observation = hub.live_print_observations[printer.id]
        row = client.get("/api/v1/fleet/overview", headers=auth_headers).json()[
            "running"
        ][0]

        assert row["current_job"]["id"] == job.id
        assert row["progress"] == 0.3
        assert datetime.fromisoformat(row["estimated_finish_at"]) == (
            observation.observed_at + timedelta(minutes=4)
        )

    def test_overview_expires_estimate_when_run_changes(
        self,
        app,
        client,
        make_printer,
        auth_headers,
    ):
        printer = make_printer()
        hub = app.state.printer_hub

        async def report():
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {
                        "state": "printing",
                        "filename": "same.gcode",
                        "run_id": "previous",
                        "remaining_minutes": 4,
                    },
                    "virtual_sdcard": {"progress": 0.3},
                },
            )
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {
                        "state": "printing",
                        "filename": "same.gcode",
                        "run_id": "next",
                    },
                },
            )

        asyncio.run(report())

        row = client.get("/api/v1/fleet/overview", headers=auth_headers).json()[
            "running"
        ][0]

        assert row["progress"] is None
        assert row["estimated_finish_at"] is None

    @pytest.mark.parametrize(
        ("state", "role", "options", "visible"),
        [
            (
                PrintJobState.COMPLETED,
                PrinterRole.PRINT,
                {"operator_gate_state": OperatorGateState.PENDING},
                True,
            ),
            (
                PrintJobState.FAILED,
                PrinterRole.CONTROL,
                {"error": "dispatch_outcome_unknown"},
                True,
            ),
            (
                PrintJobState.FAILED,
                PrinterRole.PRINT,
                {"error": "dispatch_outcome_unknown"},
                False,
            ),
            (
                PrintJobState.FAILED,
                PrinterRole.CONTROL,
                {"error": "operator_confirmed_not_printed"},
                False,
            ),
            (
                PrintJobState.COMPLETED,
                PrinterRole.VIEW,
                {"operator_gate_state": OperatorGateState.PENDING},
                False,
            ),
            (
                PrintJobState.QUEUED,
                PrinterRole.PRINT,
                {"blocked_reason": "printer_busy"},
                True,
            ),
            (PrintJobState.QUEUED, PrinterRole.PRINT, {}, False),
        ],
    )
    def test_queue_focus_only_returns_actionable_job(
        self,
        client,
        db_session,
        make_printer,
        make_user,
        headers_for,
        grant_printer_role,
        grant_role,
        state,
        role,
        options,
        visible,
    ):
        member = make_user()
        printer = make_printer()
        grant_printer_role(member, printer, role)
        collection = build_collection(db_session)
        grant_role(member, collection, CollectionRole.VIEW)
        artifact = build_file(
            db_session, build_model(db_session, collection_id=collection.id)
        )
        target = build_print_job(
            db_session, artifact, printer=printer, state=state, **options
        )
        build_print_job(db_session, artifact, printer=printer)

        response = client.get(
            f"/api/v1/fleet/queue?focus_job_id={target.id}&history_limit=0",
            headers=headers_for(member),
        )

        assert response.status_code == 200
        assert [job["id"] for job in response.json()] == (
            [target.id] if visible else []
        )

    @pytest.mark.parametrize(
        "focus", ["0", "-1", "invalid", "2147483648", "9223372036854775808"]
    )
    def test_queue_focus_validates_identity(self, client, auth_headers, focus):
        response = client.get(
            f"/api/v1/fleet/queue?focus_job_id={focus}", headers=auth_headers
        )

        assert response.status_code == 422

    @pytest.mark.parametrize(
        "endpoint", ["/api/v1/fleet/overview", "/api/v1/inbox/attention"]
    )
    def test_overview_requires_authentication(self, client, endpoint):
        assert client.get(endpoint).status_code == 401

    @pytest.mark.parametrize("remaining_minutes", [None, -1, "8", True, float("inf")])
    def test_overview_clears_an_invalid_estimate(
        self, app, client, make_printer, auth_headers, remaining_minutes
    ):
        printer = make_printer()
        hub = app.state.printer_hub

        async def report():
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {
                        "state": "printing",
                        "filename": "run.gcode",
                        "remaining_minutes": 5,
                    },
                },
            )
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {"remaining_minutes": remaining_minutes},
                },
            )

        asyncio.run(report())
        row = client.get("/api/v1/fleet/overview", headers=auth_headers).json()[
            "running"
        ][0]

        assert row["estimated_finish_at"] is None

    def test_overview_drops_telemetry_after_reconnection(
        self, app, client, make_printer, auth_headers
    ):
        printer = make_printer()
        hub = app.state.printer_hub

        async def report():
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {
                        "state": "printing",
                        "filename": "run.gcode",
                        "remaining_minutes": 5,
                    },
                    "virtual_sdcard": {"progress": 0.3},
                },
            )
            await hub._provider_offline(printer.id, "connection_lost")
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {"state": "printing", "filename": "run.gcode"},
                },
            )

        asyncio.run(report())
        row = client.get("/api/v1/fleet/overview", headers=auth_headers).json()[
            "running"
        ][0]

        assert row["progress"] is None
        assert row["estimated_finish_at"] is None

    def test_overview_reports_empty_vault(self, client, auth_headers):
        response = client.get("/api/v1/fleet/overview", headers=auth_headers)

        assert response.json() == {
            "has_printers": False,
            "attention": [],
            "running": [],
        }

    def test_overview_focuses_an_admins_unassigned_blocked_job(
        self,
        client,
        db_session,
        auth_headers,
        make_user,
        headers_for,
    ):
        artifact = build_file(db_session, build_model(db_session))
        job = build_print_job(
            db_session, artifact, blocked_reason="no_eligible_printer"
        )

        response = client.get(
            f"/api/v1/fleet/queue?focus_job_id={job.id}", headers=auth_headers
        )

        assert [row["id"] for row in response.json()] == [job.id]
        restricted = client.get(
            f"/api/v1/fleet/queue?focus_job_id={job.id}",
            headers=headers_for(make_user()),
        )
        assert restricted.json() == []

    @pytest.mark.parametrize("role", [PrinterRole.VIEW, PrinterRole.PRINT])
    def test_overview_exposes_printer_telemetry_without_private_job_metadata(
        self,
        app,
        client,
        db_session,
        make_printer,
        make_user,
        headers_for,
        grant_printer_role,
        role,
    ):
        viewer = make_user()
        printer = make_printer()
        grant_printer_role(viewer, printer, role)
        collection = build_collection(db_session)
        model = build_model(db_session, name="Private design", collection=collection)
        artifact = build_file(db_session, model, filename="private-design.gcode")
        current = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.STARTED,
            provider_job_id="current-run",
        )
        upcoming = build_print_job(
            db_session,
            artifact,
            printer=printer,
            remote_filename="next-private.gcode",
            provider_job_id="future-run",
        )
        hub = app.state.printer_hub

        asyncio.run(
            hub._handle_status(
                printer.id,
                {
                    "print_stats": {
                        "state": "printing",
                        "filename": "private-design.gcode",
                        "run_id": "current-run",
                        "remaining_minutes": 5,
                    },
                    "virtual_sdcard": {"progress": 0.3},
                },
            )
        )
        response = client.get("/api/v1/fleet/overview", headers=headers_for(viewer))

        assert response.status_code == 200
        row = response.json()["running"][0]
        assert row["progress"] == 0.3
        assert row["current_job"] == (
            {"id": current.id, "state": "printing", "model": None, "start_at": None}
            if role is PrinterRole.PRINT
            else None
        )
        assert row["next_job"] == (
            {"id": upcoming.id, "state": "queued", "model": None, "start_at": None}
            if role is PrinterRole.PRINT
            else None
        )
        assert "private-design" not in response.text
        assert "Private design" not in response.text

    def test_overview_surfaces_material_feed_holds(
        self, client, db_session, make_printer, auth_headers
    ):
        printer = make_printer()
        artifact = build_file(db_session, build_model(db_session))
        job = build_print_job(
            db_session, artifact, printer=printer, hold_reason=FeedHoldReason.SLOT_EMPTY
        )

        response = client.get("/api/v1/fleet/overview", headers=auth_headers)

        assert response.status_code == 200
        assert [
            (row["kind"], row["job"]["id"]) for row in response.json()["attention"]
        ] == [("blocked", job.id)]

    @pytest.mark.parametrize(
        ("status", "reason"),
        [
            (PrinterStatus.PRINTING, "printer_unavailable"),
            (PrinterStatus.PAUSED, "default_printer_unavailable"),
        ],
    )
    def test_overview_keeps_routine_waiting_in_next(
        self, client, db_session, make_printer, auth_headers, status, reason
    ):
        printer = make_printer(status=status)
        artifact = build_file(db_session, build_model(db_session))
        waiting = build_print_job(
            db_session, artifact, printer=printer, blocked_reason=reason
        )

        overview = client.get("/api/v1/fleet/overview", headers=auth_headers).json()

        assert overview["running"][0]["next_job"]["id"] == waiting.id
        assert all(row["kind"] != "blocked" for row in overview["attention"])

    def test_queue_focus_excludes_routine_waiting(
        self, client, db_session, make_printer, auth_headers
    ):
        printer = make_printer(status=PrinterStatus.PRINTING)
        artifact = build_file(db_session, build_model(db_session))
        waiting = build_print_job(
            db_session, artifact, printer=printer, blocked_reason="printer_unavailable"
        )

        response = client.get(
            f"/api/v1/fleet/queue?focus_job_id={waiting.id}", headers=auth_headers
        )

        assert response.json() == []

    def test_overview_stops_running_a_print_after_controller_shutdown(
        self, app, client, make_printer, auth_headers
    ):
        printer = make_printer()
        hub = app.state.printer_hub

        async def report():
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {
                        "state": "printing",
                        "filename": "run.gcode",
                        "remaining_minutes": 5,
                    },
                },
            )
            await hub._handle_status(printer.id, {"webhooks": {"state": "shutdown"}})

        asyncio.run(report())

        overview = client.get("/api/v1/fleet/overview", headers=auth_headers).json()
        assert overview["running"] == []
        shown = client.get(f"/api/v1/printers/{printer.id}", headers=auth_headers)
        assert shown.json()["status"] == "offline"

    def test_overview_rejects_an_observed_job_owned_by_another_printer(
        self, client, db_session, make_printer, auth_headers
    ):
        old = make_printer(status=PrinterStatus.PRINTING)
        current = make_printer(status=PrinterStatus.PRINTING)
        artifact = build_file(db_session, build_model(db_session))
        job = build_print_job(
            db_session, artifact, printer=current, state=PrintJobState.PRINTING
        )
        record_observation(
            db_session,
            old,
            {},
            active=LivePrintObservation(
                status=PrinterStatus.PRINTING,
                job_id=job.id,
                observed_at=utcnow(),
                progress=0.25,
                estimated_finish_at=None,
            ),
        )

        response = client.get("/api/v1/fleet/overview", headers=auth_headers)

        assert response.status_code == 200
        assert [row["current_job"] for row in response.json()["running"]] == [
            None,
            None,
        ]


class TestPatch:
    def test_patch_routing_clears_drain_reason_when_disabling_drain(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(
            db_session,
            name="DrainClear",
            moonraker_url="http://drain-clear",
            status=PrinterStatus.READY,
        )

        on = client.patch(
            f"/api/v1/fleet/printers/{printer.id}/routing",
            headers=auth_headers,
            json={"drain_mode": True, "drain_reason": "Filament swap"},
        )
        assert on.status_code == 200
        assert on.json()["drain_reason"] == "Filament swap"

        off = client.patch(
            f"/api/v1/fleet/printers/{printer.id}/routing",
            headers=auth_headers,
            json={"drain_mode": False},
        )
        assert off.status_code == 200
        assert off.json()["drain_mode"] is False
        assert off.json()["drain_reason"] is None


class TestDelete:
    def test_delete_maintenance_window_404_for_missing_window(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(
            db_session,
            name="WindowDeleteMissing",
            moonraker_url="http://window-delete-missing",
            status=PrinterStatus.READY,
        )

        resp = client.delete(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-windows/99999",
            headers=auth_headers,
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "maintenance_window_not_found"

    def test_delete_maintenance_log_404_for_missing_log(
        self, client: TestClient, auth_headers: dict[str, str], db_session: Session
    ) -> None:
        printer = build_printer(
            db_session,
            name="LogDeleteMissing",
            moonraker_url="http://log-delete-missing",
            status=PrinterStatus.READY,
        )

        resp = client.delete(
            f"/api/v1/fleet/printers/{printer.id}/maintenance-log/99999",
            headers=auth_headers,
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "maintenance_log_not_found"


class TestOperatorDecision:
    """`POST /fleet/queue/{job_id}/operator-decision` — the human between jobs."""

    def test_releases_a_gate_the_operator_has_cleared(
        self, client: TestClient, auth_headers, db_session: Session
    ) -> None:
        printer = _fleet_printer(db_session, "Release target")
        artifact = a_gcode_artifact(db_session, "Queue cube")
        job = build_print_job(
            db_session,
            artifact,
            printer=printer,
            remote_filename="release.gcode",
            state=PrintJobState.COMPLETED,
            operator_gate_state=OperatorGateState.PENDING,
        )

        response = client.post(
            f"/api/v1/fleet/queue/{job.id}/operator-decision",
            headers=auth_headers,
            json={"action": "release"},
        )

        assert response.status_code == 200, response.text
        assert response.json()["operator_gate_state"] == "released"

    def test_refuses_to_answer_the_same_gate_twice(
        self, client: TestClient, auth_headers, db_session: Session
    ) -> None:
        printer = _fleet_printer(db_session, "Release target")
        artifact = a_gcode_artifact(db_session, "Queue cube")
        job = build_print_job(
            db_session,
            artifact,
            printer=printer,
            remote_filename="release.gcode",
            state=PrintJobState.COMPLETED,
            operator_gate_state=OperatorGateState.PENDING,
        )
        client.post(
            f"/api/v1/fleet/queue/{job.id}/operator-decision",
            headers=auth_headers,
            json={"action": "release"},
        )

        response = client.post(
            f"/api/v1/fleet/queue/{job.id}/operator-decision",
            headers=auth_headers,
            json={"action": "release"},
        )

        # A double-click, or two operators disagreeing. Letting the second answer
        # win would silently undo a hold somebody made deliberately.
        assert response.status_code == 409, response.text

    @pytest.mark.parametrize(
        ("role", "status", "hold"),
        [
            (PrinterRole.VIEW, 403, "restored_from_backup"),
            (PrinterRole.PRINT, 200, None),
        ],
        ids=["view", "print"],
    )
    def test_requires_print_access_to_release_a_restored_job(
        self,
        client: TestClient,
        db_session: Session,
        role: PrinterRole,
        status: int,
        hold: str | None,
    ) -> None:
        printer = _fleet_printer(db_session, "Restored target")
        job = build_print_job(
            db_session,
            a_gcode_artifact(db_session, "Restored cube"),
            printer=printer,
            hold_reason=RestoreHoldReason.RESTORED,
        )
        headers = _user_headers(db_session, "restore-member")
        _grant_printer(db_session, "restore-member", printer, role)

        response = client.post(
            f"/api/v1/fleet/queue/{job.id}/operator-decision",
            headers=headers,
            json={"action": "release"},
        )

        assert response.status_code == status, response.text
        db_session.refresh(job)
        assert job.hold_reason == hold

    def test_hides_an_unassigned_restored_job_from_a_member(
        self, client: TestClient, db_session: Session
    ) -> None:
        job = build_print_job(
            db_session,
            a_gcode_artifact(db_session, "Restored cube"),
            hold_reason=RestoreHoldReason.RESTORED,
        )

        response = client.post(
            f"/api/v1/fleet/queue/{job.id}/operator-decision",
            headers=_user_headers(db_session, "restore-member"),
            json={"action": "release"},
        )

        assert response.status_code == 404, response.text
        db_session.refresh(job)
        assert job.hold_reason is RestoreHoldReason.RESTORED


@pytest.fixture
def configured_printer(db_session):
    profile = build_printer_profile(
        db_session,
        expenses={
            "acquisition_cost": 500,
            "lifetime_hours": 1000,
            "lifetime_maintenance": 100,
            "power_watts": 200,
            "electricity_per_kwh": 0.25,
            "extra_per_hour": 1,
        },
    )
    printer = build_printer(db_session, cost_profile_id=profile.id)
    build_printer_tool(db_session, printer)
    build_material_slot(db_session, printer, tool_key="tool0")
    return printer


class TestGetPrintOptions:
    @staticmethod
    def _known_good(db_session, model, version, name):
        artifact = build_file(
            db_session,
            model,
            design_version=version,
            filename=name,
            status=FileRevisionStatus.KNOWN_GOOD,
            metadata={
                "material_type": "PLA",
                "filament_weight_g": 100,
                "filament_cost": 9,
                "estimated_time_s": 3600,
                "nozzle_diameter_mm": 0.4,
            },
        )
        build_material_requirement(db_session, artifact)
        return artifact

    def test_ranks_only_the_active_design_versions_revisions(
        self, client, auth_headers, db_session, configured_printer
    ):
        model = build_model(db_session)
        v1 = build_design_version(db_session, model)
        v2 = build_design_version(db_session, model, parents=(v1,))
        active = self._known_good(db_session, model, v1, "active.gcode")
        other = self._known_good(db_session, model, v2, "draft.gcode")

        default = client.get(
            f"/api/v1/fleet/models/{model.id}/print-options",
            params={"printer_id": configured_printer.id},
            headers=auth_headers,
        )
        explicit = client.get(
            f"/api/v1/fleet/models/{model.id}/print-options",
            params={"printer_id": configured_printer.id, "design_version_id": v2.id},
            headers=auth_headers,
        )

        assert default.status_code == 200, default.text
        assert default.json()["design_version_id"] == v1.id
        assert [row["file_id"] for row in default.json()["options"]] == [active.id]
        assert [row["file_id"] for row in explicit.json()["options"]] == [other.id]

    def test_leaves_out_a_revision_sliced_for_another_printer_here(
        self, client, auth_headers, db_session, configured_printer
    ):
        model = build_model(db_session)
        version = build_design_version(db_session, model)
        artifact = self._known_good(db_session, model, version, "voron.gcode")
        metadata = db_session.exec(
            select(Metadata).where(Metadata.file_id == artifact.id)
        ).one()
        metadata.printer_model = "Voron 2.4"
        build_printer(db_session, model_name="Voron 2.4")

        response = client.get(
            f"/api/v1/fleet/models/{model.id}/print-options",
            params={"printer_id": configured_printer.id},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["options"] == []
        assert response.json()["excluded"] == {"compatibility_mismatch": 1}

    def test_an_active_version_without_g_code_offers_nothing_from_another(
        self, client, auth_headers, db_session, configured_printer
    ):
        model = build_model(db_session)
        v1 = build_design_version(db_session, model)
        self._known_good(db_session, model, v1, "old.gcode")
        build_design_version(db_session, model, parents=(v1,), activate=True)

        response = client.get(
            f"/api/v1/fleet/models/{model.id}/print-options",
            params={"printer_id": configured_printer.id},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["options"] == []
        assert response.json()["known_good_revisions"] == 0

    def test_refuses_another_models_design_version(
        self, client, auth_headers, db_session, configured_printer
    ):
        model, other = build_model(db_session), build_model(db_session)
        build_design_version(db_session, model)
        foreign = build_design_version(db_session, other)

        response = client.get(
            f"/api/v1/fleet/models/{model.id}/print-options",
            params={
                "printer_id": configured_printer.id,
                "design_version_id": foreign.id,
            },
            headers=auth_headers,
        )

        assert response.status_code == 404

    def test_requires_sign_in(self, client):
        response = client.get(
            "/api/v1/fleet/models/1/print-options", params={"printer_id": 1}
        )
        assert response.status_code == 401

    @pytest.mark.parametrize(
        ("collection_role", "printer_role"),
        [
            (CollectionRole.EDIT, PrinterRole.VIEW),
            (CollectionRole.VIEW, PrinterRole.PRINT),
        ],
    )
    def test_requires_access_to_print_the_model(
        self, client, db_session, configured_printer, collection_role, printer_role
    ):
        member = build_user(db_session, superuser=False)
        collection = build_collection(db_session)
        model = build_model(db_session, collection=collection)
        grant_collection_role(db_session, member, collection, collection_role)
        grant_printer_role(db_session, member, configured_printer, printer_role)
        bearer = create_access_token(
            member.id, member.username, "read", auth_version=member.auth_version
        )

        response = client.get(
            f"/api/v1/fleet/models/{model.id}/print-options",
            params={"printer_id": configured_printer.id},
            headers={"Authorization": f"Bearer {bearer}"},
        )
        assert response.status_code == 403

    def test_combines_machine_time_with_profile_material_cost(
        self, client, auth_headers, db_session, configured_printer
    ):
        model = build_model(db_session)
        artifact = build_file(
            db_session,
            model,
            filename="affordable.gcode",
            status=FileRevisionStatus.KNOWN_GOOD,
            metadata={
                "material_type": "PLA",
                "filament_weight_g": 100,
                "filament_cost": 9,
                "estimated_time_s": 3600,
                "nozzle_diameter_mm": 0.4,
            },
        )
        build_material_requirement(db_session, artifact)
        build_filament_profile(db_session, name="PLA", cost_per_kg=10)

        response = client.get(
            f"/api/v1/fleet/models/{model.id}/print-options",
            params={
                "printer_id": configured_printer.id,
                "cost_basis": "machine_and_material",
            },
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text
        (option,) = response.json()["options"]
        assert option["file_id"] == artifact.id
        assert option["material_source"] == "filament_profile"
        assert option["estimated_cost_per_run"] == 2.65

    @pytest.mark.parametrize(
        ("status", "trashed", "nozzle", "cost", "excluded"),
        [
            (FileRevisionStatus.FAILED, False, 0.4, 1, None),
            (FileRevisionStatus.NEEDS_TEST, False, 0.4, 1, None),
            (FileRevisionStatus.KNOWN_GOOD, True, 0.4, 1, None),
            (FileRevisionStatus.KNOWN_GOOD, False, 0.6, 1, "compatibility_mismatch"),
            (FileRevisionStatus.KNOWN_GOOD, False, None, 1, "compatibility_unknown"),
            (FileRevisionStatus.KNOWN_GOOD, False, 0.4, None, "cost_unknown"),
        ],
    )
    def test_excludes_revisions_missing_printability_or_cost_evidence(
        self,
        client,
        auth_headers,
        db_session,
        configured_printer,
        status,
        trashed,
        nozzle,
        cost,
        excluded,
    ):
        model = build_model(db_session)
        artifact = build_file(
            db_session,
            model,
            filename="candidate.gcode",
            status=status,
            trashed=trashed,
            metadata={"filament_cost": cost, "nozzle_diameter_mm": nozzle},
        )
        build_material_requirement(db_session, artifact)

        response = client.get(
            f"/api/v1/fleet/models/{model.id}/print-options",
            params={"printer_id": configured_printer.id},
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text
        assert response.json()["options"] == []
        assert response.json()["excluded"] == ({excluded: 1} if excluded else {})
