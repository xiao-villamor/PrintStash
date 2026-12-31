"""UltiMaker's local read API must expose live transitions over loopback HTTP."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
import pytest
from printstash_core.printers.models import (
    ProviderError,
    TemperatureSnapshot,
    UltiMakerConfig,
)
from printstash_core.printers.native_queue import NativeQueue
from printstash_core.printers.ultimaker import UltiMakerClient
from printstash_core_testkit import start_server
from printstash_core_testkit.mock_ultimaker import (
    UltiMakerDevice,
    create_app,
    printing_device,
)

from app.db.models import PrinterProvider
from app.modules.printing.printer_provider import (
    UltiMakerProvider,
    build_provider_registry,
)
from tests.factories import printer_config


@pytest.fixture
def printer() -> Iterator[tuple[str, UltiMakerDevice]]:
    app, device = create_app()
    server = start_server(app)
    try:
        yield server.base_url, device
    finally:
        server.stop()


@pytest.mark.asyncio
class TestUltiMakerQueue:
    async def test_submits_a_print(self, tmp_path, printer) -> None:
        url, device = printer
        device.status = "idle"
        path = tmp_path / "part.gcode"
        path.write_bytes(b"G28")

        await NativeQueue(UltiMakerConfig(url), "user:secret").submit(path, path.name)

        assert device.submissions == [b"G28"]
        device.advance()
        snapshot = await UltiMakerClient(url).query_snapshot()
        assert (snapshot.state, snapshot.filename) == ("printing", path.name)
        assert snapshot.print.run_id == device.job_id

    @pytest.mark.parametrize(
        ("pairing", "state"),
        [
            pytest.param("user:other", "idle", id="pairing"),
            pytest.param("user:secret", "wait_cleanup", id="cleanup"),
        ],
    )
    async def test_a_refused_print_is_uncertain(
        self, tmp_path, printer, pairing, state
    ) -> None:
        url, device = printer
        device.status = state
        path = tmp_path / "part.gcode"
        path.write_bytes(b"G28")

        with pytest.raises(ProviderError) as error:
            await NativeQueue(UltiMakerConfig(url), pairing).submit(path, path.name)

        assert error.value.code == "dispatch_outcome_unknown"
        assert device.submissions == []

    @pytest.mark.parametrize(
        ("action", "state", "sent", "reached"),
        [
            pytest.param("pause", "printing", "pause", "paused", id="pause"),
            pytest.param("resume", "paused", "print", "printing", id="resume"),
            pytest.param("cancel", "printing", "abort", "aborted", id="cancel"),
            pytest.param(
                "cancel", "resuming", "abort", "aborted", id="cancel-resuming"
            ),
        ],
    )
    async def test_controls_a_print(
        self, printer, action, state, sent, reached
    ) -> None:
        url, device = printer
        device.status = state

        await getattr(NativeQueue(UltiMakerConfig(url), "user:secret"), action)()

        assert device.controls == [sent]
        device.advance()
        assert device.status == reached

    @pytest.mark.parametrize(
        ("action", "state"),
        [
            pytest.param("pause", "resuming", id="pause-resuming"),
            pytest.param("pause", "paused", id="pause-paused"),
            pytest.param("resume", "pausing", id="resume-pausing"),
            pytest.param("cancel", "wait_cleanup", id="cancel-finished"),
            pytest.param("cancel", "idle", id="cancel-idle"),
        ],
    )
    async def test_sends_no_control_out_of_turn(self, printer, action, state) -> None:
        url, device = printer
        device.status = state

        with pytest.raises(ProviderError) as error:
            await getattr(NativeQueue(UltiMakerConfig(url), "user:secret"), action)()

        assert error.value.code == "provider_command_rejected"
        assert device.controls == []
        assert device.status == state


@pytest.mark.asyncio
class TestUltiMaker:
    async def test_serves_demo(self) -> None:
        server = start_server(printing_device())
        try:
            printer = printer_config(
                provider=PrinterProvider.ULTIMAKER, ultimaker_url=server.base_url
            )
            client = build_provider_registry()(printer)
            assert isinstance(client, UltiMakerProvider)
            snapshot = await client.query_snapshot()
        finally:
            server.stop()

        assert snapshot.state == "printing"
        assert snapshot.filename == "demo.gcode"
        assert snapshot.progress == 0.25226004420178255
        assert snapshot.print.total_duration == 1085
        assert snapshot.print.print_duration is snapshot.print.remaining_minutes is None
        assert snapshot.bed == TemperatureSnapshot(44.4, 60)
        assert snapshot.extruder == TemperatureSnapshot(22.8, 0)
        assert (
            snapshot.temperatures["temperature_sensor nozzle T0"] == snapshot.extruder
        )
        assert snapshot.temperatures[
            "temperature_sensor nozzle T1"
        ] == TemperatureSnapshot(210, 215)

    async def test_reads_all_history_pages(
        self, printer: tuple[str, UltiMakerDevice]
    ) -> None:
        url, device = printer
        start = datetime(2026, 1, 1, tzinfo=UTC)
        device.history = [
            {
                "uuid": str(UUID(int=i, version=4)),
                "name": "cube.gcode",
                "datetime_started": (start + timedelta(hours=i)).isoformat(),
                "result": "Finished",
                "time_elapsed": i,
            }
            for i in range(51, 0, -1)
        ]
        device.history.insert(50, device.history[49].copy())
        client = UltiMakerProvider.build(
            printer_config(provider=PrinterProvider.ULTIMAKER, ultimaker_url=url)
        )
        page = await client.print_history(since=None, limit=51)
        assert page.complete
        assert [run.total_duration_s for run in page.runs] == list(range(1, 52))

    async def test_skips_a_full_page_of_unresolved_jobs(
        self, printer: tuple[str, UltiMakerDevice]
    ) -> None:
        url, device = printer
        device.load_history()
        older = next(row for row in device.history if row["result"] == "Finished")
        device.history = [
            {"uuid": str(UUID(int=index, version=4)), "result": ""}
            for index in range(1000, 1050)
        ] + [older]
        client = UltiMakerProvider.build(
            printer_config(provider=PrinterProvider.ULTIMAKER, ultimaker_url=url)
        )

        page = await client.print_history(since=None, limit=1)

        assert page.complete
        assert [run.run_id for run in page.runs] == [older["uuid"]]

    async def test_replays_history(self, printer: tuple[str, UltiMakerDevice]) -> None:
        url, _ = printer
        async with httpx.AsyncClient(base_url=url, trust_env=False) as http:
            response = await http.post("/emulator/history")
            assert response.status_code == 200
            assert response.json() == {"records": 7}
        page = await UltiMakerClient(url).print_history(since=None, limit=10)
        assert page.complete
        assert [run.total_duration_s for run in page.runs] == [
            1438,
            1905,
            1136,
            1261,
            0,
            0,
        ]
        assert [run.status for run in page.runs] == ["Finished"] * 4 + [
            "Aborted",
            "Failed",
        ]
        assert all(run.print_duration_s is None for run in page.runs)
        assert len({run.run_id for run in page.runs}) == 6
        latest = page.runs[3]
        assert latest.finished_at is not None
        assert (latest.finished_at - latest.started_at).total_seconds() == 1517

    async def test_pages_history(self, printer: tuple[str, UltiMakerDevice]) -> None:
        url, device = printer
        async with httpx.AsyncClient(base_url=url, trust_env=False) as http:
            path = "/api/v1/history/print_jobs"
            assert (await http.get(path)).raise_for_status().json() == []
            device.history.extend({"name": f"{i}.gcode"} for i in range(51, 0, -1))
            page = (await http.get(path)).raise_for_status().json()
            assert len(page) == 50
            assert page[0] == {"name": "51.gcode"}
            assert page[-1] == {"name": "2.gcode"}
            assert (await http.get(path, params={"offset": 1, "count": 1})).json() == [
                {"name": "50.gcode"}
            ]
            assert (await http.get(path, params={"offset": 50})).json() == [
                {"name": "1.gcode"}
            ]
            assert (await http.get(path, params={"offset": 51})).json() == []

    async def test_replays_cleanup(self, printer: tuple[str, UltiMakerDevice]) -> None:
        url, _ = printer
        async with httpx.AsyncClient(base_url=url, trust_env=False) as http:
            (
                await http.post("/emulator/state", params={"status": "wait_cleanup"})
            ).raise_for_status()
            machine = (await http.get("/api/v1/printer")).json()
            job = (await http.get("/api/v1/print_job")).json()
            health = (await http.get("/health")).json()

        assert machine["status"] == "printing"
        assert machine["bed"]["temperature"] == {"current": 22.8, "target": 0}
        assert [
            e["hotend"]["temperature"] for e in machine["heads"][0]["extruders"]
        ] == [{"current": 27.7, "target": 0}, {"current": 27.6, "target": 0}]
        assert job["state"] == "wait_cleanup"
        assert job["progress"] == 1
        assert job["time_elapsed"] == 9249
        assert job["time_total"] == 9248
        assert job["result"] == ""
        assert health == {"requests": 2}

    async def test_native_transitions(
        self, printer: tuple[str, UltiMakerDevice]
    ) -> None:
        url, _ = printer
        async with httpx.AsyncClient(base_url=url, trust_env=False) as http:
            client = UltiMakerClient(url)
            first = await client.query_snapshot()
            assert first.print.run_id is not None
            for status, expected in [
                ("pre_print", "busy"),
                ("printing", "printing"),
                ("pausing", "printing"),
                ("paused", "paused"),
                ("resuming", "paused"),
                ("wait_user_action", "busy"),
                ("post_print", "busy"),
                ("wait_cleanup", "busy"),
                ("finished", "complete"),
                ("aborted", "cancelled"),
                ("failed", "error"),
            ]:
                (
                    await http.post("/emulator/state", params={"status": status})
                ).raise_for_status()
                snapshot = await client.query_snapshot()
                assert snapshot.state == expected, status
                assert snapshot.print.run_id == first.print.run_id
                assert snapshot.filename == "demo.gcode"

            (
                await http.post("/emulator/state", params={"status": "idle"})
            ).raise_for_status()
            idle = await client.query_snapshot()
            assert idle.state == "standby"
            assert idle.filename is idle.progress is idle.print.run_id is None
            assert (await http.get("/api/v1/print_job")).status_code == 404

    @pytest.mark.parametrize(
        ("source", "stage"),
        [
            ("flowsensor", "paused_no_flow"),
            ("gcode", "paused_by_file"),
            ("unknown", None),
        ],
    )
    async def test_says_who_paused_a_print(
        self, printer: tuple[str, UltiMakerDevice], source, stage
    ) -> None:
        url, device = printer
        device.status, device.pause_source = "paused", source

        snapshot = await UltiMakerClient(url).query_status()

        assert snapshot["result"]["status"]["print_stats"]["stage"] == stage

    async def test_a_pause_sent_by_printstash_came_from_an_app(
        self, printer: tuple[str, UltiMakerDevice]
    ) -> None:
        url, device = printer
        await NativeQueue(UltiMakerConfig(url), "user:secret").pause()
        device.advance()

        status = (await UltiMakerClient(url).query_status())["result"]["status"]

        assert status["print_stats"]["stage"] == "paused_by_app"

    async def test_rejects_bad_controls(
        self, printer: tuple[str, UltiMakerDevice]
    ) -> None:
        url, _ = printer
        async with httpx.AsyncClient(base_url=url, trust_env=False) as http:
            assert (
                await http.post("/emulator/state", params={"status": "other"})
            ).status_code == 422
            for key in ("count", "offset"):
                assert (
                    await http.get("/api/v1/history/print_jobs", params={key: -1})
                ).status_code == 422
