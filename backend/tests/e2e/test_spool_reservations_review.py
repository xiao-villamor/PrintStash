"""Administrative reservation review through the live HTTP application."""

from copy import deepcopy

import pytest

from app.modules.administration import runtime_config
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import a_gcode_artifact, build_metadata, build_printer
from tests.factories.stock_reservations import build_plain_demand, build_plain_tool
from tests.fakes.mock_printer import create_app
from tests.fakes.server import start_server

_ROOT = "/api/v1/spoolman/reservations"


@pytest.fixture
def reservation_inventory(e2e_db):
    provider, state = create_app(print_seconds=600)
    state.spools[1]["remaining_weight"] = 100.0
    state.spools[1]["location"] = "Shelf A"
    state.spools[2] = deepcopy(state.spools[1])
    state.spools[2].update(id=2, location="Shelf B")
    server = start_server(provider)
    try:
        runtime_config.set_spoolman_config(
            e2e_db, base_url=f"{server.base_url}/spoolman"
        )
        runtime_config.set_spoolman_enabled(e2e_db, True)
        printer = build_printer(e2e_db, moonraker_url=server.base_url)
        file = a_gcode_artifact(e2e_db, "Reservation test plate")
        get_backend().write_bytes(b"; filament used [g] = 60\nG28\n", file.path)
        build_metadata(e2e_db, file, filament_weight_g=60, material_type="PLA")
        build_plain_demand(e2e_db, file, 60)
        yield file.id, printer.id, state
    finally:
        server.stop()


class TestSpoolReservationReview:
    @pytest.mark.asyncio
    async def test_clears_hold_after_physical_correction(
        self, api, superuser_headers, reservation_inventory, e2e_db
    ):
        from app.db.models import File

        file_id, printer_id, provider = reservation_inventory
        headers = superuser_headers
        build_plain_tool(e2e_db, e2e_db.get_one(File, file_id), 0)
        inventory = await api.get("/api/v1/spoolman/spools", headers=headers)
        roll = next(row for row in inventory.json() if row["id"] == 1)
        requested = {
            "file_id": file_id,
            "printer_id": printer_id,
            "spool_selection_target": roll["selection_target"],
            "spool_plan": [{"spool_id": 1, "spool_filament_id": roll["filament_id"]}],
        }
        queued_jobs = []
        for _ in range(2):
            queued = await api.post(
                "/api/v1/fleet/queue", headers=headers, json=requested
            )
            assert queued.status_code == 201, queued.text
            queued_jobs.append(queued.json())
        _, held = queued_jobs
        job_id = held["id"]
        assert held["stock_held"]
        provider.spools[1]["remaining_weight"] = 130
        material_path = f"/api/v1/printers/{printer_id}/material-state/manual"

        async def load(material):
            result = await api.put(
                material_path,
                headers=headers,
                json={
                    "slots": [
                        {
                            "slot_key": "external",
                            "label": "External spool",
                            "state": "loaded",
                            "material_type": material,
                        }
                    ],
                },
            )
            assert result.status_code == 200, result.text

        async def review():
            response = await api.get(
                _ROOT + "/queue", params={"job_id": job_id}, headers=headers
            )
            assert response.status_code == 200, response.text
            (row,) = response.json()["jobs"]
            return row

        await load("PETG")
        blocked = await review()
        assert blocked["held"] and "release" not in blocked["actions"]
        assert (
            blocked["release_blocker"]["code"]
            == "material_mismatch_confirmation_required"
        )
        await load("PLA")
        ready = await review()
        assert ready["held"] and "release" in ready["actions"]
        assert ready["etag"] == blocked["etag"]
        released = await api.post(
            _ROOT + f"/queue/{job_id}/decision",
            headers={**headers, "If-Match": ready["etag"]},
            json={"action": "release"},
        )
        assert released.status_code == 200, released.text
        after = await review()
        assert not after["held"]
        assert after["planned"] == blocked["planned"]

    @pytest.mark.asyncio
    async def test_preview_queue_review_recovery(
        self, api, superuser_headers, reservation_inventory
    ):
        file_id, printer_id, provider = reservation_inventory
        headers = superuser_headers
        response = await api.get("/api/v1/spoolman/spools", headers=headers)
        assert response.status_code == 200, response.text
        original = next(row for row in response.json() if row["id"] == 1)
        draft = {
            "file_id": file_id,
            "printer_id": printer_id,
            "spool_id": original["id"],
            "spool_filament_id": original["filament_id"],
            "spool_selection_target": original["selection_target"],
        }
        preview = await api.post(
            _ROOT + "/preview",
            headers=headers,
            json={**draft, "mode": "queue", "quantity": 2},
        )
        assert preview.status_code == 200, preview.text
        assert preview.json()["first_short_copy"] == 2

        queued = []
        for _ in range(2):
            response = await api.post(
                "/api/v1/fleet/queue", headers=headers, json=draft
            )
            assert response.status_code == 201, response.text
            queued.append(response.json()["id"])

        response = await api.get(_ROOT + "/queue", headers=headers)
        assert response.status_code == 200, response.text
        review = response.json()
        shortage = review["first_shortage"]
        assert shortage["job_id"] == queued[1]
        (roll,) = shortage["rolls"]
        assert float(roll["shortage_g"]) == 20
        (replacement,) = roll["replacements"]
        assert replacement["loading"]["printer_id"] == printer_id
        assert replacement["location"] == "Shelf B"

        held = next(row for row in review["jobs"] if row["job_id"] == queued[1])
        path = _ROOT + f"/queue/{queued[1]}/decision"
        reselected = await api.post(
            path,
            headers={**headers, "If-Match": held["etag"]},
            json={
                "action": "reselect",
                "spool_selection_target": replacement["spool_selection_target"],
                "spool_plan": [
                    {
                        "spool_id": replacement["spool_id"],
                        "spool_filament_id": replacement["spool_filament_id"],
                    }
                ],
            },
        )
        assert reselected.status_code == 200, reselected.text
        assert reselected.json()["held"]
        released = await api.post(
            path,
            headers={**headers, "If-Match": reselected.headers["ETag"]},
            json={"action": "release"},
        )
        assert released.status_code == 200, released.text

        reloaded = await api.get(_ROOT + "/queue", headers=headers)
        assert reloaded.status_code == 200, reloaded.text
        review = reloaded.json()
        assert review["first_shortage"] is None
        assert not next(row for row in review["jobs"] if row["job_id"] == queued[1])[
            "held"
        ]
        assert provider.file_contents == {}
        assert (
            provider.spools[1]["remaining_weight"]
            == provider.spools[2]["remaining_weight"]
            == 100
        )

    @pytest.mark.asyncio
    async def test_late_estimate_requires_explicit_review(
        self, api, superuser_headers, reservation_inventory, e2e_db
    ):
        _, printer_id, provider = reservation_inventory
        headers = superuser_headers
        file = a_gcode_artifact(e2e_db, "Unpublished plain estimate")
        get_backend().write_bytes(b"; filament used [g] = 60\nG28\n", file.path)
        inventory = await api.get("/api/v1/spoolman/spools", headers=headers)
        roll = next(row for row in inventory.json() if row["id"] == 1)
        requested = {
            "file_id": file.id,
            "printer_id": printer_id,
            "spool_selection_target": roll["selection_target"],
            "spool_plan": [{"spool_id": 1, "spool_filament_id": roll["filament_id"]}],
        }
        created = await api.post("/api/v1/fleet/queue", headers=headers, json=requested)
        assert created.status_code == 201, created.text
        assert created.json()["stock_held"]
        job_id = created.json()["id"]

        async def review():
            result = await api.get(
                _ROOT + "/queue", params={"job_id": job_id}, headers=headers
            )
            assert result.status_code == 200, result.text
            (job,) = result.json()["jobs"]
            return job

        before = await review()
        assert before["held"] and before["reason"] == "demand_unverified"
        assert "release" not in before["actions"]
        assert before["rolls"][0]["stock"]["pending_g"] == "0"
        build_metadata(e2e_db, file, filament_weight_g=60)
        build_plain_demand(e2e_db, file, 60)
        ready = await review()
        assert ready["held"] and ready["planned"] == before["planned"]
        assert ready["rolls"][0]["demand_g"] == "60"
        assert "release" in ready["actions"]
        assert provider.file_contents == {}
        receipt = await api.post(
            _ROOT + f"/queue/{job_id}/decision",
            headers={**headers, "If-Match": ready["etag"]},
            json={"action": "release"},
        )
        assert receipt.status_code == 200, receipt.text
        assert not receipt.json()["held"]
        after = await review()
        assert not after["held"] and after["planned"] == before["planned"]
        assert provider.spools[1]["remaining_weight"] == 100

    @pytest.mark.asyncio
    async def test_companion_reports_an_unused_tool(
        self, api, superuser_headers, e2e_db
    ):
        from app.core.time import utcnow
        from app.db.models import PrintJobState
        from app.modules.printing import (
            print_spools,
            production_attempts,
            spoolman_editing,
        )
        from app.modules.printing.spool_inventory import source
        from tests.factories import build_print_job
        from tests.factories.local_spools import build_local_spool

        rolls = [
            build_local_spool(
                e2e_db,
                name,
                remaining_g=100,
                specifications={"diameter_mm": 2, "density_g_cm3": 1},
            )
            for name in ("Copper", "Silver")
        ]
        target = source.stock_target(*spoolman_editing.read(e2e_db))
        assert target is not None
        job = build_print_job(
            e2e_db,
            a_gcode_artifact(e2e_db, "Local tools"),
            printer=build_printer(e2e_db),
            state=PrintJobState.COMPLETED,
            started_at=utcnow(),
            finished_at=utcnow(),
            filament_used_mm=1000,
        )
        plan = [
            print_spools.PlannedSpool(
                i, print_spools.SpoolSnapshot(roll.id, roll.name, None)
            )
            for i, roll in enumerate(rolls)
        ]
        print_spools.stage_plan(
            e2e_db, job, plan, selection_target=print_spools.VerifiedSpoolTarget(target)
        )
        e2e_db.commit()
        production_attempts.record(
            e2e_db,
            job,
            observed=True,
            end_observed=True,
            terminal_usage=True,
            terminal_filament_mm=1000,
        )
        e2e_db.commit()
        headers = superuser_headers
        review = await api.get(_ROOT + "/queue", headers=headers)
        assert review.status_code == 200, review.text
        [item] = review.json()["accounting"]
        tools = [
            {
                "tool_index": i,
                "spool_id": roll.id,
                "revision": item["local_rolls"][str(roll.id)]["revision"],
                "length_mm": mm,
            }
            for i, (roll, mm) in enumerate(zip(rolls, [1000, 0], strict=True))
        ]
        result = await api.post(
            _ROOT + f"/attempts/{item['attempt_id']}/accounting",
            headers={**headers, "If-Match": item["etag"]},
            json={
                "production_attempt_id": item["production_attempt_id"],
                "tools": tools,
            },
        )
        assert result.status_code == 200, result.text
        stock = await api.get("/api/v1/inventory", headers=headers)
        assert [row["remaining_g"] for row in stock.json()["spools"]] == [96.858, 100]
        assert (await api.get(_ROOT + "/queue", headers=headers)).json()[
            "accounting"
        ] == []
