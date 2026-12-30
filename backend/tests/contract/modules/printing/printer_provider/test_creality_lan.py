"""Replay stock K1C state changes over an actual LAN WebSocket.

A monitor answers heartbeats and never sends a printer command, including during
stop transitions. A start is sent once, and never with a filament station attached.
The emulator holds each update until this test advances it.
"""

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI, WebSocket
from printstash_core.printers import (
    CrealityLanConfig,
    PrinterSnapshot,
    ProviderError,
    RunOutcome,
    creality_lan,
)
from printstash_core.printers.creality_lan import CrealityLanClient
from printstash_core.printers.native_queue import NativeQueue
from printstash_core_testkit.mock_creality import CrealityDevice, create_app
from starlette.responses import RedirectResponse

from tests.fakes.server import start_server

ROOT = "/usr/data/printer_data/gcodes"


async def replay(emulator: FastAPI, device: CrealityDevice) -> list[PrinterSnapshot]:
    server = start_server(emulator)
    seen: list[PrinterSnapshot] = []
    stop = asyncio.Event()

    async def receive(snapshot: PrinterSnapshot) -> None:
        seen.append(snapshot)
        if not device.advance():
            stop.set()

    try:
        client = CrealityLanClient(f"ws://127.0.0.1:{server.port}")
        async with asyncio.timeout(5):
            await client.subscribe_snapshots(receive, stop_event=stop)
    finally:
        server.stop()
    assert device.commands == 0
    return seen


@asynccontextmanager
async def listed(others: int) -> AsyncGenerator[tuple[NativeQueue, CrealityDevice]]:
    """An idle printer that demands heartbeats and lists cube.gcode after others."""
    emulator, device = create_app("k2")
    device.files = [f"{ROOT}/{index:060}.gcode" for index in range(others)]
    device.files.append(f"{ROOT}/cube.gcode")
    device.heartbeat_seconds = 5
    server = start_server(emulator)
    try:
        yield (
            NativeQueue(CrealityLanConfig(f"ws://127.0.0.1:{server.port}"), "enabled"),
            device,
        )
    finally:
        server.stop()


class TestCrealityLan:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("state", "progress", "elapsed", "layer", "total"),
        [
            pytest.param(0, 0, 0, 0, 0, id="standby"),
            pytest.param(2, 100, 120, 2, 2, id="completed"),
            pytest.param(4, 10, 12, 1, 2, id="cancelled"),
        ],
    )
    async def test_recovers_unchanged_start_readings(
        self, state, progress, elapsed, layer, total
    ):
        emulator, device = create_app()
        previous = {
            "state": state,
            "printFileName": "demo.gcode" if state else "",
            "printId": "123" if state else "",
            "printStartTime": 1700000000 if state else 0,
            "printProgress": progress,
            "printJobTime": elapsed,
            "usedMaterialLength": elapsed,
            "layer": layer,
            "TotalLayer": total,
        }
        start = {
            "state": 1,
            "printFileName": "demo.gcode",
            "printId": "124",
            "printStartTime": 1700000200,
            "printProgress": 0,
            "printJobTime": 0,
            "usedMaterialLength": 0,
            "printLeftTime": 120,
            "layer": 1,
            "TotalLayer": 2,
        }
        device.frames = [
            previous,
            {key: value for key, value in start.items() if previous.get(key) != value},
            {"printJobTime": 7, "usedMaterialLength": 7, "printProgress": 5},
        ]

        _, started, moving = await replay(emulator, device)

        assert (
            started.progress
            == started.print.print_duration
            == started.print.filament_used
            == 0
        )
        assert (
            started.print.external_current_layer
            == moving.print.external_current_layer
            == 1
        )
        assert (
            started.print.external_total_layers
            == moving.print.external_total_layers
            == 2
        )
        assert moving.progress == 0.05
        assert moving.print.print_duration == moving.print.filament_used == 7
        assert device.connections == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("trace", "states", "usage"),
        [
            ("start", ["cancelled", "busy", "printing"], None),
            ("finish", ["printing", "complete", "standby"], 3984),
            ("runout", ["printing", "paused", "cancelled"], 102),
            ("cancel", ["standby", "busy", "printing", "cancelled"], None),
            ("k2", ["cancelled", "busy", "printing", "cancelled"], None),
            ("k3", ["printing", "complete", "standby"], 6468),
        ],
    )
    async def test_replays_recorded_transitions(self, trace, states, usage):
        emulator, device = create_app(trace)

        seen = await replay(emulator, device)

        assert device.connections == 1
        assert [
            s.state
            for i, s in enumerate(seen)
            if i == 0 or seen[i - 1].state != s.state
        ] == states
        terminal = next(
            (s for s in reversed(seen) if s.state in ("cancelled", "complete")), None
        )
        if trace == "start":
            assert seen[-1].filename == "demo0.gcode"
            assert seen[-1].print.run_id == "124"
            assert seen[-1].print.run_started_at == 1700000100
        else:
            assert terminal is not None
            assert terminal.print.filament_used == usage

    @pytest.mark.asyncio
    async def test_keeps_preparation_progress_through_a_late_id(self):
        emulator, device = create_app("k2-pro")

        seen = await replay(emulator, device)

        started, identified = [s for s in seen if s.state == "printing"][:2]
        assert started.filename == identified.filename == "demo1.gcode"
        assert started.print.run_id is None
        assert identified.print.run_id == "124"
        assert (
            started.print.run_started_at
            == identified.print.run_started_at
            == 1700000100
        )
        assert started.progress == identified.progress == 0
        assert started.print.filament_used is started.print.print_duration is None
        assert device.connections == 1

    @pytest.mark.asyncio
    async def test_polls_an_in_progress_job(self):
        emulator, device = create_app("finish")
        server = start_server(emulator)
        try:
            client = CrealityLanClient(f"ws://127.0.0.1:{server.port}")
            assert device.advance()
            assert device.advance()
            assert device.advance()

            snapshot = await client.query_snapshot()

            assert snapshot.state == "printing"
            assert snapshot.progress == 1
            assert snapshot.print.filament_used == 3984
            assert snapshot.print.print_duration == 1956
            assert snapshot.print.remaining_minutes == 2
            assert device.commands == 0
        finally:
            server.stop()

    @pytest.mark.asyncio
    async def test_refuses_redirects(self):
        emulator, device = create_app("finish")
        target = start_server(emulator)
        redirect = FastAPI()

        @redirect.websocket("/")
        async def request(socket: WebSocket):
            await socket.send_denial_response(
                RedirectResponse(f"ws://127.0.0.1:{target.port}/")
            )

        server = start_server(redirect)
        try:
            client = CrealityLanClient(f"ws://127.0.0.1:{server.port}")
            with pytest.raises(ProviderError) as error:
                await client.info()

            assert error.value.code == "provider_transport_error"
            assert device.connections == 0
        finally:
            server.stop()
            target.stop()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("trace", "state", "usage", "minutes", "temperature"),
        [
            ("k1", "complete", 14016, None, 44.78),
            ("k1-max", "complete", 9809, None, 26.02),
            ("hi", "printing", 6403, 1184, 250.13),
            ("ender-ke", "cancelled", 30, None, 140),
            ("k2", "cancelled", 0, None, 104.97),
            ("k2-plus", "standby", None, None, 29.89),
            ("k2-pro", "standby", None, None, 28.59),
            ("k3", "printing", 6364, 2, 201.04),
        ],
    )
    async def test_supports_family_readings(
        self, trace, state, usage, minutes, temperature
    ):
        emulator, device = create_app(trace)
        server = start_server(emulator)
        try:
            snapshot = await CrealityLanClient(
                f"ws://127.0.0.1:{server.port}"
            ).query_snapshot()
        finally:
            server.stop()
        assert snapshot.state == state
        assert snapshot.print.filament_used == usage
        assert snapshot.print.remaining_minutes == minutes
        assert snapshot.extruder is not None
        assert snapshot.extruder.temperature == temperature
        assert device.commands == 0

    @pytest.mark.asyncio
    async def test_loads_an_independent_poll_after_a_restart(self):
        emulator, device = create_app("k2-pro")
        while device.frames[device.position].get("state") != 1:
            assert device.advance()
        server = start_server(emulator)
        try:
            client = CrealityLanClient(f"ws://127.0.0.1:{server.port}")
            snapshot = await client.query_snapshot()
            assert snapshot.filename == "demo1.gcode"
            assert snapshot.print.run_id is None
            assert snapshot.progress == 0
            assert device.advance()
            updated = await client.query_snapshot()
            assert updated.print.run_id == "124"
            assert updated.print.run_started_at == snapshot.print.run_started_at
        finally:
            server.stop()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "scenario", ["legacy", "modern", "missing", "busy", "foreign"]
    )
    async def test_starts_listed_file(self, monkeypatch, scenario):
        monkeypatch.setattr(creality_lan, "_UPLOAD_INDEXING_S", 0)
        emulator = FastAPI()
        commands = []
        root = "/usr/data/printer_data/gcodes"
        filename = "cube.gcode"

        @emulator.websocket("/")
        async def socket(ws: WebSocket):
            await ws.accept()
            if commands:
                await ws.send_json({"state": 1, "printFileName": filename})
                return
            await ws.send_json({"state": 0})
            assert await ws.receive_json() == {
                "method": "get",
                "params": {"reqGcodeFile": 1},
            }
            if scenario == "busy":
                await ws.send_json({"state": 5})
            elif scenario == "legacy":
                await ws.send_json(
                    {
                        "retGcodeFileInfo": {
                            "fileInfo": f"bad;{root}:other.gcode:7:1;{root}:{filename}:12:1;"
                        }
                    }
                )
            else:
                path = {
                    "missing": f"{root}/other.gcode",
                    "foreign": "/tmp/cube.gcode",
                }.get(scenario, f"{root}/{filename}")
                await ws.send_json({"retGcodeFileInfo2": [{"path": path}]})
            message = await ws.receive()
            if message["type"] == "websocket.receive":
                commands.append(message["text"])

        server = start_server(emulator)
        try:
            queue = NativeQueue(
                CrealityLanConfig(f"ws://127.0.0.1:{server.port}"), "enabled"
            )
            if scenario in ("legacy", "modern"):
                await queue.start(filename)
                assert [json.loads(command) for command in commands] == [
                    {
                        "method": "set",
                        "params": {"opGcodeFile": f"printprt:{root}/{filename}"},
                    }
                ]
            else:
                with pytest.raises(ProviderError):
                    await queue.start(filename)
                assert not commands
        finally:
            server.stop()

    @pytest.mark.asyncio
    async def test_keeps_the_connection_of_a_printer_that_demands_an_answer(self):
        emulator, device = create_app("finish")
        device.heartbeat_seconds = 0.1
        server = start_server(emulator)
        stop = asyncio.Event()
        states = []

        async def receive(snapshot: PrinterSnapshot) -> None:
            states.append(snapshot.state)

        async def play() -> None:
            while device.heartbeats_answered < 5 and not device.dropped:
                await asyncio.sleep(0.02)
            while device.advance():
                pass
            while states[-1:] != ["standby"]:
                await asyncio.sleep(0.02)
            stop.set()

        try:
            client = CrealityLanClient(f"ws://127.0.0.1:{server.port}")
            async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
                tasks.create_task(client.subscribe_snapshots(receive, stop_event=stop))
                tasks.create_task(play())
        finally:
            server.stop()

        assert (device.connections, device.dropped, device.commands) == (1, 0, 0)
        assert states[0] == "printing"

    @pytest.mark.asyncio
    async def test_starts_from_a_listing_larger_than_the_usual_message(self):
        async with listed(20_000) as (queue, device):
            await queue.start("cube.gcode")

        assert device.starts == [f"{ROOT}/cube.gcode"]
        assert device.heartbeats_answered > 0

    @pytest.mark.asyncio
    async def test_refuses_a_listing_beyond_its_limit(self, monkeypatch):
        monkeypatch.setattr(creality_lan, "_FILE_LISTING_BYTES", 1024 * 1024)
        async with listed(20_000) as (queue, device):
            with pytest.raises(ProviderError) as error:
                await queue.start("cube.gcode")

        assert error.value.code == "printer_file_list_too_large"
        assert device.starts == []

    @pytest.mark.asyncio
    async def test_sends_no_start_with_a_cfs_connected(self):
        async with listed(1) as (queue, device):
            device.cfs = True
            with pytest.raises(ProviderError) as error:
                await queue.start("cube.gcode")

        assert error.value.code == "feed_mapping_unsupported"
        assert device.starts == []

    @pytest.mark.asyncio
    async def test_lists_again_until_a_fresh_upload_appears(self):
        async with listed(1) as (queue, device):
            device.unindexed = 1
            await queue.start("cube.gcode")

        assert device.starts == [f"{ROOT}/cube.gcode"]

    @pytest.mark.asyncio
    async def test_keeps_the_connection_of_a_start_open(self):
        async with listed(1) as (queue, device):
            device.drops_hurried_starts = True
            await queue.start("cube.gcode")

        assert device.starts == [f"{ROOT}/cube.gcode"]

    @pytest.mark.asyncio
    async def test_outlives_a_large_listing_asked_by_another_client(self):
        emulator, device = create_app("finish")
        device.files = [f"{ROOT}/{index:060}.gcode" for index in range(20_000)]
        server = start_server(emulator)
        stop = asyncio.Event()
        states = []

        async def receive(snapshot: PrinterSnapshot) -> None:
            if not states:
                device.list_files()
            states.append(snapshot.state)
            if not device.advance():
                stop.set()

        try:
            client = CrealityLanClient(f"ws://127.0.0.1:{server.port}")
            async with asyncio.timeout(10):
                await client.subscribe_snapshots(receive, stop_event=stop)
        finally:
            server.stop()

        assert (states[-1], device.connections) == ("standby", 1)


@pytest.mark.asyncio
class TestCrealityHistory:
    @asynccontextmanager
    async def watched(
        self, *, trace: str = "k2-plus"
    ) -> AsyncGenerator[tuple[CrealityLanClient, CrealityDevice]]:
        """A printer whose live monitor is connected and must stay so."""
        emulator, device = create_app(trace)
        server = start_server(emulator)
        client = CrealityLanClient(f"ws://127.0.0.1:{server.port}", timeout=5)
        stop = asyncio.Event()
        states: list[str | None] = []

        async def receive(snapshot: PrinterSnapshot) -> None:
            states.append(snapshot.state)

        monitor = asyncio.create_task(
            client.subscribe_snapshots(receive, stop_event=stop)
        )
        try:
            async with asyncio.timeout(20):
                while not states:
                    await asyncio.sleep(0.01)
                yield client, device
                device.frames = [*device.frames, {"state": 9}]
                device.position = len(device.frames) - 1
                while states[-1] != "busy":
                    assert not monitor.done()
                    await asyncio.sleep(0.01)
            stop.set()
            await monitor
        finally:
            monitor.cancel()
            server.stop()

    async def test_reads_the_prints_that_ended(self):
        async with self.watched() as (client, device):
            device.load_history()

            page = await client.print_history(since=None, limit=10)

        assert page.complete
        assert [
            (run.filename, run.outcome, run.total_duration_s, run.filament_used_mm)
            for run in page.runs
        ] == [
            ("bracket.gcode", RunOutcome.COMPLETED, 5400, 8120.5),
            ("clip.gcode", RunOutcome.FAILED, 240, 310.25),
        ]
        assert device.connections == 2

    async def test_a_large_history_keeps_the_monitor_connected(self):
        async with self.watched() as (client, device):
            device.history = [
                {
                    "id": started,
                    "filename": f"{ROOT}/{started:0200}.gcode",
                    "starttime": started,
                    "usagetime": 60,
                    "usagematerial": 100.5,
                    "printfinish": 1,
                }
                for started in range(1700020000, 1700000000, -1)
            ]

            page = await client.print_history(since=None, limit=100)

        assert (len(page.runs), page.complete) == (100, False)

    async def test_a_broken_history_keeps_the_monitor_connected(self):
        async with self.watched() as (client, device):
            asking = asyncio.create_task(client.print_history(since=None, limit=10))
            while not device.history_requests:
                await asyncio.sleep(0.01)
            device.broadcasts.append('{"historyList": [{"id": 17')

            with pytest.raises(ProviderError) as error:
                await asking

        assert error.value.code == "provider_invalid_response"

    async def test_an_unanswered_request_keeps_the_monitor_connected(self):
        async with self.watched() as (client, device):
            assert isinstance(client.config, CrealityLanConfig)
            url = client.config.base_url
            impatient = CrealityLanClient(url, timeout=0.5)
            with pytest.raises(ProviderError) as error:
                await impatient.print_history(since=None, limit=10)

        assert error.value.code == "provider_history_unanswered"
        assert device.history_requests == 1

    async def test_asks_nothing_during_a_print(self):
        async with self.watched(trace="finish") as (client, device):
            device.load_history()
            with pytest.raises(ProviderError) as error:
                await client.print_history(since=None, limit=10)
            while device.advance():
                pass

        assert error.value.code == "provider_busy"
        assert device.history_requests == 0


@asynccontextmanager
async def printing_in(state: int) -> AsyncGenerator[tuple[NativeQueue, CrealityDevice]]:
    emulator, device = create_app()
    device.frames = [{"state": state, "printId": "123"}]
    server = start_server(emulator)
    try:
        yield (
            NativeQueue(CrealityLanConfig(f"ws://127.0.0.1:{server.port}"), "enabled"),
            device,
        )
    finally:
        server.stop()


@pytest.mark.asyncio
class TestCrealityControl:
    @pytest.mark.parametrize(
        ("action", "initial", "command", "carrying_out"),
        [
            pytest.param("pause", 1, "pause", 6, id="pausing"),
            pytest.param("resume", 5, "resume", 8, id="resuming"),
        ],
    )
    async def test_confirms_a_command_the_printer_is_still_carrying_out(
        self, action, initial, command, carrying_out
    ):
        async with printing_in(initial) as (queue, device):
            await getattr(queue, action)()

            assert device.greeting(device.position)["state"] == carrying_out
            assert device.controls == [command]

    @pytest.mark.parametrize(
        "initial",
        [
            pytest.param(1, id="a-print"),
            pytest.param(5, id="a-pause"),
            pytest.param(6, id="while-pausing"),
            pytest.param(8, id="while-resuming"),
        ],
    )
    async def test_a_cancel_ends_when_the_printer_has_stopped(self, initial):
        async with printing_in(initial) as (queue, device), asyncio.timeout(10):
            cancelling = asyncio.create_task(queue.cancel())
            while not device.controls:
                await asyncio.sleep(0.01)
            finished, _ = await asyncio.wait({cancelling}, timeout=0.5)
            assert not finished

            while device.advance():
                pass
            await cancelling

            assert device.controls == ["stop"]

    async def test_a_stop_that_never_ends_is_unconfirmed(self, monkeypatch):
        monkeypatch.setattr(creality_lan, "_STOPPING_S", 0.2)
        async with printing_in(1) as (queue, device), asyncio.timeout(10):
            with pytest.raises(ProviderError) as error:
                await queue.cancel()

        assert error.value.code == "printer_command_unconfirmed"
        assert device.controls == ["stop"]

    @pytest.mark.parametrize(
        ("action", "state"),
        [
            pytest.param("pause", 0, id="pause-idle"),
            pytest.param("pause", 6, id="pause-while-pausing"),
            pytest.param("resume", 8, id="resume-while-resuming"),
            pytest.param("cancel", 7, id="cancel-while-stopping"),
        ],
    )
    async def test_sends_nothing_the_printer_cannot_act_on(self, action, state):
        async with printing_in(state) as (queue, device):
            with pytest.raises(ProviderError) as error:
                await getattr(queue, action)()

        assert error.value.code == "provider_command_rejected"
        assert (device.controls, device.commands) == ([], 0)
