"""A person drives a Bambu printer from PrintStash: light, speed, options and card.

Runs against the MQTT emulator and a loopback memory card. Nothing here was
tried on a printer.
"""

import httpx
import pytest

from app.db.models import FileType, PrinterProvider, PrinterStatus, PrintJobState
from app.modules.printing.printer_jobs import dispatch_next
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import build_file, build_model, build_printer
from tests.factories.printers import build_print_job
from tests.factories.stock_reservations import build_sliced_demand
from tests.fakes.bambu_printer import ACCESS_CODE, SERIAL, emulated_printer
from tests.fixtures.three_mf_projects import build_sliced_project

SIGNED_COMMANDS_ONLY = "20000000"


@pytest.fixture
def printer(e2e_db):
    return build_printer(
        e2e_db,
        provider=PrinterProvider.BAMBU_LAN,
        status=PrinterStatus.READY,
        bambu_host="127.0.0.1",
        bambu_serial=SERIAL,
        bambu_access_code=ACCESS_CODE,
    )


@pytest.fixture
def emulated(tmp_path, monkeypatch):
    with emulated_printer(monkeypatch, tmp_path) as bambu:
        yield bambu


class TestBambuCommands:
    @pytest.mark.asyncio
    async def test_drives_the_light_then_the_speed_of_a_print(
        self, api: httpx.AsyncClient, superuser_headers, printer, emulated
    ):
        route = f"/api/v1/printers/{printer.id}"

        lit = await api.post(
            f"{route}/light",
            json={"light": "chamber", "on": True},
            headers=superuser_headers,
        )
        early = await api.post(
            f"{route}/speed-profile",
            json={"profile": "sport"},
            headers=superuser_headers,
        )
        emulated.sim.start("part.gcode")
        faster = await api.post(
            f"{route}/speed-profile",
            json={"profile": "sport"},
            headers=superuser_headers,
        )

        assert (lit.status_code, emulated.panel.light) == (200, True)
        assert (early.status_code, early.json()["detail"]) == (
            409,
            "bambu_not_printing",
        )
        assert (faster.status_code, emulated.panel.speed_level) == (200, 3)

    @pytest.mark.asyncio
    async def test_switches_both_lights_of_a_printer_without_developer_mode(
        self, api: httpx.AsyncClient, superuser_headers, printer, emulated
    ):
        emulated.panel.functions = SIGNED_COMMANDS_ONLY
        emulated.panel.second_light = False

        replies = [
            await api.post(
                f"/api/v1/printers/{printer.id}/light",
                json={"light": light, "on": True},
                headers=superuser_headers,
            )
            for light in ("chamber", "chamber_2")
        ]

        assert [reply.status_code for reply in replies] == [200, 200]
        assert (emulated.panel.light, emulated.panel.second_light) == (True, True)

    @pytest.mark.asyncio
    async def test_starts_a_queued_print_with_the_chosen_options(
        self, api: httpx.AsyncClient, superuser_headers, e2e_db, printer, emulated
    ):
        artifact = build_file(
            e2e_db,
            build_model(e2e_db, "Timelapse demo"),
            filename="project.gcode.3mf",
            file_type=FileType.GCODE,
        )
        get_backend().write_bytes(build_sliced_project(), artifact.path)
        build_sliced_demand(e2e_db, artifact, 1, {0: 12})

        queued = await api.post(
            "/api/v1/fleet/queue",
            json={
                "file_id": artifact.id,
                "plate_index": 1,
                "printer_id": printer.id,
                "start_options": {"timelapse": True, "bed_levelling": False},
            },
            headers=superuser_headers,
        )
        assert queued.status_code == 201, queued.text
        assert await dispatch_next(lambda _: emulated.provider) == queued.json()["id"]

        starts = emulated.sent("print")
        assert len(starts) == 1
        assert (starts[0]["timelapse"], starts[0]["bed_leveling"]) == (True, False)
        assert "flow_cali" not in starts[0]
        assert [name for name in emulated.card.files if name.startswith("cache/")] != []

    @pytest.mark.asyncio
    async def test_keeps_a_timelapse_then_removes_it_from_the_card(
        self, api: httpx.AsyncClient, superuser_headers, printer, emulated
    ):
        card = emulated.card
        card.folders |= {"timelapse"}
        card.files = {"timelapse/video_1.mp4": b"frames" * 1000}
        folder = f"/api/v1/printers/{printer.id}/card/timelapse"

        listed = await api.get(folder, headers=superuser_headers)
        saved = await api.get(
            f"{folder}/content",
            params={"name": "video_1.mp4"},
            headers=superuser_headers,
        )
        removed = await api.delete(
            folder,
            params={"name": "video_1.mp4"},
            headers={**superuser_headers, "If-Match": listed.json()[0]["delete_etag"]},
        )
        left = await api.get(folder, headers=superuser_headers)

        assert saved.content == b"frames" * 1000
        assert removed.status_code == 204, removed.text
        assert (left.json(), card.files) == ([], {})


class TestBambuTimelapses:
    @pytest.mark.asyncio
    async def test_saved_recording_survives_card_removal(
        self, api, superuser_headers, e2e_db, work_engine, printer, emulated
    ):
        job = build_print_job(
            e2e_db,
            build_file(e2e_db, build_model(e2e_db)),
            printer=printer,
            state=PrintJobState.COMPLETED,
        )
        base = f"/api/v1/printers/{printer.id}"
        path = f"{base}/jobs/{job.id}/timelapse"
        emulated.card.folders.add("timelapse")
        emulated.card.files["timelapse/demo.mp4"] = b"frames"
        [file] = (
            await api.get(f"{base}/card/timelapse", headers=superuser_headers)
        ).json()
        response = await api.post(path, json=file, headers=superuser_headers)
        assert response.status_code == 202, response.text
        work_engine.drain()
        emulated.card.files.clear()
        saved = (await api.get(path, headers=superuser_headers)).json()
        assert saved["state"] == "ready", saved
        url = f"{path}/{saved['token']}"
        assert (await api.get(url, headers=superuser_headers)).content == b"frames"
        assert (await api.delete(url, headers=superuser_headers)).status_code == 204
        assert (await api.get(url, headers=superuser_headers)).status_code == 404

    @pytest.mark.asyncio
    async def test_changed_card_file_is_not_attached(
        self, api, superuser_headers, e2e_db, work_engine, printer, emulated
    ):
        job = build_print_job(
            e2e_db,
            build_file(e2e_db, build_model(e2e_db)),
            printer=printer,
            state=PrintJobState.COMPLETED,
        )
        base = f"/api/v1/printers/{printer.id}"
        path = f"{base}/jobs/{job.id}/timelapse"
        emulated.card.folders.add("timelapse")
        emulated.card.files["timelapse/demo.mp4"] = b"frames"
        [file] = (
            await api.get(f"{base}/card/timelapse", headers=superuser_headers)
        ).json()
        emulated.card.files["timelapse/demo.mp4"] = b"frames growing"
        response = await api.post(path, json=file, headers=superuser_headers)
        assert response.status_code == 202, response.text
        work_engine.drain()
        saved = (await api.get(path, headers=superuser_headers)).json()
        assert saved["state"] == "failed", saved
        assert (
            await api.get(f"{path}/{saved['token']}", headers=superuser_headers)
        ).status_code == 404
