"""A sliced plate starts with the saved feeds only when the printer confirms them."""

from __future__ import annotations

import io
import json
import zipfile

import pytest
import pytest_asyncio

from app.db.models import FileType, PrinterProvider, PrinterStatus
from app.modules.derivatives.producers import derive_gcode
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.printing.printer_provider import BambuLanProvider
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import build_file, build_model, build_printer
from tests.factories.stock_reservations import build_sliced_demand
from tests.fakes.bambu_printer import ACCESS_CODE, SERIAL, emulated_printer
from tests.fakes.mock_bambu import (
    FakeFtpTls,
    ams_ht,
    make_mqtt_factory,
    normal_ams,
)
from tests.fakes.print_sim import PrintSim
from tests.fixtures.three_mf_projects import build_sliced_project


class TestBambuFeedAssignment:
    @pytest.mark.asyncio
    async def test_selected_plate_assignment_is_held_until_corrected(
        self, api, superuser_headers, e2e_db, monkeypatch
    ):
        model = build_model(e2e_db, "Two plate feed demo")
        artifact = build_file(
            e2e_db, model, filename="project.gcode.3mf", file_type=FileType.GCODE
        )
        package = io.BytesIO(build_sliced_project())
        with zipfile.ZipFile(package, "a") as archive:
            archive.writestr(
                "Metadata/project_settings.config",
                json.dumps({"filament_type": ["PLA"] * 3}),
            )
            archive.writestr(
                "Metadata/slice_info.config",
                """<config><plate><metadata key="index" value="1"/>
                  <filament id="2" type="PLA" color="#FF0000" used_g="1.25"/>
                  </plate><plate><metadata key="index" value="2"/>
                  <filament id="1" type="PLA" color="#445566" used_g="2.5"/>
                  <filament id="3" type="PLA" color="#112233" used_g="4.25"/>
                  </plate></config>""",
            )
        get_backend().write_bytes(package.getvalue(), artifact.path)
        derive_gcode(artifact.id)
        plates = await api.get(
            f"/api/v1/files/{artifact.id}/gcode-plates", headers=superuser_headers
        )
        assert plates.status_code == 200, plates.text
        by_plate = plates.json()["filaments_by_plate"]
        assert [(row["tool_index"], row["used_g"]) for row in by_plate["1"]] == [
            (1, 1.25)
        ]
        assert [(row["tool_index"], row["used_g"]) for row in by_plate["2"]] == [
            (0, 2.5),
            (2, 4.25),
        ]

        serial = "01P00A000000000"
        printer = build_printer(
            e2e_db,
            provider=PrinterProvider.BAMBU_LAN,
            status=PrinterStatus.READY,
            bambu_host="127.0.0.1",
            bambu_serial=serial,
            bambu_access_code="12345678",
        )
        original = {
            "id": "0",
            "tray_type": "PLA",
            "tray_color": "445566FF",
            "tray_uuid": "A1",
        }
        second = {
            "id": "1",
            "tray_type": "PLA",
            "tray_color": "112233FF",
            "tray_uuid": "B1",
        }
        trays = [original, second]
        report = {
            "print": {
                "command": "push_status",
                "msg": 0,
                "gcode_state": "IDLE",
                "ams": {"ams": [{"id": "0", "info": "1", "tray": trays}]},
            }
        }
        factory, wires = make_mqtt_factory(
            PrintSim(total_mm=1000, total_seconds=10, print_seconds=1),
            pushall_report=report,
        )
        provider = BambuLanProvider(
            host="127.0.0.1",
            serial=serial,
            access_code="12345678",
            mqtt_client_factory=factory,
        )
        ftp = FakeFtpTls()
        monkeypatch.setattr(provider, "_ftps_client", lambda: ftp)

        async def publish_to_routing():
            status = await provider.query_status()
            await PrinterHub()._handle_status(printer.id, status["result"]["status"])

        await publish_to_routing()
        request = {"file_id": artifact.id, "plate_index": 2, "printer_id": printer.id}
        route = "/api/v1/fleet/queue"
        missing = await api.post(route, json=request, headers=superuser_headers)
        assert missing.status_code == 409, missing.text
        assert missing.json()["detail"] == "feed_assignment_required"
        selections = [
            {
                "filament_index": 0,
                "slot_key": "ams:0:0",
                "expected_material": "PLA",
                "expected_color": "#445566",
                "expected_tray_uuid": "A1",
            },
            {
                "filament_index": 2,
                "slot_key": "ams:0:1",
                "expected_material": "PLA",
                "expected_color": "#112233",
                "expected_tray_uuid": "B1",
            },
        ]
        accepted = await api.post(
            route,
            json={**request, "feed_assignment": selections},
            headers=superuser_headers,
        )
        assert accepted.status_code == 201, accepted.text
        job_id = accepted.json()["id"]
        assert [row["slot_key"] for row in accepted.json()["feed_assignment"]] == [
            "ams:0:0",
            "ams:0:1",
        ]

        # Routing still sees the original observation. The start session catches
        # the replacement color just before it would publish the print command.
        trays[0] = {**original, "tray_color": "FF6633FF"}
        assert await dispatch_next(lambda _: provider) == job_id
        queue = await api.get(route, headers=superuser_headers)
        held = next(row for row in queue.json() if row["id"] == job_id)
        assert held["state"] == "queued"
        assert held["hold_reason"] == "feed_color_changed"
        assert await dispatch_next(lambda _: provider) is None
        assert not [
            body for wire in wires for body in wire.published if "print" in body
        ]
        await publish_to_routing()

        selections[0]["expected_color"] = "#FF6633"
        changed = await api.patch(
            f"{route}/{job_id}",
            headers=superuser_headers,
            json={
                "expected_updated_at": held["updated_at"],
                "feed_assignment": selections,
            },
        )
        assert changed.status_code == 200, changed.text
        assert changed.json()["hold_reason"] is None
        assert changed.json()["feed_assignment"][0]["expected_color"] == "#FF6633"

        trays[0].update(tray_uuid="A2", tag_uid="01020304", remain=80)
        assert await dispatch_next(lambda _: provider) == job_id
        starts = [
            body["print"]
            for wire in wires
            for body in wire.published
            if "print" in body
        ]
        assert len(starts) == 1
        assert starts[0]["param"] == "Metadata/plate_2.gcode"
        assert starts[0]["ams_mapping"] == [0, -1, 1]
        history = await api.get(
            f"/api/v1/printers/{printer.id}/jobs", headers=superuser_headers
        )
        assert history.status_code == 200, history.text
        started = next(row for row in history.json() if row["id"] == job_id)
        assert started["feed_assignment"][0]["spool_replaced"] is True
        assert started["feed_assignment"][0]["expected_tray_uuid"] == "A2"

        trays[0]["remain"] = 76
        report["print"].update(
            gcode_file=started["remote_filename"],
            subtask_id=starts[0]["subtask_id"],
        )
        for state in ("RUNNING", "FINISH"):
            report["print"]["gcode_state"] = state
            await publish_to_routing()
        history = await api.get(
            f"/api/v1/printers/{printer.id}/jobs", headers=superuser_headers
        )
        finished = next(row for row in history.json() if row["id"] == job_id)
        assert finished["feed_assignment"][0]["printer_estimated_usage_pct_points"] == 4
        assert (
            finished["feed_assignment"][1]["printer_estimated_usage_pct_points"] is None
        )

    @pytest.mark.asyncio
    async def test_a_multicolor_plate_starts_beside_an_ams_ht(
        self, api, superuser_headers, e2e_db, tmp_path, monkeypatch
    ):
        artifact = build_file(
            e2e_db,
            build_model(e2e_db, "Two colors beside an AMS HT"),
            filename="project.gcode.3mf",
            file_type=FileType.GCODE,
        )
        get_backend().write_bytes(build_sliced_project(), artifact.path)
        plate = build_sliced_demand(e2e_db, artifact, 2, {0: 30, 1: 30})
        plate.project_filament_count = 2
        e2e_db.add(plate)
        printer = build_printer(
            e2e_db,
            provider=PrinterProvider.BAMBU_LAN,
            status=PrinterStatus.READY,
            bambu_host="127.0.0.1",
            bambu_serial=SERIAL,
            bambu_access_code=ACCESS_CODE,
        )
        choice = {"expected_material": "PLA", "expected_color": "#445566"}
        request = {"file_id": artifact.id, "plate_index": 2, "printer_id": printer.id}

        with emulated_printer(monkeypatch, tmp_path) as bambu:
            bambu.panel.feeds = [normal_ams(0), ams_ht(128)]
            status = await bambu.provider.query_status()
            await PrinterHub()._handle_status(printer.id, status["result"]["status"])
            refused = await api.post(
                "/api/v1/fleet/queue",
                json={
                    **request,
                    "feed_assignment": [
                        {**choice, "filament_index": 0, "slot_key": "ams:0:0"},
                        {**choice, "filament_index": 1, "slot_key": "ams:128:0"},
                    ],
                },
                headers=superuser_headers,
            )
            queued = await api.post(
                "/api/v1/fleet/queue",
                json={
                    **request,
                    "feed_assignment": [
                        {**choice, "filament_index": 0, "slot_key": "ams:0:2"},
                        {**choice, "filament_index": 1, "slot_key": "ams:0:1"},
                    ],
                },
                headers=superuser_headers,
            )
            assert queued.status_code == 201, queued.text
            started = await dispatch_next(lambda _: bambu.provider)

        assert (refused.status_code, refused.json()["detail"]) == (
            409,
            "feed_mapping_unsupported",
        )
        assert started == queued.json()["id"]
        (start,) = bambu.sent("print")
        assert start["ams_mapping"] == [2, 1]
        assert start["use_ams"] is True

    @pytest.mark.asyncio
    async def test_every_start_path_shares_an_uncertain_dispatch_lease(
        self, api, superuser_headers, e2e_db, monkeypatch
    ):
        from app.api.v1 import printers
        from app.modules.printing.printer_jobs import dispatch_next
        from app.modules.printing.printer_provider import ProviderError
        from tests.factories import a_gcode_artifact

        printer = build_printer(
            e2e_db,
            provider=PrinterProvider.BAMBU_LAN,
            status=PrinterStatus.READY,
            bambu_host="127.0.0.1",
            bambu_serial="01P00A000000000",
            bambu_access_code="12345678",
        )
        artifact = a_gcode_artifact(e2e_db, "Uncertain start demo")
        get_backend().write_bytes(b"G28\n", artifact.path)
        factory, wires = make_mqtt_factory(
            PrintSim(total_mm=1000, total_seconds=10, print_seconds=1)
        )
        provider = BambuLanProvider(
            host="127.0.0.1",
            serial=printer.bambu_serial,
            access_code="12345678",
            mqtt_client_factory=factory,
        )
        monkeypatch.setattr(provider, "_ftps_client", FakeFtpTls)
        monkeypatch.setattr(printers, "_provider_client", lambda *_: provider)

        async def lose_ack(_filename):
            # What the Bambu client raises when the start was published but its
            # acknowledgement never arrived.
            raise ProviderError(
                "dispatch_outcome_unknown", code="dispatch_outcome_unknown"
            )

        monkeypatch.setattr(provider, "start", lose_ack)
        path = f"/api/v1/printers/{printer.id}"
        send = await api.post(
            f"{path}/send",
            json={"file_id": artifact.id, "start_print": True},
            headers=superuser_headers,
        )
        assert send.status_code == 502, send.text
        assert send.json()["detail"] == "dispatch_outcome_unknown"
        jobs = await api.get(f"{path}/jobs", headers=superuser_headers)
        job = jobs.json()[0]
        assert job["error"] == "dispatch_outcome_unknown"
        assert job["retryable"] is False
        observed_network_calls = len(wires)
        blocked = await api.post(
            f"{path}/start",
            json={"remote_filename": "remote.gcode"},
            headers=superuser_headers,
        )
        assert blocked.status_code == 409, blocked.text
        queued = await api.post(
            "/api/v1/fleet/queue",
            headers=superuser_headers,
            json={"file_id": artifact.id, "printer_id": printer.id},
        )
        assert queued.status_code == 201, queued.text
        assert await dispatch_next(lambda _: provider) is None
        assert len(wires) == observed_network_calls

        resolve = f"/api/v1/fleet/queue/{job['id']}/resolve-dispatch"
        denied = await api.post(resolve, json={"resolution": "did_not_print"})
        assert denied.status_code == 401
        from app.db.models import PrinterRole
        from app.modules.identity.auth import create_access_token
        from tests.factories import build_user, grant_printer_role

        viewer = build_user(e2e_db, username="dispatch-viewer")
        grant_printer_role(e2e_db, viewer, printer, PrinterRole.VIEW)
        token = create_access_token(viewer.id, viewer.username, scope="user")
        denied = await api.post(
            resolve,
            json={"resolution": "did_not_print"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert denied.status_code == 403

        resolution = await api.post(
            resolve, json={"resolution": "did_not_print"}, headers=superuser_headers
        )
        assert resolution.status_code == 200, resolution.text
        assert resolution.json()["retryable"] is True
        assert await dispatch_next(lambda _: provider) == queued.json()["id"]


@pytest_asyncio.fixture
async def managed_bambu_mapping(api, superuser_headers, e2e_db, monkeypatch, request):
    import httpx

    from app.modules.administration import runtime_config
    from app.modules.printing import spoolman, spoolman_editing

    shared = getattr(request, "param", False)
    artifact = build_file(
        e2e_db,
        build_model(e2e_db),
        filename="managed.gcode.3mf",
        file_type=FileType.GCODE,
    )
    get_backend().write_bytes(build_sliced_project(), artifact.path)
    plate = build_sliced_demand(e2e_db, artifact, 2, {0: 30, 1: 30})
    plate.project_filament_count = 2
    e2e_db.add(plate)
    printer = build_printer(
        e2e_db,
        provider=PrinterProvider.BAMBU_LAN,
        bambu_serial="01P00A000000000",
        provider_material_sync_enabled=True,
    )
    factory, wires = make_mqtt_factory(
        PrintSim(total_mm=1000, total_seconds=10, print_seconds=1),
        pushall_report={
            "print": {
                "command": "push_status",
                "msg": 0,
                "gcode_state": "IDLE",
                "ams": {
                    "ams": [
                        {
                            "id": "0",
                            "info": "1",
                            "tray": [
                                {
                                    "id": str(index),
                                    "tray_type": "PLA",
                                    "tray_color": "FF0000FF",
                                }
                                for index in range(2)
                            ],
                        }
                    ]
                },
            }
        },
    )
    provider = BambuLanProvider(
        host="127.0.0.1",
        serial=printer.bambu_serial,
        access_code="12345678",
        mqtt_client_factory=factory,
    )
    ftp = FakeFtpTls()
    monkeypatch.setattr(provider, "_ftps_client", lambda: ftp)
    status = await provider.query_status()
    await PrinterHub()._handle_status(printer.id, status["result"]["status"])

    runtime_config.set_spoolman_config(e2e_db, base_url="http://ams-stock.invalid")
    runtime_config.set_spoolman_enabled(e2e_db, True)
    edit, config = spoolman_editing.read(e2e_db)

    def stock_response(request):
        assert request.url.host == "ams-stock.invalid"
        return httpx.Response(
            200,
            json=[
                {
                    "id": index,
                    "remaining_weight": 60 if shared else 40,
                    "filament": {"id": 8, "material": "PLA", "color_hex": "FF0000"},
                }
                for index in (1, 2)
            ],
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(stock_response)
    ) as stock:
        monkeypatch.setattr(spoolman, "get_http_client", lambda: stock)
        response = await api.post(
            "/api/v1/fleet/queue",
            headers=superuser_headers,
            json={
                "printer_id": printer.id,
                "file_id": artifact.id,
                "plate_index": 2,
                "spool_selection_target": spoolman_editing.inventory_target(
                    edit, config
                ),
                "spool_plan": [
                    {"tool_index": tool, "spool_id": 1 if shared else tool + 1}
                    for tool in range(2)
                ],
                "feed_assignment": [
                    {
                        "filament_index": tool,
                        "slot_key": "ams:0:0" if shared else f"ams:0:{tool}",
                        "expected_material": "PLA",
                        "expected_color": "#FF0000",
                    }
                    for tool in range(2)
                ],
            },
        )
        assert response.status_code == 201, response.text
        yield response.json()["id"], printer.id, provider, ftp, wires


class TestManagedBambuFeedMapping:
    @pytest.mark.asyncio
    async def test_withholds_claim_for_contradictory_plan(
        self, e2e_db, managed_bambu_mapping
    ):
        from sqlmodel import select

        from app.db.models import (
            PrinterDispatchLease,
            PrintJobFeedAssignment,
            SpoolReservationAttempt,
            SpoolReservationPlan,
            StockReason,
        )

        job_id, printer_id, provider, ftp, _ = managed_bambu_mapping
        feed = e2e_db.get_one(PrintJobFeedAssignment, (job_id, 1))
        feed.slot_key = "ams:0:0"
        e2e_db.commit()

        await dispatch_next(lambda _: provider)

        e2e_db.expire_all()
        assert e2e_db.get_one(SpoolReservationPlan, job_id).hold_reason == (
            StockReason.SELECTION_CHANGED
        )
        assert not ftp.files
        assert e2e_db.get(PrinterDispatchLease, printer_id) is None
        assert e2e_db.exec(select(SpoolReservationAttempt)).first() is None

    @pytest.mark.parametrize("conflict", [False, True])
    @pytest.mark.asyncio
    async def test_refuses_stale_mapping_at_publish(
        self, e2e_db, managed_bambu_mapping, monkeypatch, conflict
    ):
        from sqlmodel import Session, select

        from app.db.models import (
            PrinterDispatchLease,
            PrintJob,
            PrintJobFeedAssignment,
            PrintJobState,
            SpoolReservationAttempt,
            SpoolReservationPlan,
            StockReason,
        )

        job_id, printer_id, provider, _, wires = managed_bambu_mapping
        upload = provider.upload
        engine = e2e_db.get_bind()

        async def change_feeds_after_upload(*args, **kwargs):
            await upload(*args, **kwargs)
            with Session(engine) as control:
                first = control.get_one(PrintJobFeedAssignment, (job_id, 0))
                second = control.get_one(PrintJobFeedAssignment, (job_id, 1))
                if not conflict:
                    first.slot_key = "ams:0:1"
                second.slot_key = "ams:0:0"
                control.commit()

        monkeypatch.setattr(provider, "upload", change_feeds_after_upload)
        await dispatch_next(lambda _: provider)

        assert not [
            body for wire in wires for body in wire.published if "print" in body
        ]
        e2e_db.expire_all()
        job = e2e_db.get_one(PrintJob, job_id)
        assert job.state == PrintJobState.QUEUED
        assert job.start_requested_at is None
        assert e2e_db.get_one(SpoolReservationPlan, job_id).hold_reason == (
            StockReason.SELECTION_CHANGED
        )
        assert e2e_db.exec(select(SpoolReservationAttempt)).first() is None
        assert e2e_db.get(PrinterDispatchLease, printer_id) is None

    @pytest.mark.parametrize("managed_bambu_mapping", [True], indirect=True)
    @pytest.mark.asyncio
    async def test_freezes_combined_demand_of_a_shared_pair(
        self, e2e_db, managed_bambu_mapping
    ):
        from decimal import Decimal

        from sqlmodel import select

        from app.db.models import SpoolReservationAttempt

        job_id, _, provider, _, wires = managed_bambu_mapping
        assert await dispatch_next(lambda _: provider) == job_id

        (start,) = [
            body["print"]
            for wire in wires
            for body in wire.published
            if "print" in body
        ]
        assert start["ams_mapping"] == [0, 0]
        attempt = e2e_db.exec(select(SpoolReservationAttempt)).one()
        assert attempt.demands_g.keys() == {"1"}
        assert Decimal(attempt.demands_g["1"]) == Decimal(60)


class TestManagedBambuConsumption:
    @pytest_asyncio.fixture
    async def running(
        self, api, superuser_headers, e2e_db, managed_bambu_mapping, monkeypatch
    ):
        """A started print, what the inventory holds, and the printer's next report."""
        import httpx

        from app.modules.administration import runtime_config
        from app.modules.printing import printer_hub, spoolman

        monkeypatch.setattr(printer_hub, "_JOB_PROGRESS_WRITE_INTERVAL_S", 0)
        job_id, printer_id, provider, _, wires = managed_bambu_mapping
        runtime_config.set_spoolman_write_enabled(e2e_db, True)
        assert await dispatch_next(lambda _: provider) == job_id
        balances = {1: 40.0, 2: 40.0, 3: 40.0}

        def inventory(request):
            spool_id = int(request.url.path.split("/spool/")[1].split("/")[0])
            if request.method == "PUT":
                balances[spool_id] -= json.loads(request.content)["use_weight"]
            return httpx.Response(200, json={"id": spool_id})

        charging = httpx.AsyncClient(transport=httpx.MockTransport(inventory))
        monkeypatch.setattr(spoolman, "get_http_client", lambda: charging)
        (start,) = [
            body["print"]
            for wire in wires
            for body in wire.published
            if "print" in body
        ]
        history = f"/api/v1/printers/{printer_id}/jobs"
        jobs = await api.get(history, headers=superuser_headers)
        (sent,) = [row for row in jobs.json() if row["id"] == job_id]
        hub = PrinterHub()
        report = wires[0].pushall_report["print"]
        report.update(
            gcode_file=sent["remote_filename"], subtask_id=start["subtask_id"]
        )

        async def says(state, percent, *, trays=None, **ams):
            report.update(gcode_state=state, mc_percent=percent, layer_num=1)
            report["ams"].update(ams)
            if trays is not None:
                report["ams"]["ams"][0]["tray"] = trays
            status = await provider.query_status()
            await hub._handle_status(printer_id, status["result"]["status"])

        yield balances, says
        await charging.aclose()

    @pytest.mark.asyncio
    async def test_a_finished_print_charges_each_spool_its_sliced_weight(
        self, api, superuser_headers, running
    ):
        from tests.e2e._jobs import settle

        balances, says = running

        await says("RUNNING", 40)
        await says("FINISH", 100)
        settle()

        assert balances == {1: 10.0, 2: 10.0, 3: 40.0}
        receipts = await api.get(
            "/api/v1/spoolman/consumption-receipts?status=all",
            headers=superuser_headers,
        )
        assert receipts.status_code == 200, receipts.text
        assert sorted(
            (row["spool_id"], row["grams"], row["basis"], row["state"])
            for row in receipts.json()["items"]
        ) == [(1, 30.0, "estimated", "applied"), (2, 30.0, "estimated", "applied")]

    @pytest.mark.asyncio
    async def test_a_backup_tray_is_charged_once_its_spool_is_named(
        self, api, superuser_headers, e2e_db, running
    ):
        from app.modules.printing import spoolman_editing
        from tests.e2e._jobs import settle

        balances, says = running
        red = {"tray_type": "PLA", "tray_color": "FF0000FF"}
        after = [{"id": "0", "tray_type": ""}, {"id": "1", **red}, {"id": "2", **red}]

        await says("RUNNING", 20, tray_now="0")
        await says("RUNNING", 50, tray_now="2", trays=after)
        await says("FINISH", 100)
        settle()

        assert balances == {1: 25.0, 2: 10.0, 3: 40.0}
        receipts = await api.get(
            "/api/v1/spoolman/consumption-receipts", headers=superuser_headers
        )
        (unknown,) = receipts.json()["items"]
        assert (unknown["spool_id"], unknown["feed_key"], unknown["grams"]) == (
            None,
            "ams:0:2",
            15.0,
        )

        path = f"/api/v1/spoolman/consumption-receipts/{unknown['id']}"
        current = await api.get(path, headers=superuser_headers)
        target = spoolman_editing.inventory_target(*spoolman_editing.read(e2e_db))
        e2e_db.rollback()
        named = await api.post(
            f"{path}/spool",
            headers={**superuser_headers, "If-Match": current.headers["ETag"]},
            json={"spool_id": 3, "spool_selection_target": target},
        )
        assert named.status_code == 200, named.text
        settle()

        assert balances == {1: 25.0, 2: 10.0, 3: 25.0}
