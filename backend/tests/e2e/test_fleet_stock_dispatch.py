"""Managed Fleet starts against two independent loopback printer endpoints."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import ExitStack
from contextvars import copy_context
from dataclasses import dataclass
from time import time

import pytest
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.security import (
    DelegatedMCPIdentity,
    McpPrinterOperation,
    delegated_mcp_identity,
)
from app.core.time import utcnow
from app.db.models import (
    ArtifactDerivative,
    DerivativeKind,
    File,
    PrintBatch,
    Printer,
    PrinterDispatchLease,
    PrinterFile,
    PrinterStatus,
    PrinterTool,
    PrintJob,
    PrintJobState,
    ProductionAttempt,
    SpoolReservationAttempt,
    SpoolReservationPlan,
    StockAttemptState,
    StockReason,
    SystemConfig,
    User,
)
from app.modules.printing import print_spools
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.printing.printer_provider import (
    build_provider_registry,
    get_provider_client,
)
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import (
    a_gcode_artifact,
    bearer,
    build_metadata,
    build_print_job,
    build_printer,
    build_printer_tool,
    build_system_config,
    build_user,
    print_job_config,
)
from tests.factories.stock_reservations import build_plain_demand
from tests.fakes.mock_printer import MockState, create_app
from tests.fakes.server import start_server


@dataclass
class StockFleet:
    printers: tuple[int, int]
    states: tuple[MockState, MockState]
    plan: dict
    calls: list[str]
    upload_stock: list[float]
    failures: list[str]
    revoke_after_upload: list[int]
    after_upload: list[Callable[[], None]]
    after_inventory: list[Callable[[], None]]
    starts: list[int]


@pytest.fixture
def stock_fleet(e2e_db):
    calls: list[str] = []
    upload_stock: list[float] = []
    failures: list[str] = []
    revoke_after_upload: list[int] = []
    after_upload: list[Callable[[], None]] = []
    after_inventory: list[Callable[[], None]] = []
    starts: list[int] = []
    engine = e2e_db.get_bind()
    first, first_state = create_app(print_seconds=600)
    second, second_state = create_app(print_seconds=600)
    first_state.spools[1]["remaining_weight"] = 100.0

    @first.middleware("http")
    async def record_inventory(request, call_next):
        if request.url.path == "/printer/print/start":
            starts.append(0)
        if request.url.path == "/spoolman/api/v1/spool":
            calls.append("inventory")
            if "inventory" in failures:
                return JSONResponse({"error": "inventory unavailable"}, status_code=503)
            result = await call_next(request)
            if after_inventory:
                after_inventory.pop(0)()
            return result
        return await call_next(request)

    @second.middleware("http")
    async def change_stock_after_upload(request, call_next):
        path = request.url.path
        if path == "/printer/print/start":
            starts.append(1)
            if "sd_busy" in failures:
                second_state.sim.start("begun-at-the-printer.gcode")
                body = {"error": {"code": 400, "message": "SD busy"}}
                return JSONResponse(body, status_code=400)
        if path == "/server/files/upload" and "upload" in failures:
            return JSONResponse({"error": "fixture refusal"}, status_code=503)
        result = await call_next(request)
        if path == "/server/files/upload":
            if after_upload:
                after_upload.pop(0)()
            if upload_stock:
                first_state.spools[1]["remaining_weight"] = upload_stock.pop()
            if revoke_after_upload:
                with Session(engine) as control:
                    actor = control.get_one(User, revoke_after_upload.pop())
                    actor.is_superuser = False
                    actor.auth_version += 1
                    control.add(actor)
                    control.commit()
        if path == "/printer/print/start" and "truncated_start" in failures:
            return Response(b'{"result":', headers={"Content-Length": "16"})
        if path == "/printer/print/start" and "start_server_error" in failures:
            return Response(status_code=500)
        if path == "/printer/print/start" and "start_ack" in failures:
            return JSONResponse({"unexpected": "fixture lost acknowledgement"})
        return result

    with ExitStack() as stack:
        servers = [start_server(app) for app in (first, second)]
        for server in servers:
            stack.callback(server.stop)
        first_url, second_url = (server.base_url for server in servers)
        config = e2e_db.get(SystemConfig, 1) or build_system_config(e2e_db)
        config.spoolman_base_url = f"{first_url}/spoolman"
        config.spoolman_enabled = True
        e2e_db.add(config)
        printers = tuple(
            build_printer(
                e2e_db,
                name=f"Stock printer {index}",
                moonraker_url=url,
                status=PrinterStatus.READY,
            ).id
            for index, url in enumerate((first_url, second_url))
        )
        artifact = a_gcode_artifact(e2e_db, "Stock plate")
        get_backend().write_bytes(b"; filament used [g] = 60\nG28\n", artifact.path)
        build_metadata(
            e2e_db,
            artifact,
            filament_weight_g=60,
            material_type="PLA",
            nozzle_diameter_mm=0.4,
        )
        build_plain_demand(e2e_db, artifact, 60)
        yield StockFleet(
            printers=printers,
            states=(first_state, second_state),
            plan={"file_id": artifact.id, "spool_id": 1, "spool_filament_id": 1},
            calls=calls,
            upload_stock=upload_stock,
            failures=failures,
            revoke_after_upload=revoke_after_upload,
            after_upload=after_upload,
            after_inventory=after_inventory,
            starts=starts,
        )


async def _verified_plan(api, headers, fleet):
    response = await api.get("/api/v1/spoolman/spools", headers=headers)
    assert response.status_code == 200, response.text
    return {
        **fleet.plan,
        "spool_selection_target": response.json()[0]["selection_target"],
    }


async def _enqueue(api, headers, printer, plan):
    response = await api.post(
        "/api/v1/fleet/queue", headers=headers, json={**plan, "printer_id": printer}
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _dispatch():
    registry = build_provider_registry()
    return await dispatch_next(
        lambda printer: get_provider_client(printer, registry=registry)
    )


def _set_stock_actor(session, user_id, *, authorized):
    actor = session.get_one(User, user_id, populate_existing=True)
    actor.is_superuser = authorized
    actor.auth_version += 1
    session.commit()


def _stored_dispatch(session, job_id, printer_id):
    session.expire_all()
    job = session.get_one(PrintJob, job_id)
    lease = session.get(PrinterDispatchLease, printer_id)
    plan = session.get_one(SpoolReservationPlan, job_id)
    attempt = session.exec(
        select(SpoolReservationAttempt).where(SpoolReservationAttempt.job_id == job_id)
    ).one_or_none()
    return job, lease, plan, attempt


async def _nozzle_confirmation(api, headers, fleet, session):
    printer_id = fleet.printers[1]
    artifact = session.get_one(File, fleet.plan["file_id"])
    printer = session.get_one(Printer, printer_id)
    tool = build_printer_tool(session, printer, nozzle_diameter_mm=0.6)
    session.commit()
    report = await api.post(
        "/api/v1/fleet/compatibility",
        headers=headers,
        json={"file_id": artifact.id, "printer_ids": [printer_id]},
    )
    assert report.status_code == 200, report.text
    result = report.json()["printers"][0]
    assert result["verdict"] == "mismatch"
    assert "nozzle_diameter_mismatch" in result["reasons"]
    plan = await _verified_plan(api, headers, fleet)
    plan["compatibility_policy"] = "allow_mismatch"
    confirmation = result["compatibility_confirmation"]
    assert isinstance(confirmation, str) and len(confirmation) == 64
    plan["compatibility_confirmation"] = confirmation
    return printer_id, plan, tool.id


def _change_nozzle(session, tool_id):
    with Session(session.get_bind()) as control:
        tool = control.get_one(PrinterTool, tool_id)
        tool.nozzle_diameter_mm = 0.8
        control.add(tool)
        control.commit()


class TestFleetStockDispatch:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["queue", "send"])
    async def test_previews_stock_independently_of_nozzle_confirmation(
        self, api, superuser_headers, stock_fleet, e2e_db, mode
    ):
        printer, plan, _ = await _nozzle_confirmation(
            api, superuser_headers, stock_fleet, e2e_db
        )
        del plan["compatibility_policy"], plan["compatibility_confirmation"]
        draft = {**plan, "printer_id": printer, "strategy": "manual"}
        response = await api.post(
            "/api/v1/spoolman/reservations/preview",
            headers=superuser_headers,
            json={**draft, "mode": mode},
        )
        assert response.status_code == 200, response.text
        forecast = response.json()
        assert forecast["state"] == "fits", forecast
        assert forecast["reason"] is None
        assert forecast["rolls"][0]["demand_g"] == "60"
        assert forecast["rolls"][0]["stock"]["free_g"] == "100"

        rejected = await api.post(
            "/api/v1/fleet/queue"
            if mode == "queue"
            else f"/api/v1/printers/{printer}/send",
            headers=superuser_headers,
            json=draft if mode == "queue" else {**plan, "start_print": True},
        )
        assert rejected.status_code == 409, rejected.text
        assert rejected.json()["detail"] == "material_mismatch_confirmation_required"
        assert not stock_fleet.starts

    @pytest.mark.asyncio
    async def test_starts_confirmed_direct_nozzle_mismatch(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        printer, plan, _ = await _nozzle_confirmation(
            api, superuser_headers, stock_fleet, e2e_db
        )
        response = await api.post(
            f"/api/v1/printers/{printer}/send",
            headers=superuser_headers,
            json={**plan, "start_print": True},
        )
        assert response.status_code == 200, response.text
        assert stock_fleet.starts == [1]

    @pytest.mark.asyncio
    async def test_dispatches_confirmed_manual_nozzle_mismatch(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        printer, plan, _ = await _nozzle_confirmation(
            api, superuser_headers, stock_fleet, e2e_db
        )
        job_id = await _enqueue(api, superuser_headers, printer, plan)
        assert await _dispatch() == job_id
        assert stock_fleet.starts == [1]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("when", ["before_submission", "inventory", "upload"])
    async def test_refuses_changed_nozzle_after_confirmation(
        self, api, superuser_headers, stock_fleet, e2e_db, when
    ):
        printer, plan, tool_id = await _nozzle_confirmation(
            api, superuser_headers, stock_fleet, e2e_db
        )

        def change():
            _change_nozzle(e2e_db, tool_id)

        if when == "before_submission":
            change()
        elif when == "inventory":
            stock_fleet.after_inventory.append(change)
        else:
            stock_fleet.after_upload.append(change)
        response = await api.post(
            f"/api/v1/printers/{printer}/send",
            headers=superuser_headers,
            json={**plan, "start_print": True},
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "material_mismatch_confirmation_required"
        assert not stock_fleet.starts
        e2e_db.expire_all()
        assert e2e_db.get(PrinterDispatchLease, printer) is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("change", "reason"),
        [
            ("grams", StockReason.SHORTAGE),
            ("filament", StockReason.SELECTION_CHANGED),
            ("material", StockReason.SELECTION_CHANGED),
            ("demand", StockReason.DEMAND_UNKNOWN),
        ],
    )
    async def test_refuses_stock_change_despite_confirmation(
        self, api, superuser_headers, stock_fleet, e2e_db, change, reason
    ):
        printer, plan, _ = await _nozzle_confirmation(
            api, superuser_headers, stock_fleet, e2e_db
        )

        def change_during_upload():
            spool = stock_fleet.states[0].spools[1]
            if change == "grams":
                spool["remaining_weight"] = 59
            elif change == "filament":
                spool["filament"]["id"] = 2
            elif change == "material":
                spool["filament"]["material"] = "PETG"
            else:
                with Session(e2e_db.get_bind()) as control:
                    demand = control.exec(
                        select(ArtifactDerivative).where(
                            ArtifactDerivative.file_id == plan["file_id"],
                            ArtifactDerivative.kind == DerivativeKind.METADATA,
                        )
                    ).one()
                    demand.output_json = "{}"
                    control.add(demand)
                    control.commit()

        stock_fleet.after_upload.append(change_during_upload)
        response = await api.post(
            f"/api/v1/printers/{printer}/send",
            headers=superuser_headers,
            json={**plan, "start_print": True},
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == reason.value
        assert not stock_fleet.starts

    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy", ["safe", "allow_mismatch_without_confirmation"])
    async def test_requires_explicit_policy_with_current_confirmation(
        self, api, superuser_headers, stock_fleet, e2e_db, policy
    ):
        printer, plan, _ = await _nozzle_confirmation(
            api, superuser_headers, stock_fleet, e2e_db
        )
        if policy == "safe":
            plan["compatibility_policy"] = "safe"
        else:
            del plan["compatibility_confirmation"]
        before = len(stock_fleet.calls)
        response = await api.post(
            f"/api/v1/printers/{printer}/send",
            headers=superuser_headers,
            json={**plan, "start_print": True},
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "material_mismatch_confirmation_required"
        assert not stock_fleet.starts
        assert len(stock_fleet.calls) == before

    @pytest.mark.asyncio
    async def test_rejects_an_unsupported_feed_despite_confirmation(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        printer, plan, _ = await _nozzle_confirmation(
            api, superuser_headers, stock_fleet, e2e_db
        )
        response = await api.post(
            f"/api/v1/printers/{printer}/send",
            headers=superuser_headers,
            json={
                **plan,
                "start_print": True,
                "feed_assignment": [
                    {
                        "filament_index": 0,
                        "slot_key": "ams:0:0",
                        "expected_material": "PLA",
                        "expected_color": "#000000",
                    }
                ],
            },
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "feed_mapping_unsupported"
        assert not stock_fleet.starts

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "when", ["before_claim", "during_observation", "after_upload"]
    )
    async def test_holds_queued_confirmation_when_nozzle_changes(
        self, api, superuser_headers, stock_fleet, e2e_db, when
    ):
        printer, plan, tool_id = await _nozzle_confirmation(
            api, superuser_headers, stock_fleet, e2e_db
        )
        job_id = await _enqueue(api, superuser_headers, printer, plan)

        def change():
            _change_nozzle(e2e_db, tool_id)

        if when == "before_claim":
            change()
        elif when == "during_observation":
            stock_fleet.after_inventory.append(change)
        else:
            stock_fleet.after_upload.append(change)
        await _dispatch()
        job, lease, saved_plan, attempt = _stored_dispatch(e2e_db, job_id, printer)
        assert job.state == PrintJobState.QUEUED
        assert job.blocked_reason == "material_mismatch_confirmation_required"
        assert saved_plan.hold_reason == StockReason.REVIEW_REQUIRED
        assert lease is None
        assert attempt is None
        assert not stock_fleet.starts

    @pytest.mark.asyncio
    async def test_allocates_confirmed_manual_batch_copies_separately(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        printer, plan, _ = await _nozzle_confirmation(
            api, superuser_headers, stock_fleet, e2e_db
        )
        response = await api.post(
            "/api/v1/fleet/batches",
            headers=superuser_headers,
            json={**plan, "printer_id": printer, "strategy": "manual", "quantity": 2},
        )
        assert response.status_code == 201, response.text
        first, second = response.json()["jobs"]
        assert second["stock_held"] is True
        assert await _dispatch() == first["id"]
        assert stock_fleet.starts == [1]

    @pytest.mark.asyncio
    async def test_refuses_to_release_a_held_plan_with_stale_confirmation(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        printer, plan, tool_id = await _nozzle_confirmation(
            api, superuser_headers, stock_fleet, e2e_db
        )
        stock_fleet.states[0].spools[1]["remaining_weight"] = 59
        held = await _enqueue(api, superuser_headers, printer, plan)
        stock_fleet.states[0].spools[1]["remaining_weight"] = 100
        _change_nozzle(e2e_db, tool_id)
        queue = "/api/v1/spoolman/reservations/queue"
        response = await api.get(
            queue, params={"job_id": held}, headers=superuser_headers
        )
        assert response.status_code == 200, response.text
        response = await api.post(
            f"{queue}/{held}/decision",
            headers={
                **superuser_headers,
                "If-Match": response.json()["jobs"][0]["etag"],
            },
            json={"action": "release"},
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "material_mismatch_confirmation_required"
        _, _, saved_plan, _ = _stored_dispatch(e2e_db, held, printer)
        assert saved_plan.hold_reason == StockReason.SHORTAGE

    @pytest.mark.asyncio
    @pytest.mark.parametrize("change", ["compatible_destination", "safe"])
    async def test_clears_confirmation_after_destination_or_policy_change(
        self, api, superuser_headers, stock_fleet, e2e_db, change
    ):
        printer, plan, _ = await _nozzle_confirmation(
            api, superuser_headers, stock_fleet, e2e_db
        )
        job_id = await _enqueue(api, superuser_headers, printer, plan)
        other = stock_fleet.printers[0]
        if change == "compatible_destination":
            other_printer = e2e_db.get_one(Printer, other)
            build_printer_tool(e2e_db, other_printer, nozzle_diameter_mm=0.4)
            e2e_db.commit()
            edit = {"printer_id": other, "strategy": "manual"}
        else:
            edit = {"compatibility_policy": "safe"}
        response = await api.patch(
            f"/api/v1/fleet/queue/{job_id}", headers=superuser_headers, json=edit
        )
        assert response.status_code == 200, response.text
        job, _, saved_plan, _ = _stored_dispatch(e2e_db, job_id, printer)
        assert saved_plan.compatibility_confirmation is None
        assert job.material_override_by is None

    @pytest.mark.asyncio
    async def test_rejects_reassigning_with_another_printers_confirmation(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        printer, plan, _ = await _nozzle_confirmation(
            api, superuser_headers, stock_fleet, e2e_db
        )
        job_id = await _enqueue(api, superuser_headers, printer, plan)
        other = stock_fleet.printers[0]
        build_printer_tool(
            e2e_db, e2e_db.get_one(Printer, other), nozzle_diameter_mm=0.6
        )
        e2e_db.commit()
        edit = {
            "printer_id": other,
            "strategy": "manual",
            "compatibility_policy": "allow_mismatch",
            "compatibility_confirmation": plan["compatibility_confirmation"],
        }
        response = await api.patch(
            f"/api/v1/fleet/queue/{job_id}", headers=superuser_headers, json=edit
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "material_mismatch_confirmation_required"
        job, _, saved_plan, _ = _stored_dispatch(e2e_db, job_id, printer)
        assert job.printer_id == printer
        assert (
            saved_plan.compatibility_confirmation == plan["compatibility_confirmation"]
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("changed", [False, True])
    async def test_revalidates_nozzle_confirmation_after_retry(
        self, api, superuser_headers, stock_fleet, e2e_db, changed
    ):
        printer, plan, tool_id = await _nozzle_confirmation(
            api, superuser_headers, stock_fleet, e2e_db
        )
        job_id = await _enqueue(api, superuser_headers, printer, plan)
        stock_fleet.failures.append("upload")
        assert await _dispatch() == job_id
        stock_fleet.failures.clear()
        if changed:
            _change_nozzle(e2e_db, tool_id)
        response = await api.post(
            f"/api/v1/fleet/queue/{job_id}/retry", headers=superuser_headers
        )
        assert response.status_code == 200, response.text
        await _dispatch()
        job, _, saved_plan, _ = _stored_dispatch(e2e_db, job_id, printer)
        if changed:
            assert job.state == PrintJobState.QUEUED
            assert saved_plan.hold_reason == StockReason.REVIEW_REQUIRED
            assert not stock_fleet.starts
        else:
            assert job.state == PrintJobState.STARTED
            assert stock_fleet.starts == [1]

    @pytest.mark.asyncio
    async def test_preserves_safe_automatic_routing_despite_confirmation(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        printer, plan, _ = await _nozzle_confirmation(
            api, superuser_headers, stock_fleet, e2e_db
        )
        default = e2e_db.get_one(Printer, printer)
        default.is_default = True
        e2e_db.add(default)
        e2e_db.commit()
        response = await api.post(
            "/api/v1/fleet/queue",
            headers=superuser_headers,
            json={**plan, "strategy": "default"},
        )
        assert response.status_code == 201, response.text
        assert response.json()["blocked_reason"] == "no_material_compatible_printer"
        assert await _dispatch() is None
        _, _, saved_plan, _ = _stored_dispatch(e2e_db, response.json()["id"], printer)
        assert saved_plan.compatibility_confirmation is None
        assert not stock_fleet.starts

    @pytest.mark.asyncio
    async def test_dispatches_only_the_granted_plate_across_printers(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        ids = await asyncio.gather(
            *(
                _enqueue(api, superuser_headers, printer, plan)
                for printer in stock_fleet.printers
            )
        )
        registry = build_provider_registry()
        for _ in ids:
            await dispatch_next(
                lambda printer: get_provider_client(printer, registry=registry)
            )
        assert sum(state.sim.is_active() for state in stock_fleet.states) == 1
        e2e_db.expire_all()
        assert {e2e_db.get(PrintJob, job_id).state.value for job_id in ids} == {
            "started",
            "queued",
        }

    @pytest.mark.asyncio
    async def test_a_verified_job_waits_for_the_print_on_its_printer(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        printer = stock_fleet.printers[0]
        current = stock_fleet.states[0].sim
        current.start("on-the-bed.gcode")
        current.pause()
        job_id = await _enqueue(api, superuser_headers, printer, plan)

        assert await _dispatch() is None

        job, lease, _, attempt = _stored_dispatch(e2e_db, job_id, printer)
        assert (job.state.value, job.error, job.blocked_reason) == (
            "queued",
            None,
            "printer_busy",
        )
        assert lease is None
        assert attempt is None
        assert (current.state, current.filename) == ("paused", "on-the-bed.gcode")

        current.cancel()

        assert await _dispatch() == job_id
        assert current.state == "printing"

    @pytest.mark.asyncio
    async def test_a_verified_job_moves_on_from_a_printer_with_a_print(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        """Both printers have one job in the queue, so only the refusal tells them apart."""
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        current, free = (state.sim for state in stock_fleet.states)
        current.start("on-the-bed.gcode")
        current.pause()
        response = await api.post(
            "/api/v1/fleet/queue",
            headers=superuser_headers,
            json={**plan, "strategy": "least_busy"},
        )
        assert response.status_code == 201, response.text
        assert response.json()["printer_id"] == stock_fleet.printers[0]
        await _enqueue(api, superuser_headers, stock_fleet.printers[1], plan)

        assert await _dispatch() == response.json()["id"]

        assert stock_fleet.starts == [1]
        assert free.state == "printing"
        assert (current.state, current.filename) == ("paused", "on-the-bed.gcode")

    @pytest.mark.asyncio
    async def test_refuses_direct_send_behind_an_earlier_allocation(
        self, api, superuser_headers, stock_fleet
    ):
        first, second = stock_fleet.printers
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        await _enqueue(api, superuser_headers, first, plan)
        response = await api.post(
            f"/api/v1/printers/{second}/send",
            headers=superuser_headers,
            json={**plan, "start_print": True},
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "stock_shortage"
        assert stock_fleet.states[1].file_contents == {}

    @pytest.mark.asyncio
    async def test_replays_a_bound_queue_request_without_reading_stock(
        self, api, superuser_headers, stock_fleet
    ):
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        headers = {
            **superuser_headers,
            "Idempotency-Key": "f56239ef-2a7b-41fd-ba95-d35e924bab32",
        }
        printer = stock_fleet.printers[0]
        start = len(stock_fleet.calls)
        original = await _enqueue(api, headers, printer, plan)
        assert len(stock_fleet.calls) > start
        stock_fleet.failures.append("inventory")
        before_replay = len(stock_fleet.calls)
        replayed = await _enqueue(api, headers, printer, plan)
        assert replayed == original
        assert len(stock_fleet.calls) == before_replay

    @pytest.mark.asyncio
    @pytest.mark.parametrize("route", ["send", "queue"])
    async def test_disabled_requester_cannot_start_after_upload(
        self, api, stock_fleet, e2e_db, route
    ):
        actor = build_user(e2e_db, superuser=True)
        headers = bearer(actor)
        user_id = actor.id
        engine = e2e_db.get_bind()
        printer = stock_fleet.printers[1]
        file_id = stock_fleet.plan["file_id"]

        def disable():
            with Session(engine) as control:
                control.get_one(User, user_id).is_active = False
                control.commit()

        stock_fleet.after_upload.append(disable)
        if route == "queue":
            job_id = await _enqueue(
                api, headers, printer, {"file_id": file_id, "strategy": "manual"}
            )
            assert await _dispatch() == job_id
        else:
            response = await api.post(
                f"/api/v1/printers/{printer}/send",
                headers=headers,
                json={"file_id": file_id, "start_print": True},
            )
            assert response.status_code == 403, response.text
            assert response.json()["detail"] == "printer_permission_denied"

        assert not stock_fleet.after_upload
        assert stock_fleet.starts == []
        assert not stock_fleet.states[1].sim.is_active()
        e2e_db.expire_all()
        assert not e2e_db.get_one(User, user_id).is_active
        job = e2e_db.exec(select(PrintJob)).one()
        assert job.requested_by == (user_id if route == "queue" else None)
        assert job.state == PrintJobState.FAILED
        assert job.error == "printer_permission_denied"
        assert job.start_requested_at is None
        assert e2e_db.get(PrinterDispatchLease, printer) is None
        assert e2e_db.exec(select(SpoolReservationAttempt)).all() == []
        uploaded = e2e_db.exec(select(PrinterFile)).one()
        assert uploaded.file_id == file_id
        assert uploaded.remote_filename in stock_fleet.states[1].file_contents

    @pytest.mark.asyncio
    async def test_withdrawal_after_upload_releases_verified_stock(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        printer = stock_fleet.printers[1]
        artifact = e2e_db.get_one(File, plan["file_id"])
        url = f"/api/v1/models/{artifact.model_id}/files/{artifact.id}/revision"
        loop = asyncio.get_running_loop()
        context = copy_context()

        def withdraw_after_upload():
            # The emulator runs in another thread. Commit through the test app's
            # own loop and isolated session factory before acknowledging upload.
            removal = context.run(
                asyncio.run_coroutine_threadsafe,
                api.delete(url, headers=superuser_headers),
                loop,
            ).result(timeout=10)
            assert removal.status_code == 200, removal.text

        stock_fleet.after_upload.append(withdraw_after_upload)
        response = await api.post(
            f"/api/v1/printers/{printer}/send",
            headers=superuser_headers,
            json={**plan, "start_print": True},
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "stock_selection_changed"
        assert stock_fleet.starts == []
        job_id = e2e_db.exec(select(PrintJob.id)).one()
        job, lease, _, attempt = _stored_dispatch(e2e_db, job_id, printer)
        assert job.state == PrintJobState.FAILED
        assert job.start_requested_at is None
        assert lease is None
        assert attempt is None
        uploaded = e2e_db.exec(select(PrinterFile)).one()
        assert uploaded.file_id == plan["file_id"]
        assert uploaded.remote_filename in stock_fleet.states[1].file_contents

    @pytest.mark.asyncio
    async def test_refuses_a_start_after_stock_changes_during_upload(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        stock_fleet.upload_stock.append(20.0)
        printer = stock_fleet.printers[1]
        response = await api.post(
            f"/api/v1/printers/{printer}/send",
            headers=superuser_headers,
            json={**plan, "start_print": True},
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "stock_shortage"
        target = stock_fleet.states[1]
        assert target.file_contents
        assert not target.sim.is_active()
        e2e_db.expire_all()
        jobs = e2e_db.exec(
            select(PrintJob).where(col(PrintJob.printer_id) == printer)
        ).all()
        assert all(job.start_requested_at is None for job in jobs)
        assert e2e_db.exec(select(ProductionAttempt)).all() == []
        assert all(
            e2e_db.get_one(SpoolReservationPlan, job.id).hold_reason is None
            for job in jobs
        )
        assert stock_fleet.starts == []

    @pytest.mark.asyncio
    async def test_allocates_each_bound_batch_copy_in_queue_order(
        self, api, superuser_headers, stock_fleet
    ):
        printer = stock_fleet.printers[0]
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        response = await api.post(
            "/api/v1/fleet/batches",
            headers=superuser_headers,
            json={**plan, "printer_id": printer, "strategy": "manual", "quantity": 2},
        )
        assert response.status_code == 201, response.text
        first, second = response.json()["jobs"]
        # A direct send to a different printer still cannot use the first copy's grant.
        refused = await api.post(
            f"/api/v1/printers/{stock_fleet.printers[1]}/send",
            headers=superuser_headers,
            json={**plan, "start_print": True},
        )
        assert refused.status_code == 409, refused.text
        registry = build_provider_registry()
        assert (
            await dispatch_next(
                lambda printer: get_provider_client(printer, registry=registry)
            )
            == first["id"]
        )
        assert stock_fleet.states[0].sim.is_active()
        assert second["copy_index"] == 2
        assert "stock_held" not in first
        assert second["stock_held"] is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("with_proof", [False, True])
    async def test_preserves_unmanaged_upload_without_inventory_access(
        self, api, superuser_headers, stock_fleet, with_proof
    ):
        plan = (
            await _verified_plan(api, superuser_headers, stock_fleet)
            if with_proof
            else stock_fleet.plan
        )
        previous = len(stock_fleet.calls)
        response = await api.post(
            f"/api/v1/printers/{stock_fleet.printers[1]}/send",
            headers=superuser_headers,
            json=plan,
        )
        assert response.status_code == 200, response.text
        assert response.json()["state"] == "completed"
        assert len(stock_fleet.calls) == previous

    @pytest.mark.asyncio
    async def test_polling_reports_the_persisted_hold_without_inventory_traffic(
        self, api, superuser_headers, stock_fleet
    ):
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        first, second = stock_fleet.printers
        ordinary = await _enqueue(api, superuser_headers, first, plan)
        admission = await api.post(
            "/api/v1/fleet/queue",
            headers=superuser_headers,
            json={**plan, "printer_id": second},
        )
        assert admission.status_code == 201, admission.text
        assert admission.json()["stock_held"] is True
        held = admission.json()["id"]
        before_poll = len(stock_fleet.calls)
        response = await api.get("/api/v1/fleet/queue", headers=superuser_headers)
        assert response.status_code == 200, response.text
        rows = {job["id"]: job for job in response.json()}
        assert "stock_held" not in rows[ordinary]
        assert rows[held]["stock_held"] is True
        assert rows[held]["hold_reason"] is None
        focused = await api.get(
            "/api/v1/fleet/queue",
            params={"focus_job_id": held},
            headers=superuser_headers,
        )
        assert focused.status_code == 200, focused.text
        assert focused.json()[0]["stock_held"] is True
        assert len(stock_fleet.calls) == before_poll

    @pytest.mark.asyncio
    async def test_clears_the_fleet_hold_signal_after_operator_release(
        self, api, superuser_headers, stock_fleet
    ):
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        first, second = stock_fleet.printers
        await _enqueue(api, superuser_headers, first, plan)
        held = await _enqueue(api, superuser_headers, second, plan)
        stock_fleet.states[0].spools[1]["remaining_weight"] = 120.0
        queue = "/api/v1/spoolman/reservations/queue"
        response = await api.get(
            queue, params={"job_id": held}, headers=superuser_headers
        )
        assert response.status_code == 200, response.text
        tag = response.json()["jobs"][0]["etag"]
        released = await api.post(
            f"{queue}/{held}/decision",
            headers={**superuser_headers, "If-Match": tag},
            json={"action": "release"},
        )
        assert released.status_code == 200, released.text
        assert released.json()["held"] is False
        before_poll = len(stock_fleet.calls)
        response = await api.get("/api/v1/fleet/queue", headers=superuser_headers)
        assert response.status_code == 200, response.text
        rows = {job["id"]: job for job in response.json()}
        assert "stock_held" not in rows[held]
        assert len(stock_fleet.calls) == before_poll

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("failure", "status"),
        [
            pytest.param("upload", 502, id="failed-upload"),
            pytest.param("sd_busy", 409, id="start-refused-by-klipper"),
        ],
    )
    async def test_releases_a_definite_no_start_claim(
        self, api, superuser_headers, stock_fleet, failure, status
    ):
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        first, second = stock_fleet.printers
        stock_fleet.failures.append(failure)
        refused = await api.post(
            f"/api/v1/printers/{second}/send",
            headers=superuser_headers,
            json={**plan, "start_print": True},
        )
        assert refused.status_code == status, refused.text
        available = await api.post(
            f"/api/v1/printers/{first}/send",
            headers=superuser_headers,
            json={**plan, "start_print": True},
        )
        assert available.status_code == 200, available.text
        assert stock_fleet.states[0].sim.is_active()

    @pytest.mark.asyncio
    async def test_retains_commitment_for_an_ambiguous_start(
        self, api, superuser_headers, stock_fleet
    ):
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        first, second = stock_fleet.printers
        stock_fleet.failures.append("start_ack")
        uncertain = await api.post(
            f"/api/v1/printers/{second}/send",
            headers=superuser_headers,
            json={**plan, "start_print": True},
        )
        assert uncertain.status_code == 502, uncertain.text
        assert uncertain.json()["detail"] == "dispatch_outcome_unknown"
        assert stock_fleet.states[1].sim.is_active()
        denied = await api.post(
            f"/api/v1/printers/{first}/send",
            headers=superuser_headers,
            json={**plan, "start_print": True},
        )
        assert denied.status_code == 409, denied.text
        assert not stock_fleet.states[0].sim.is_active()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("route", ["queue", "batches", "multipart"])
    async def test_delegated_sessions_cannot_bind_stock(
        self, api, superuser_headers, stock_fleet, e2e_db, route
    ):
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        actor = build_user(e2e_db, username="stock-delegate", superuser=True)
        identity = delegated_mcp_identity.set(
            DelegatedMCPIdentity(
                user_id=actor.id,
                auth_version=actor.auth_version,
                expires_at=int(time()) + 600,
                operations=frozenset(),
                printer_operations=frozenset({McpPrinterOperation.QUEUE}),
            )
        )
        payload = {**plan, "printer_id": stock_fleet.printers[0], "strategy": "manual"}
        before = len(stock_fleet.calls)
        try:
            if route == "multipart":
                response = await api.post(
                    "/api/v1/multipart-builds/1/parts/1/queue",
                    json={"version": 1, "units_per_job": 1, "routing": payload},
                )
            else:
                if route == "batches":
                    payload["quantity"] = 2
                response = await api.post(f"/api/v1/fleet/{route}", json=payload)
        finally:
            delegated_mcp_identity.reset(identity)
        if route == "queue":
            assert response.status_code == 201, response.text
            job = e2e_db.get(PrintJob, response.json()["id"])
            assert job is not None and job.spool_selection_target is None
        else:
            assert response.status_code == 403, response.text
            if route == "batches":
                assert e2e_db.exec(select(PrintBatch)).all() == []
                assert e2e_db.exec(select(PrintJob)).all() == []
        assert len(stock_fleet.calls) == before

    @pytest.mark.asyncio
    async def test_serializes_direct_starts_for_one_physical_spool(
        self, api, superuser_headers, stock_fleet
    ):
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        attempts = await asyncio.gather(
            *(
                api.post(
                    f"/api/v1/printers/{printer}/send",
                    headers=superuser_headers,
                    json={**plan, "start_print": True},
                )
                for printer in stock_fleet.printers
            )
        )
        assert sorted(response.status_code for response in attempts) == [200, 409]
        assert sum(state.sim.is_active() for state in stock_fleet.states) == 1

    @pytest.mark.asyncio
    async def test_holds_legacy_bound_work_without_identity_evidence(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        actor = build_user(e2e_db, username="legacy-requester", superuser=True)
        artifact = e2e_db.get(File, plan["file_id"])
        printer = e2e_db.get(Printer, stock_fleet.printers[0])
        job = build_print_job(
            e2e_db,
            artifact,
            printer=printer,
            requested_by=actor.id,
            state=PrintJobState.QUEUED,
        )
        job_id = job.id
        print_spools.stage_plan(
            e2e_db,
            job,
            print_spools.plan_from_legacy(
                plan["spool_id"], None, plan["spool_filament_id"]
            ),
            selection_target=print_spools.VerifiedSpoolTarget(
                plan["spool_selection_target"]
            ),
        )
        e2e_db.commit()
        registry = build_provider_registry()
        assert (
            await dispatch_next(
                lambda printer: get_provider_client(printer, registry=registry)
            )
            is None
        )
        response = await api.get(
            "/api/v1/fleet/queue",
            params={"focus_job_id": job_id},
            headers=superuser_headers,
        )
        assert response.status_code == 200, response.text
        assert response.json()[0]["stock_held"] is True
        assert stock_fleet.states[0].file_contents == {}

    @pytest.mark.asyncio
    async def test_rejects_an_observation_after_authority_is_revoked(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        actor = build_user(e2e_db, username="revoked-operator", superuser=True)
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        stock_fleet.revoke_after_upload.append(actor.id)
        response = await api.post(
            f"/api/v1/printers/{stock_fleet.printers[1]}/send",
            headers=bearer(actor),
            json={**plan, "start_print": True},
        )
        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "spoolman_permission_denied"
        assert stock_fleet.states[1].file_contents
        assert not stock_fleet.states[1].sim.is_active()

    @pytest.mark.asyncio
    async def test_skips_held_candidates_across_the_bounded_first_page(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        artifact = e2e_db.get(File, plan["file_id"])
        printer = e2e_db.get(Printer, stock_fleet.printers[0])
        jobs = [
            print_job_config(artifact, printer=printer, queue_position=position)
            for position in range(1, 102)
        ]
        e2e_db.add_all(jobs)
        e2e_db.flush()
        selected = print_spools.plan_from_legacy(
            plan["spool_id"], None, plan["spool_filament_id"]
        )
        for job in jobs:
            print_spools.stage_plan(
                e2e_db,
                job,
                selected,
                selection_target=print_spools.VerifiedSpoolTarget(
                    plan["spool_selection_target"]
                ),
            )
            e2e_db.add(
                SpoolReservationPlan(
                    job_id=job.id, identities={}, hold_reason=StockReason.SHORTAGE
                )
            )
        e2e_db.commit()
        eligible = await _enqueue(
            api,
            superuser_headers,
            stock_fleet.printers[1],
            {"file_id": plan["file_id"]},
        )
        before = len(stock_fleet.calls)
        registry = build_provider_registry()
        assert (
            await dispatch_next(
                lambda printer: get_provider_client(printer, registry=registry)
            )
            == eligible
        )
        assert stock_fleet.states[1].sim.is_active()
        assert len(stock_fleet.calls) == before

    @pytest.mark.asyncio
    async def test_holds_a_job_whose_requester_was_demoted(
        self, api, stock_fleet, e2e_db
    ):
        actor = build_user(e2e_db, username="demoted-requester", superuser=True)
        plan = await _verified_plan(api, bearer(actor), stock_fleet)
        printer = stock_fleet.printers[1]
        job_id = await _enqueue(api, bearer(actor), printer, plan)
        _set_stock_actor(e2e_db, actor.id, authorized=False)
        before = len(stock_fleet.calls)

        assert await _dispatch() is None
        assert await _dispatch() is None

        job, lease, saved, attempt = _stored_dispatch(e2e_db, job_id, printer)
        assert job.state == PrintJobState.QUEUED
        assert job.requested_by == actor.id
        assert saved.hold_reason is StockReason.REVIEW_REQUIRED
        assert saved.identities
        assert lease is None and attempt is None
        assert len(stock_fleet.calls) == before
        assert stock_fleet.states[1].file_contents == {}
        assert stock_fleet.starts == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("change", "reason"),
        [
            ("disable", StockReason.SELECTION_CHANGED),
            ("edit", StockReason.OBSERVATION_STALE),
        ],
    )
    async def test_holds_a_job_refused_by_changed_inventory_settings(
        self, api, superuser_headers, stock_fleet, e2e_db, change, reason
    ):
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        printer = stock_fleet.printers[1]
        job_id = await _enqueue(api, superuser_headers, printer, plan)
        engine = e2e_db.get_bind()

        def edit_settings():
            with Session(engine) as control:
                config = control.get_one(SystemConfig, 1)
                config.spoolman_edit_version += 1
                if change == "disable":
                    config.spoolman_enabled = False
                control.commit()

        if change == "disable":
            edit_settings()
        else:
            stock_fleet.after_inventory.append(edit_settings)

        assert await _dispatch() is None

        job, lease, saved, attempt = _stored_dispatch(e2e_db, job_id, printer)
        assert job.state == PrintJobState.QUEUED
        assert saved.hold_reason is reason
        assert lease is None and attempt is None
        assert stock_fleet.states[1].file_contents == {}
        assert stock_fleet.starts == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("refusal", "reason"),
        [
            ("shortage", StockReason.SHORTAGE),
            ("offline", StockReason.UNAVAILABLE),
            ("actor", StockReason.REVIEW_REQUIRED),
            ("printer", StockReason.SELECTION_CHANGED),
        ],
    )
    async def test_holds_a_queued_job_refused_after_upload(
        self, api, stock_fleet, e2e_db, refusal, reason
    ):
        actor = build_user(e2e_db, username="upload-requester", superuser=True)
        plan = await _verified_plan(api, bearer(actor), stock_fleet)
        printer = stock_fleet.printers[1]
        job_id = await _enqueue(api, bearer(actor), printer, plan)
        engine = e2e_db.get_bind()
        actor_id = actor.id

        def change_printer():
            with Session(engine) as control:
                control.get_one(Printer, printer).edit_version += 1
                control.commit()

        if refusal == "shortage":
            stock_fleet.upload_stock.append(20.0)
        elif refusal == "offline":
            stock_fleet.after_upload.append(
                lambda: stock_fleet.failures.append("inventory")
            )
        elif refusal == "actor":
            stock_fleet.revoke_after_upload.append(actor_id)
        else:
            stock_fleet.after_upload.append(change_printer)

        assert await _dispatch() == job_id

        job, lease, saved, attempt = _stored_dispatch(e2e_db, job_id, printer)
        assert job.state == PrintJobState.QUEUED
        assert saved.hold_reason is reason
        assert saved.identities
        assert job.dispatch_claimed_at is None
        assert job.start_requested_at is None
        assert lease is None and attempt is None
        assert stock_fleet.states[1].file_contents
        assert stock_fleet.starts == []

    @pytest.mark.asyncio
    async def test_rolls_back_an_interrupted_hold_transition(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        printer = stock_fleet.printers[1]
        job_id = await _enqueue(api, superuser_headers, printer, plan)
        stock_fleet.upload_stock.append(20.0)
        e2e_db.execute(
            text("""
                CREATE TRIGGER abort_hold_release
                BEFORE DELETE ON printer_dispatch_leases
                BEGIN SELECT RAISE(ABORT, 'fixture cannot release lease'); END
            """)
        )
        e2e_db.commit()

        with pytest.raises(IntegrityError, match="fixture cannot release lease"):
            await _dispatch()

        job, lease, saved, attempt = _stored_dispatch(e2e_db, job_id, printer)
        assert job.state == PrintJobState.UPLOADING
        assert saved.hold_reason is None
        assert lease is not None
        assert attempt is not None and attempt.state is StockAttemptState.CLAIMED
        assert job.start_requested_at is None
        assert stock_fleet.starts == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "winner", ["new_generation", "command_pending", "new_generation_before_fence"]
    )
    async def test_preserves_an_attempt_when_a_late_refusal_cannot_own_it(
        self, api, stock_fleet, e2e_db, winner
    ):
        actor = build_user(e2e_db, username="late-refusal", superuser=True)
        plan = await _verified_plan(api, bearer(actor), stock_fleet)
        printer = stock_fleet.printers[1]
        job_id = await _enqueue(api, bearer(actor), printer, plan)
        engine = e2e_db.get_bind()
        fence_won = winner == "command_pending"

        def competing_execution():
            with Session(engine) as control:
                job, _, _, attempt = _stored_dispatch(control, job_id, printer)
                assert attempt is not None
                if fence_won:
                    job.start_requested_at = utcnow()
                    attempt.state = StockAttemptState.COMMAND_PENDING
                    attempt.dispatch_number = job.dispatch_attempts
                else:
                    job.dispatch_attempts += 1
                control.commit()

        stock_fleet.after_upload.append(competing_execution)
        if winner != "new_generation_before_fence":
            stock_fleet.revoke_after_upload.append(actor.id)

        await _dispatch()

        job, lease, saved, attempt = _stored_dispatch(e2e_db, job_id, printer)
        assert job.state == PrintJobState.UPLOADING
        assert saved.hold_reason is None
        assert lease is not None and lease.job_id == job_id
        assert attempt is not None
        if fence_won:
            assert attempt.state is StockAttemptState.COMMAND_PENDING
            assert job.start_requested_at is not None
        else:
            assert job.dispatch_attempts == 2
            assert attempt.state is StockAttemptState.CLAIMED
        assert stock_fleet.starts == []

    @pytest.mark.asyncio
    async def test_skips_new_refusals_across_the_bounded_first_page(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        actor = build_user(e2e_db, username="demoted-page", superuser=True)
        plan = await _verified_plan(api, bearer(actor), stock_fleet)
        artifact = e2e_db.get_one(File, plan["file_id"])
        printer = e2e_db.get_one(Printer, stock_fleet.printers[0])
        jobs = [
            print_job_config(
                artifact,
                printer=printer,
                queue_position=position,
                requested_by=actor.id,
            )
            for position in range(1, 102)
        ]
        e2e_db.add_all(jobs)
        e2e_db.flush()
        selected = print_spools.plan_from_legacy(
            plan["spool_id"], None, plan["spool_filament_id"]
        )
        for job in jobs:
            print_spools.stage_plan(
                e2e_db,
                job,
                selected,
                selection_target=print_spools.VerifiedSpoolTarget(
                    plan["spool_selection_target"]
                ),
            )
        job_ids = {job.id for job in jobs}
        _set_stock_actor(e2e_db, actor.id, authorized=False)
        eligible = await _enqueue(
            api,
            superuser_headers,
            stock_fleet.printers[1],
            {"file_id": plan["file_id"]},
        )
        before = len(stock_fleet.calls)

        assert await _dispatch() == eligible

        saved = e2e_db.exec(select(SpoolReservationPlan)).all()
        assert {row.job_id for row in saved if row.hold_reason is not None} == job_ids
        assert stock_fleet.starts == [1]
        assert len(stock_fleet.calls) == before

    @pytest.mark.asyncio
    async def test_releases_a_worker_hold_when_requester_authority_returns(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        actor = build_user(e2e_db, username="restored-requester", superuser=True)
        plan = await _verified_plan(api, bearer(actor), stock_fleet)
        job_id = await _enqueue(api, bearer(actor), stock_fleet.printers[1], plan)
        _set_stock_actor(e2e_db, actor.id, authorized=False)
        assert await _dispatch() is None

        _set_stock_actor(e2e_db, actor.id, authorized=True)
        assert await _dispatch() is None
        queue = "/api/v1/spoolman/reservations/queue"
        review = await api.get(
            queue, params={"job_id": job_id}, headers=superuser_headers
        )
        assert review.status_code == 200, review.text
        (row,) = review.json()["jobs"]
        assert row["held"] is True
        assert "release" in row["actions"]
        released = await api.post(
            f"{queue}/{job_id}/decision",
            headers={**superuser_headers, "If-Match": row["etag"]},
            json={"action": "release"},
        )
        assert released.status_code == 200, released.text
        assert await _dispatch() == job_id
        assert stock_fleet.starts == [1]
        assert (
            e2e_db.get_one(PrintJob, job_id, populate_existing=True).requested_by
            == actor.id
        )

    @pytest.mark.asyncio
    async def test_queued_upload_failure_releases_its_stock_claim(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        printer = stock_fleet.printers[1]
        job_id = await _enqueue(api, superuser_headers, printer, plan)
        stock_fleet.failures.append("upload")

        assert await _dispatch() == job_id

        job, lease, saved, attempt = _stored_dispatch(e2e_db, job_id, printer)
        assert job.state == PrintJobState.FAILED
        assert job.retryable
        assert saved.hold_reason is None
        assert lease is None and attempt is None
        assert stock_fleet.starts == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("route", ["send", "start"])
    async def test_truncated_start_holds_the_printer(
        self, api, superuser_headers, stock_fleet, e2e_db, route
    ):
        printer = stock_fleet.printers[1]
        stock_fleet.failures.append("truncated_start")
        payload = (
            {"file_id": stock_fleet.plan["file_id"], "start_print": True}
            if route == "send"
            else {"remote_filename": "remote.gcode"}
        )

        response = await api.post(
            f"/api/v1/printers/{printer}/{route}",
            headers=superuser_headers,
            json=payload,
        )

        assert response.status_code == 502, response.text
        assert response.json()["detail"] == "dispatch_outcome_unknown"
        assert stock_fleet.states[1].sim.is_active()
        assert stock_fleet.starts == [1]
        e2e_db.expire_all()
        lease = e2e_db.get_one(PrinterDispatchLease, printer)
        job = e2e_db.get_one(PrintJob, lease.job_id)
        assert job.error == "dispatch_outcome_unknown"
        assert not job.retryable

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failure", ["truncated_start", "start_server_error"])
    async def test_uncertain_start_blocks_queue_replay_until_resolution(
        self, api, superuser_headers, stock_fleet, e2e_db, failure
    ):
        printer = stock_fleet.printers[1]
        job_id = await _enqueue(
            api,
            superuser_headers,
            printer,
            {"file_id": stock_fleet.plan["file_id"], "strategy": "manual"},
        )
        stock_fleet.failures.append(failure)
        path = f"/api/v1/fleet/queue/{job_id}"

        assert await _dispatch() == job_id
        assert stock_fleet.states[1].sim.is_active()
        retry = await api.post(f"{path}/retry", headers=superuser_headers)
        next_job = await _dispatch()

        assert stock_fleet.starts == [1]
        assert next_job is None
        assert retry.status_code == 400, retry.text
        assert retry.json()["detail"] == "queue_job_not_retryable"
        e2e_db.expire_all()
        job = e2e_db.get_one(PrintJob, job_id)
        assert job.spool_selection_target is None
        assert job.state == PrintJobState.FAILED
        assert job.error == "dispatch_outcome_unknown"
        assert not job.retryable
        assert job.start_requested_at is not None
        assert job.start_confirmed_at is None
        assert e2e_db.get_one(PrinterDispatchLease, printer).job_id == job_id

        resolved = await api.post(
            f"{path}/resolve-dispatch",
            headers=superuser_headers,
            json={"resolution": "printed"},
        )
        assert resolved.status_code == 200, resolved.text
        e2e_db.refresh(job)
        assert job.state == PrintJobState.COMPLETED
        assert job.error is None
        assert not job.retryable
        assert e2e_db.get(PrinterDispatchLease, printer) is None
        assert stock_fleet.starts == [1]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failure", ["start_ack", "truncated_start"])
    async def test_queued_lost_ack_retains_its_stock_commitment(
        self, api, superuser_headers, stock_fleet, e2e_db, failure
    ):
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        printer = stock_fleet.printers[1]
        job_id = await _enqueue(api, superuser_headers, printer, plan)
        stock_fleet.failures.append(failure)

        assert await _dispatch() == job_id

        job, lease, saved, attempt = _stored_dispatch(e2e_db, job_id, printer)
        assert job.state == PrintJobState.FAILED
        assert job.error == "dispatch_outcome_unknown"
        assert not job.retryable
        assert saved.hold_reason is None
        assert lease is not None
        assert (
            attempt is not None and attempt.state is StockAttemptState.COMMAND_PENDING
        )
        assert stock_fleet.starts == [1]

        resolved = await api.post(
            f"/api/v1/fleet/queue/{job_id}/resolve-dispatch",
            headers=superuser_headers,
            json={"resolution": "did_not_print"},
        )
        assert resolved.status_code == 200, resolved.text
        job, lease, _, attempt = _stored_dispatch(e2e_db, job_id, printer)
        assert job.error == "operator_confirmed_not_printed"
        assert job.retryable
        assert lease is None and attempt is None
        assert stock_fleet.starts == [1]

    @pytest.mark.asyncio
    async def test_ignores_a_stock_claim_refusal_after_a_queue_edit(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        printer = stock_fleet.printers[1]
        job_id = await _enqueue(api, superuser_headers, printer, plan)
        engine = e2e_db.get_bind()

        def edit_queue_during_observation():
            with Session(engine) as control:
                job = control.get_one(PrintJob, job_id)
                job.queue_position = 73
                job.updated_at = utcnow()
                control.get_one(SystemConfig, 1).spoolman_edit_version += 1
                control.commit()

        stock_fleet.after_inventory.append(edit_queue_during_observation)
        assert await _dispatch() is None

        job, lease, saved, attempt = _stored_dispatch(e2e_db, job_id, printer)
        assert job.state == PrintJobState.QUEUED
        assert job.queue_position == 73
        assert saved.hold_reason is None
        assert lease is None and attempt is None
        assert stock_fleet.starts == []

    @pytest.mark.asyncio
    async def test_holds_a_claim_refused_before_upload(
        self, api, superuser_headers, stock_fleet, e2e_db
    ):
        plan = await _verified_plan(api, superuser_headers, stock_fleet)
        printer = stock_fleet.printers[1]
        job_id = await _enqueue(api, superuser_headers, printer, plan)
        e2e_db.execute(
            text("""
                CREATE TRIGGER change_printer_at_claim
                AFTER UPDATE OF state ON print_jobs
                WHEN NEW.state = 'UPLOADING'
                BEGIN
                    UPDATE printers SET edit_version = edit_version + 1
                    WHERE id = NEW.printer_id;
                END
            """)
        )
        e2e_db.commit()

        assert await _dispatch() == job_id

        job, lease, saved, attempt = _stored_dispatch(e2e_db, job_id, printer)
        assert job.state == PrintJobState.QUEUED
        assert saved.hold_reason is StockReason.SELECTION_CHANGED
        assert lease is None and attempt is None
        assert stock_fleet.states[1].file_contents == {}
        assert stock_fleet.starts == []
