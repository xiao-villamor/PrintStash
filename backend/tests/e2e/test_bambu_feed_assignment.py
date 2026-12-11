"""A sliced plate starts with the saved feeds only when the printer confirms them."""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from app.db.models import FileType, PrinterProvider, PrinterStatus
from app.modules.derivatives.producers import derive_gcode
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.printing.printer_provider import BambuLanProvider
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import build_file, build_model, build_printer
from tests.fakes.mock_bambu import FakeFtpTls, make_mqtt_factory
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
            gcode_state="FINISH",
            gcode_file=started["remote_filename"],
            subtask_id=starts[0]["subtask_id"],
        )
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
