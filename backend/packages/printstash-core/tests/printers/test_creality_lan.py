"""Stock K1 family status is a greeting followed by sparse, independent updates.

Use scripted sockets to exercise the monitoring contract without a printer. An
attempt ends only on a device state transition, including at 100% progress.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from printstash_core.printers import creality_lan
from printstash_core.printers.contracts import PrinterClient, PrintHistoryClient
from printstash_core.printers.creality_lan import CrealityLanClient
from printstash_core.printers.history import ProviderRun, RunOutcome
from printstash_core.printers.models import (
    Capability,
    CrealityLanConfig,
    FileRefusal,
    PrinterSnapshot,
    ProviderError,
    StartRefusal,
    TemperatureSnapshot,
)
from printstash_core.printers.native_queue import NativeQueue

URL = "ws://printer.test:9999"
RESTART = {
    "state": 1,
    "printId": "124",
    "printStartTime": 1700003000,
    "printJobTime": 0,
    "printLeftTime": 120,
    "printProgress": 0,
    "usedMaterialLength": 0,
}
HEARTBEAT = {"ModeCode": "heart_beat"}
ROOT = "/usr/data/printer_data/gcodes"
LISTED = {"retGcodeFileInfo2": [{"path": f"{ROOT}/demo.gcode"}]}
START = {"method": "set", "params": {"opGcodeFile": f"printprt:{ROOT}/demo.gcode"}}
PRINTING = {
    "state": 1,
    "printFileName": "/usr/data/printer_data/gcodes/demo.gcode",
    "printId": "123",
    "printStartTime": 1700000000,
    "printJobTime": 1939,
    "printLeftTime": 103,
    "printProgress": 99,
    "layer": 31,
    "TotalLayer": 33,
    "bedTemp0": "99.370000",
    "targetBedTemp0": 100,
    "nozzleTemp": "255.020000",
    "targetNozzleTemp": 255,
    "boxTemp": 34,
    "curFlowratePct": 95,
    "curFeedratePct": 120,
    "modelFanPct": 15,
    "usedMaterialLength": 3978,
}


class Socket:
    def __init__(self, *messages: object, refresh: Socket | None = None):
        self.messages = list(messages)
        self.commands: list[dict[str, object]] = []
        self.answers: list[str] = []
        self.options: dict[str, Any] = {}
        self.opens = 0
        self.refresh = refresh

    @asynccontextmanager
    async def connect(self, url: str, **kwargs: Any) -> AsyncGenerator[Socket]:
        assert url == URL
        self.options = kwargs
        self.opens += 1
        if self.opens == 1:
            yield self
        else:
            assert self.opens == 2 and self.refresh is not None
            yield self.refresh

    async def send(self, message: str) -> None:
        if message.startswith("{"):
            self.commands.append(json.loads(message))
        else:
            self.answers.append(message)

    async def recv(self) -> str | bytes:
        value = self.messages.pop(0)
        if isinstance(value, Exception):
            raise value
        if isinstance(value, asyncio.Event):
            await value.wait()
        return value if isinstance(value, (str, bytes)) else json.dumps(value)


def client(*frames: object) -> CrealityLanClient:
    return CrealityLanClient.from_config(
        CrealityLanConfig(URL), websocket_connector=Socket(*frames).connect
    )


async def collect(
    *frames: object, refresh: Socket | None = None
) -> list[PrinterSnapshot]:
    device = Socket(*frames, refresh=refresh)
    stop = asyncio.Event()
    updates: list[PrinterSnapshot] = []

    async def record(snapshot: PrinterSnapshot) -> None:
        updates.append(snapshot)
        if not device.messages:
            stop.set()

    await CrealityLanClient(
        URL, websocket_connector=device.connect
    ).subscribe_snapshots(record, stop_event=stop)
    assert device.opens == (2 if refresh is not None else 1)
    return updates


@pytest.mark.asyncio
class TestCrealityLan:
    @pytest.mark.parametrize("model", ["K1", "K1 Max", "K1C"])
    async def test_reads_stock_status(self, model: str) -> None:
        printer = client({**PRINTING, "model": model, "ipaddr": "private"})
        assert isinstance(printer, PrinterClient)
        assert printer.capabilities.supported == {
            Capability.LIVE_STATUS,
            Capability.PRINT_HISTORY,
        }

        snapshot = await printer.query_snapshot()

        assert snapshot.state == "printing"
        assert snapshot.filename == "demo.gcode"
        assert snapshot.print.run_id == "123"
        assert snapshot.print.run_started_at == 1700000000
        assert snapshot.print.print_duration == 1939
        assert snapshot.print.remaining_minutes == 2
        assert snapshot.print.external_current_layer == 31
        assert snapshot.print.external_total_layers == 33
        assert snapshot.print.filament_used == 3978
        assert snapshot.progress == 0.99
        assert snapshot.extruder == TemperatureSnapshot(255.02, 255)
        assert snapshot.bed == TemperatureSnapshot(99.37, 100)
        assert snapshot.chamber == TemperatureSnapshot(34)
        assert snapshot.gcode_move.speed_factor == 1.2
        assert snapshot.gcode_move.extrude_factor == 0.95
        assert snapshot.fan_speed == 0.15
        assert "private" not in repr(snapshot)

    async def test_confirms_layers_once_per_restart(self) -> None:
        cancelled = {**PRINTING, "state": 4, "layer": 1}
        greeting = {**cancelled, **RESTART, "nozzleTemp": 180}

        _, started, paused, resumed, moved = await collect(
            cancelled,
            RESTART,
            {"state": 5},
            {"state": 1},
            {"layer": 2},
            refresh=Socket({"connectionCount": 2}, greeting),
        )

        assert (
            started.print.external_current_layer
            == paused.print.external_current_layer
            == 1
        )
        assert resumed.print.external_current_layer == 1
        assert moved.print.external_current_layer == 2
        assert moved.print.external_total_layers == 33
        assert moved.print.run_id == "124"
        assert moved.extruder == TemperatureSnapshot(255.02, 255)

    async def test_keeps_unreported_readings_unknown(self) -> None:
        start = {"state": 1, "printId": "124", "printStartTime": 1700003000}
        greeting = {**PRINTING, **start, "layer": None}

        _, restarted = await collect(
            {**PRINTING, "state": 4}, start, refresh=Socket(greeting)
        )

        assert restarted.print.external_total_layers == 33
        assert restarted.print.external_current_layer is None
        assert restarted.progress is restarted.print.remaining_minutes is None
        assert restarted.print.print_duration is restarted.print.filament_used is None

    async def test_requires_confirmation_for_each_zero(self) -> None:
        idle = {
            "state": 0,
            "printJobTime": 0,
            "printProgress": 0,
            "usedMaterialLength": 0,
        }
        start = {
            "state": 1,
            "printFileName": "demo.gcode",
            "printId": "124",
            "printStartTime": 1700003000,
        }
        greeting = {**start, "printProgress": 0, "usedMaterialLength": False}

        _, started = await collect(idle, start, refresh=Socket(greeting))

        assert started.progress == 0
        assert started.print.print_duration is started.print.filament_used is None

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param({"state": 2}, id="finished"),
            pytest.param({"printId": "125"}, id="different-id"),
            pytest.param({"printId": ""}, id="missing-id"),
            pytest.param({"printStartTime": 1700004000}, id="different-start"),
            pytest.param({"printFileName": "other.gcode"}, id="different-filename"),
            pytest.param({"printJobTime": 10}, id="ahead-of-stream"),
            pytest.param({"model": "K2"}, id="different-device"),
        ],
    )
    async def test_ignores_racing_greetings(self, change) -> None:
        cancelled = {**PRINTING, "state": 4, "model": "K1"}
        greeting = {**cancelled, **RESTART, **change}

        _, started, moved = await collect(
            cancelled, RESTART, {"printJobTime": 1}, refresh=Socket(greeting)
        )

        assert started.state == "printing"
        assert (
            started.print.external_current_layer
            is started.print.external_total_layers
            is None
        )
        assert started.print.print_duration == 0
        assert moved.print.run_id == "124"
        assert moved.print.print_duration == 1

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param({"printId": ""}, id="no-id"),
            pytest.param({"printStartTime": 0}, id="no-start"),
            pytest.param({"printFileName": ""}, id="no-filename"),
            pytest.param(
                {"printId": "123", "printStartTime": 1700000000}, id="same-identity"
            ),
        ],
    )
    async def test_skips_refresh_for_unconfirmed_start(self, change) -> None:
        _, started = await collect({**PRINTING, "state": 2}, {**RESTART, **change})

        assert started.state == "printing"
        assert started.print.external_total_layers is None

    async def test_accepts_a_full_start_on_one_connection(self) -> None:
        _, started = await collect(
            {**PRINTING, "state": 4}, {**RESTART, "layer": 1, "TotalLayer": 50}
        )

        assert started.print.external_current_layer == 1
        assert started.print.external_total_layers == 50

    @pytest.mark.parametrize(
        "extra",
        [
            pytest.param({}, id="missing-layer"),
            pytest.param({"layer": 40}, id="invalid-total"),
        ],
    )
    async def test_retains_explicit_layers_on_a_conflicting_greeting(
        self, extra
    ) -> None:
        start = {**RESTART, "layer": 40}
        greeting = {
            **RESTART,
            "printFileName": PRINTING["printFileName"],
            "TotalLayer": 33,
            **extra,
        }

        _, started = await collect(
            {**PRINTING, "state": 4}, start, refresh=Socket(greeting)
        )

        assert started.print.external_current_layer == 40
        assert started.print.external_total_layers is None

    async def test_discards_prior_counters_on_a_file_change_during_preparation(
        self,
    ) -> None:
        _, _, started = await collect(
            {**PRINTING, "state": 9}, {"printFileName": "other.gcode"}, {"state": 1}
        )

        assert started.filename == "other.gcode"
        assert started.print.run_id is started.print.run_started_at is None
        assert started.print.print_duration is started.print.filament_used is None
        assert started.progress is None

    @pytest.mark.parametrize(
        "failure",
        [
            pytest.param(OSError(), id="unavailable"),
            pytest.param("[", id="malformed"),
            pytest.param(asyncio.Event(), id="silent"),
        ],
    )
    async def test_continues_after_an_unavailable_greeting(self, failure) -> None:
        async with asyncio.timeout(1):
            _, started, updated = await collect(
                {**PRINTING, "state": 2},
                RESTART,
                {"layer": 1, "TotalLayer": 50},
                refresh=Socket(failure),
            )

        assert (
            started.print.external_current_layer
            is started.print.external_total_layers
            is None
        )
        assert updated.print.external_current_layer == 1
        assert updated.print.external_total_layers == 50
        assert updated.print.run_id == "124"

    async def test_stops_during_confirmation(self) -> None:
        stop = asyncio.Event()
        seen: list[PrinterSnapshot] = []

        class StoppingSocket(Socket):
            async def recv(self) -> str | bytes:
                stop.set()
                return await super().recv()

        async def record(snapshot: PrinterSnapshot) -> None:
            seen.append(snapshot)

        device = Socket(
            {**PRINTING, "state": 4},
            RESTART,
            refresh=StoppingSocket({**PRINTING, **RESTART}),
        )
        printer = CrealityLanClient(URL, websocket_connector=device.connect)

        await printer.subscribe_snapshots(record, stop_event=stop)

        assert [s.state for s in seen] == ["cancelled"]

    async def test_stops_while_receiving_the_greeting(self) -> None:
        stop = asyncio.Event()

        class StoppingSocket(Socket):
            async def recv(self) -> str | bytes:
                stop.set()
                return await super().recv()

        async def receive(snapshot: PrinterSnapshot) -> None:
            pytest.fail("A cancelled subscription delivered its greeting")

        device = StoppingSocket(PRINTING)
        printer = CrealityLanClient(URL, websocket_connector=device.connect)
        await printer.subscribe_snapshots(receive, stop_event=stop)

        assert device.opens == 1
        assert not device.messages

    async def test_separates_progress_from_completion(self) -> None:
        _, full, reset, finished, ready = await collect(
            PRINTING,
            {"printProgress": 100},
            {"TotalLayer": 0, "layer": 0, "printJobTime": 1972},
            {"state": 2, "printLeftTime": 0},
            {"state": 0},
        )
        assert full.progress == 1
        assert full.state == reset.state == "printing"
        assert reset.print.external_total_layers is None
        assert finished.state == "complete"
        assert finished.filename == "demo.gcode"
        assert finished.print.print_duration == 1972
        assert finished.print.remaining_minutes is None
        assert ready.state == "standby"
        assert ready.filename is ready.print.run_id is ready.print.filament_used is None

    @pytest.mark.parametrize(
        "change",
        [
            {"printId": "124"},
            {"printStartTime": 1700000010},
            {"printFileName": "other.gcode"},
            {"printJobTime": 0},
        ],
    )
    async def test_keeps_only_current_run_measurements(self, change) -> None:
        _, new = await collect(PRINTING, change)

        assert new.print.remaining_minutes is new.progress is None
        assert new.print.filament_used is new.print.external_current_layer is None
        assert new.print.print_duration == change.get("printJobTime")
        assert new.print.run_id == change.get("printId")
        assert new.print.run_started_at == change.get("printStartTime")
        assert new.extruder == TemperatureSnapshot(255.02, 255)

    async def test_keeps_same_file_on_restart(self) -> None:
        *_, restarted = await collect(
            {**PRINTING, "state": 4},
            {"state": 9},
            {"printStartTime": 1700000010},
            {"printId": "new"},
            {"state": 1},
        )
        assert restarted.state == "printing"
        assert restarted.filename == "demo.gcode"
        assert restarted.print.run_id == "new"
        assert restarted.print.run_started_at == 1700000010
        assert restarted.print.print_duration is restarted.print.filament_used is None
        assert restarted.progress is restarted.print.remaining_minutes is None

    async def test_ignores_unrelated_deltas(self) -> None:
        _, updated = await collect(
            PRINTING, {"retGcodeFileInfo": {"private": "data"}}, {"boxTemp": 0}
        )
        assert updated.chamber == TemperatureSnapshot(0)
        assert updated.filename == "demo.gcode"
        assert updated.progress == 0.99

    async def test_distinguishes_cancel_from_pause(self) -> None:
        frames = await collect(PRINTING, {"state": 5}, {"state": 7}, {"state": 4})
        assert [f.state for f in frames] == [
            "printing",
            "paused",
            "paused",
            "cancelled",
        ]
        assert frames[-1].print.filament_used == 3978
        assert frames[-1].print.remaining_minutes is None

    async def test_keeps_zero_readings(self) -> None:
        snap = await client(
            {
                **PRINTING,
                "printProgress": 0,
                "printJobTime": 0,
                "usedMaterialLength": 0,
                "printLeftTime": 0,
                "nozzleTemp": "0.000",
                "modelFanPct": 0,
            }
        ).query_snapshot()
        assert snap.progress == snap.print.filament_used == snap.fan_speed == 0
        assert snap.print.remaining_minutes == snap.print.print_duration == 0
        assert snap.extruder == TemperatureSnapshot(0, 255)

    @pytest.mark.parametrize("bad", [True, -1, 2**40, "NaN", "inf", "?", None])
    async def test_rejects_invalid_measurements(self, bad) -> None:
        snap = await client(
            {
                **PRINTING,
                **dict.fromkeys(
                    (
                        "printJobTime",
                        "printLeftTime",
                        "usedMaterialLength",
                        "layer",
                        "curFeedratePct",
                        "curFlowratePct",
                        "printProgress",
                        "modelFanPct",
                    ),
                    bad,
                ),
            }
        ).query_snapshot()
        assert snap.print.remaining_minutes is snap.print.print_duration is None
        assert snap.print.external_current_layer is snap.print.filament_used is None
        assert snap.gcode_move.speed_factor is snap.gcode_move.extrude_factor is None
        assert snap.fan_speed is snap.progress is None

    async def test_answers_a_heartbeat_without_reporting_it(self) -> None:
        device = Socket(HEARTBEAT, PRINTING, HEARTBEAT, {"state": 2})
        stop = asyncio.Event()
        states: list[str | None] = []

        async def record(snapshot: PrinterSnapshot) -> None:
            states.append(snapshot.state)
            if not device.messages:
                stop.set()

        await CrealityLanClient(
            URL, websocket_connector=device.connect
        ).subscribe_snapshots(record, stop_event=stop)

        assert device.answers == ["ok", "ok"]
        assert device.commands == []
        assert states == ["printing", "complete"]

    @pytest.mark.parametrize("acknowledgement", ["ok", b"ok"])
    async def test_ignores_a_bare_acknowledgement(self, acknowledgement) -> None:
        updates = await collect(
            acknowledgement, PRINTING, acknowledgement, {"state": 2}
        )

        assert [update.state for update in updates] == ["printing", "complete"]

    @pytest.mark.parametrize(
        "first",
        [
            "[",
            "okay",
            [],
            {},
            {"state": True},
            {"state": 99},
            {"state": "1"},
            '{"state":1,"state":2}',
        ],
    )
    async def test_fails_closed_on_malformed_status(self, first) -> None:
        with pytest.raises(ProviderError) as error:
            await client(first).query_snapshot()
        assert error.value.code == "provider_invalid_response"

    @pytest.mark.parametrize(
        "url",
        [
            "http://host:9999",
            "ws://:9999",
            "ws://host:0",
            "ws://host:99999",
            "ws://printer.test:9999/other",
            "ws://username:secret@host:9999",
            "ws://host:9999/?code=secret",
            "ws://host:9999/#secret",
            "ws://bad host:9999",
            "ws://host\\@bad:9999",
            "ws://host:bad",
            "ws://host",
            "ws://host:9999\n",
        ],
    )
    async def test_rejects_invalid_addresses(self, url: str) -> None:
        socket = Socket()
        with pytest.raises(ProviderError) as error:
            await CrealityLanClient(url, websocket_connector=socket.connect).info()
        assert "secret" not in str(error.value)
        assert socket.opens == 0

    async def test_refuses_device_actions(self) -> None:
        socket = Socket()
        printer = CrealityLanClient(URL, websocket_connector=socket.connect)
        for action in (
            printer.pause(),
            printer.start("demo.gcode"),
            printer.upload(Path("x"), "x"),
        ):
            with pytest.raises(ProviderError) as error:
                await action
            assert error.value.code == "operation_not_supported_for_provider"
        assert socket.opens == 0

    async def test_skips_a_stopped_subscription(self) -> None:
        socket = Socket(PRINTING)
        stop = asyncio.Event()
        stop.set()

        async def receive(snapshot: PrinterSnapshot) -> None:
            pytest.fail("A stopped subscription must not publish")

        await CrealityLanClient(
            URL, websocket_connector=socket.connect
        ).subscribe_snapshots(receive, stop_event=stop)
        assert socket.opens == 0

    async def test_observes_stream_stop(self) -> None:
        socket = Socket(PRINTING, {"state": 5})
        stop = asyncio.Event()

        async def receive(snapshot: PrinterSnapshot) -> None:
            assert snapshot.state == "printing"
            stop.set()

        await CrealityLanClient(
            URL, websocket_connector=socket.connect
        ).subscribe_snapshots(receive, stop_event=stop)
        assert socket.opens == 1
        assert socket.messages == [{"state": 5}]

    async def test_resumes_after_a_quiet_interval(self) -> None:
        printing, paused = await collect(PRINTING, TimeoutError(), {"state": 5})
        assert printing.state == "printing"
        assert paused.state == "paused"
        assert paused.progress == printing.progress
        assert paused.filename == printing.filename

    async def test_keeps_the_preparation_reset_on_a_late_job_id(self) -> None:
        _, prepared, started = await collect(
            {**PRINTING, "state": 2},
            {"state": 9, "printProgress": 0},
            {"state": 1, "printId": "124"},
        )
        assert prepared.state == "busy"
        assert prepared.progress is None
        assert started.state == "printing"
        assert started.progress == 0
        assert started.print.filament_used is None

    async def test_preserves_zero_before_a_prepared_file_change(self) -> None:
        _, _, started = await collect(
            {**PRINTING, "state": 2},
            {"state": 9, "printProgress": 0},
            {"state": 1, "printFileName": "next.gcode"},
        )
        assert started.state == "printing"
        assert started.filename == "next.gcode"
        assert started.progress == 0
        assert started.print.print_duration is None

    async def test_accepts_a_late_nonzero_measurement(self) -> None:
        *_, last = await collect(
            PRINTING, {"state": 2}, {"printJobTime": 1940, "usedMaterialLength": 0}
        )
        assert last.state == "complete"
        assert last.print.print_duration == 1940
        assert last.print.filament_used == 3978

    @pytest.mark.parametrize(
        ("exc", "code"),
        [
            (TimeoutError("private"), "provider_timeout"),
            (OSError("private"), "provider_transport_error"),
        ],
    )
    async def test_reports_transport_errors(self, exc, code) -> None:
        with pytest.raises(ProviderError) as error:
            await client(exc).info()
        assert error.value.code == code
        assert "private" not in str(error.value)

    async def test_propagates_callback_failure(self) -> None:
        async def fail(snapshot: PrinterSnapshot) -> None:
            raise OSError("consumer failed")

        with pytest.raises(OSError, match="consumer failed"):
            await client(PRINTING).subscribe_snapshots(fail)

    @pytest.mark.parametrize(
        "unsafe", ["../demo.gcode", "f\nx", ".", "/", f"{ROOT}/a//b", 123, "x" * 4097]
    )
    async def test_limits_data_from_filenames(self, unsafe) -> None:
        with pytest.raises(ProviderError, match="invalid_response"):
            await client({**PRINTING, "printFileName": unsafe}).query_snapshot()

    @pytest.mark.parametrize(
        ("path", "filename"),
        [
            pytest.param(f"{ROOT}/toys/demo.gcode", "toys/demo.gcode", id="subfolder"),
            pytest.param("/media/usb/a b.gcode", "/media/usb/a b.gcode", id="usb"),
        ],
    )
    async def test_keeps_reading_a_print_from_another_folder(
        self, path, filename
    ) -> None:
        snapshot = await client({**PRINTING, "printFileName": path}).query_snapshot()

        assert (snapshot.state, snapshot.filename) == ("printing", filename)

    @pytest.mark.parametrize(
        ("code", "state"),
        [(3, "error"), (6, "printing"), (7, "busy"), (8, "paused"), (9, "busy")],
    )
    async def test_recognizes_creality_transitions(self, code, state) -> None:
        snapshot = await client({**PRINTING, "state": code}).query_snapshot()
        assert snapshot.state == state
        if code == 3:
            assert snapshot.print.filament_used == 3978
            assert snapshot.print.remaining_minutes is None

    async def test_accepts_the_connection_count_preamble(self) -> None:
        printer = client(
            {"connectionCount": 1},
            {**PRINTING, "printFileName": "/mnt/UDISK/printer_data/gcodes/demo.gcode"},
        )
        snapshot = await printer.query_snapshot()
        assert snapshot.state == "printing"
        assert snapshot.filename == "demo.gcode"

    @pytest.mark.parametrize("model", ["F018", "F005"])
    async def test_guards_against_ambiguous_enclosure_readings(self, model) -> None:
        snapshot = await client(
            {**PRINTING, "model": model, "boxTemp": 0}
        ).query_snapshot()
        assert snapshot.chamber is None or snapshot.chamber.temperature is None

    @pytest.mark.parametrize("state", [2, 3, 4])
    @pytest.mark.parametrize("reset", [0, "0"])
    async def test_keeps_counters_when_finishing_resets_them(
        self, state, reset
    ) -> None:
        terminal = {"state": state, "printJobTime": reset, "usedMaterialLength": reset}
        _, finished, repeated = await collect(PRINTING, terminal, terminal)

        for reading in (finished, repeated):
            assert reading.print.run_id == "123"
            assert reading.print.print_duration == 1939
            assert reading.print.filament_used == 3978

    @pytest.mark.parametrize(
        "change",
        [
            {"printId": "124"},
            {"printStartTime": 1700000100},
            {"printFileName": "next.gcode"},
        ],
    )
    async def test_separates_a_different_terminal_identity(self, change) -> None:
        _, next_job = await collect(
            {**PRINTING, "state": 2},
            {**change, "printJobTime": 0, "usedMaterialLength": 0},
        )
        assert next_job.print.print_duration == next_job.print.filament_used == 0

    async def test_keeps_the_identity_reported_during_preparation(self) -> None:
        *_, started = await collect(
            {**PRINTING, "state": 2},
            {"state": 9},
            {"printProgress": 0},
            {"printStartTime": 1700000100},
            {"printId": "124"},
            {"printFileName": "new.gcode"},
            {"state": 1},
        )
        assert started.filename == "new.gcode"
        assert started.print.run_id == "124"
        assert started.print.run_started_at == 1700000100
        assert started.progress == 0
        assert started.print.filament_used is None

    async def test_preserves_preparation_progress_through_an_identity_change(
        self,
    ) -> None:
        *_, started = await collect(
            PRINTING,
            {"state": 9, "printProgress": 0},
            {"printId": "124"},
            {"state": 1},
        )

        assert started.print.run_id == "124"
        assert started.print.run_started_at is None
        assert started.print.print_duration is None
        assert started.progress == 0

    async def test_retains_the_last_terminal_counters(self) -> None:
        *_, last = await collect(
            PRINTING, {"state": 2}, {"printJobTime": 0, "usedMaterialLength": 0}
        )
        assert last.state == "complete"
        assert last.print.print_duration == 1939
        assert last.print.filament_used == 3978


@pytest.mark.asyncio
class TestCrealityCommands:
    @pytest.mark.parametrize(
        ("action", "initial", "params", "target"),
        [
            ("pause", 1, {"pause": 1}, 5),
            ("resume", 5, {"pause": 0}, 1),
            ("cancel", 5, {"stop": 1}, 4),
        ],
    )
    async def test_confirms_control_on_same_print(
        self, monkeypatch, action, initial, params, target
    ):
        device = Socket(
            {**PRINTING, "state": initial}, {"state": initial}, {"state": target}
        )
        monkeypatch.setattr(creality_lan, "_DirectConnection", device.connect)
        queue = NativeQueue(CrealityLanConfig(URL), "enabled")
        await getattr(queue, action)()
        assert device.commands == [{"method": "set", "params": params}]
        assert not device.messages

    async def test_idle_printer_refuses_pause(self, monkeypatch):
        device = Socket({"state": 0})
        monkeypatch.setattr(creality_lan, "_DirectConnection", device.connect)
        with pytest.raises(ProviderError) as error:
            await creality_lan.control_print(URL, "pause")
        assert error.value.code == "provider_command_rejected"
        assert not device.commands

    @pytest.mark.parametrize(
        "reply", [{"state": 5, "printId": "different"}, {"state": 0}]
    )
    async def test_does_not_confirm_a_lost_print(self, monkeypatch, reply):
        device = Socket(PRINTING, reply)
        monkeypatch.setattr(creality_lan, "_DirectConnection", device.connect)
        with pytest.raises(ProviderError) as error:
            await creality_lan.control_print(URL, "pause")
        assert error.value.code == "provider_invalid_response"

    @pytest.mark.parametrize(
        ("listing", "root"),
        [
            (
                {"retGcodeFileInfo2": [{}, {"path": PRINTING["printFileName"]}]},
                "/usr/data/printer_data/gcodes",
            ),
            (
                {
                    "retGcodeFileInfo": {
                        "fileInfo": "bad;/mnt/UDISK/printer_data/gcodes:demo.gcode:45"
                    }
                },
                "/mnt/UDISK/printer_data/gcodes",
            ),
        ],
    )
    async def test_starts_only_the_listed_path(self, monkeypatch, listing, root):
        device = Socket({"state": 0}, {"state": 0}, listing)
        monkeypatch.setattr(creality_lan, "_DirectConnection", device.connect)
        snapshots = iter([{"state": 0}, PRINTING])
        original = CrealityLanClient.query_snapshot

        async def read_snapshot(self):
            return await original(client(next(snapshots)))

        monkeypatch.setattr(CrealityLanClient, "query_snapshot", read_snapshot)
        await NativeQueue(CrealityLanConfig(URL), "enabled").start("demo.gcode")
        assert device.commands == [
            {"method": "get", "params": {"reqGcodeFile": 1}},
            {"method": "set", "params": {"opGcodeFile": f"printprt:{root}/demo.gcode"}},
        ]

    async def test_answers_a_heartbeat_during_a_control(self, monkeypatch):
        device = Socket("ok", PRINTING, HEARTBEAT, "ok", {"state": 5})
        monkeypatch.setattr(creality_lan, "_DirectConnection", device.connect)

        await NativeQueue(CrealityLanConfig(URL), "enabled").pause()

        assert device.answers == ["ok"]
        assert device.commands == [{"method": "set", "params": {"pause": 1}}]


@pytest.mark.asyncio
class TestStartListedFile:
    @pytest.fixture
    def start(self, monkeypatch):
        """Start demo.gcode on a printer that sends these frames, then prints it."""

        async def run(device: Socket) -> None:
            monkeypatch.setattr(creality_lan, "_DirectConnection", device.connect)
            monkeypatch.setattr(creality_lan, "_UPLOAD_INDEXING_S", 0)

            async def printing(_self: CrealityLanClient) -> PrinterSnapshot:
                return await original(client(PRINTING))

            original = CrealityLanClient.query_snapshot
            monkeypatch.setattr(CrealityLanClient, "query_snapshot", printing)
            await NativeQueue(CrealityLanConfig(URL), "enabled").start("demo.gcode")

        return run

    @pytest.mark.parametrize(
        "frames",
        [
            pytest.param([{"state": 0}, HEARTBEAT, LISTED], id="heartbeat"),
            pytest.param([HEARTBEAT, {"state": 0}, "ok", LISTED], id="acknowledgement"),
            pytest.param([{"state": 0, "cfsConnect": 0}, LISTED], id="no-cfs"),
            pytest.param(
                [{"state": 0}, '{"historyList": [{"id": 17', LISTED],
                id="broken-history",
            ),
        ],
    )
    async def test_starts_once_through_other_messages(self, start, frames) -> None:
        device = Socket(*frames)

        await start(device)

        assert device.commands[1:] == [START]
        assert device.answers == ["ok"] * frames.count(HEARTBEAT)

    @pytest.mark.parametrize(
        "listing",
        [
            pytest.param(
                {
                    "retGcodeFileInfo2": [
                        {"path": f"{ROOT}/part-{index}.gcode"} for index in range(2000)
                    ]
                    + LISTED["retGcodeFileInfo2"]
                },
                id="modern",
            ),
            pytest.param(
                {
                    "retGcodeFileInfo": {
                        "fileInfo": "".join(
                            f"{ROOT}:part-{index}.gcode:7:1;" for index in range(2000)
                        )
                        + f"{ROOT}:demo.gcode:7:1;"
                    }
                },
                id="legacy",
            ),
        ],
    )
    async def test_finds_its_file_among_two_thousand(self, start, listing) -> None:
        device = Socket({"state": 0}, listing)

        await start(device)

        assert device.commands[1:] == [START]
        assert device.options["max_size"] == 16 * 1024 * 1024

    @pytest.mark.parametrize(
        "frames",
        [
            pytest.param([{"state": 0, "cfsConnect": 1}, LISTED], id="greeting"),
            pytest.param([{"state": 0}, {"cfsConnect": 1}, LISTED], id="update"),
            pytest.param([{"state": 0}, {**LISTED, "cfsConnect": 1}], id="listing"),
        ],
    )
    async def test_never_starts_with_a_cfs_connected(self, start, frames) -> None:
        device = Socket(*frames)

        with pytest.raises(ProviderError) as error:
            await start(device)

        assert error.value.code == "feed_mapping_unsupported"
        assert START not in device.commands

    @pytest.mark.parametrize(
        ("frames", "reason"),
        [
            pytest.param([PRINTING], StartRefusal.BUSY, id="printing"),
            pytest.param([{"state": 7}], StartRefusal.BUSY, id="preparing"),
            pytest.param(
                [{"state": 0}, {"state": 1}, LISTED], StartRefusal.BUSY, id="begun"
            ),
            pytest.param(
                [{"state": 0}, {"retGcodeFileInfo2": [{"path": "/tmp/demo.gcode"}]}],
                FileRefusal.NOT_VISIBLE,
                id="another-folder",
            ),
            pytest.param(
                [{"state": 0}, {"retGcodeFileInfo": {"fileInfo": f"{ROOT}:b.gcode"}}],
                FileRefusal.NOT_VISIBLE,
                id="not-listed",
            ),
            pytest.param(
                [{"state": 0}, ConnectionClosedError(None, Close(1009, "too big"))],
                FileRefusal.LIST_TOO_LARGE,
                id="listing-too-large",
            ),
            pytest.param(
                [{"state": 0}, ConnectionClosedError(None, None)],
                StartRefusal.NO_ANSWER,
                id="closed",
            ),
            pytest.param([TimeoutError()], StartRefusal.NO_ANSWER, id="silent"),
            pytest.param(
                [{"state": 0}, {"state": False}], StartRefusal.NO_ANSWER, id="malformed"
            ),
            pytest.param([{}], StartRefusal.NO_ANSWER, id="no-state"),
        ],
    )
    async def test_says_why_nothing_was_sent(self, start, frames, reason) -> None:
        device = Socket(*frames)

        with pytest.raises(ProviderError) as error:
            await start(device)

        assert error.value.code == reason
        assert START not in device.commands

    @pytest.mark.parametrize(
        ("change", "reason"),
        [
            pytest.param({"state": 1}, StartRefusal.BUSY, id="print"),
            pytest.param({"cfsConnect": 1}, "feed_mapping_unsupported", id="cfs"),
            pytest.param(TimeoutError(), StartRefusal.NO_ANSWER, id="lost"),
        ],
    )
    async def test_a_wait_for_the_upload_notices_a_change(
        self, monkeypatch, change, reason
    ) -> None:
        device = Socket({"state": 0}, {"retGcodeFileInfo2": []}, change, LISTED)
        monkeypatch.setattr(creality_lan, "_DirectConnection", device.connect)

        with pytest.raises(ProviderError) as error:
            await NativeQueue(CrealityLanConfig(URL), "enabled").start("demo.gcode")

        assert error.value.code == reason
        assert START not in device.commands

    async def test_a_connection_lost_with_the_start_is_uncertain(
        self, start, monkeypatch
    ) -> None:
        device = Socket({"state": 0}, LISTED)
        deliver = device.send

        async def send(message: str) -> None:
            await deliver(message)
            if "opGcodeFile" in message:
                raise ConnectionClosedError(None, None)

        monkeypatch.setattr(device, "send", send)

        with pytest.raises(ProviderError) as error:
            await start(device)

        assert error.value.code == "dispatch_outcome_unknown"
        assert device.commands[1:] == [START]

    async def test_a_failed_reading_does_not_end_the_confirmation(
        self, monkeypatch
    ) -> None:
        device = Socket({"state": 0}, LISTED)
        monkeypatch.setattr(creality_lan, "_DirectConnection", device.connect)
        original = CrealityLanClient.query_snapshot
        readings = iter([OSError(), PRINTING])

        async def read(_self: CrealityLanClient) -> PrinterSnapshot:
            return await original(client(next(readings)))

        monkeypatch.setattr(CrealityLanClient, "query_snapshot", read)

        await NativeQueue(CrealityLanConfig(URL), "enabled").start("demo.gcode")

        assert device.commands[1:] == [START]

    async def test_a_start_never_seen_printing_is_uncertain(self, monkeypatch) -> None:
        device = Socket({"state": 0}, LISTED)
        monkeypatch.setattr(creality_lan, "_DirectConnection", device.connect)
        monkeypatch.setattr(creality_lan, "_START_CONFIRMATION_S", 0.01)
        original = CrealityLanClient.query_snapshot

        async def idle(_self: CrealityLanClient) -> PrinterSnapshot:
            return await original(client({"state": 0}))

        monkeypatch.setattr(CrealityLanClient, "query_snapshot", idle)

        with pytest.raises(ProviderError) as error:
            await NativeQueue(CrealityLanConfig(URL), "enabled").start("demo.gcode")

        assert error.value.code == "dispatch_outcome_unknown"
        assert device.commands[1:] == [START]


@pytest.mark.asyncio
class TestCrealityModelCode:
    @pytest.mark.parametrize(
        ("model", "code"),
        [
            pytest.param("K1 Max", "K1 Max", id="named"),
            pytest.param("F008", "F008", id="coded"),
            pytest.param(7, None, id="malformed"),
        ],
    )
    async def test_reads_the_reported_model(
        self, model: object, code: str | None
    ) -> None:
        assert await client({"state": 0, "model": model}).model_code() == code

    async def test_reports_an_unreachable_printer(self) -> None:
        with pytest.raises(ProviderError) as caught:
            await client(OSError()).model_code()

        assert caught.value.code == "provider_transport_error"


STARTED = 1700100000
IDLE = {"state": 0, "printFileName": "", "printId": ""}


def row(**changes: object) -> dict[str, object]:
    """One ended print with the fields a stock printer keeps about it."""
    return {
        "id": STARTED,
        "filename": f"{ROOT}/bracket.gcode",
        "size": 204800,
        "ctime": STARTED - 60,
        "starttime": STARTED,
        "startway": 1,
        "usagetime": 5400,
        "usagematerial": 8120.5,
        "printfinish": 1,
        "thumbnail": f"/usr/data/creality/userdata/history/humbnail/{STARTED}.png",
        "filemd5": "0" * 32,
        **changes,
    }


def history(*rows: object) -> dict[str, object]:
    return {"totalJob": len(rows), "historyList": list(rows)}


def at(second: int) -> datetime:
    return datetime.fromtimestamp(second, UTC)


@pytest.mark.asyncio
class TestCrealityHistory:
    async def test_reads_a_finished_print(self) -> None:
        device = Socket(IDLE, history(row()))
        printer = CrealityLanClient(URL, websocket_connector=device.connect)
        assert isinstance(printer, PrintHistoryClient)

        page = await printer.print_history(since=None, limit=10)

        assert page.complete
        assert page.runs == (
            ProviderRun(
                filename="bracket.gcode",
                started_at=at(STARTED),
                finished_at=at(STARTED + 5400),
                outcome=RunOutcome.COMPLETED,
                status="1",
                total_duration_s=5400,
                filament_used_mm=8120.5,
            ),
        )
        assert device.commands == [{"method": "get", "params": {"reqHistory": 1}}]

    async def test_reads_a_stopped_print_as_failed(self) -> None:
        page = await client(
            IDLE, history(row(printfinish=0, usagetime=240))
        ).print_history(since=None, limit=10)

        (run,) = page.runs
        assert (run.outcome, run.status) == (RunOutcome.FAILED, "0")
        assert run.total_duration_s == 240

    async def test_reads_numbers_sent_as_text(self) -> None:
        texts = {
            "starttime": str(STARTED),
            "usagetime": "5400",
            "usagematerial": "8120.500000",
            "printfinish": "1",
        }

        page = await client(IDLE, history(row(**texts))).print_history(
            since=None, limit=10
        )

        (run,) = page.runs
        assert (run.started_at, run.outcome) == (at(STARTED), RunOutcome.COMPLETED)
        assert (run.total_duration_s, run.filament_used_mm) == (5400, 8120.5)

    @pytest.mark.parametrize("length", [-1, None, "n/a"])
    async def test_leaves_an_unreadable_length_unknown(self, length) -> None:
        page = await client(IDLE, history(row(usagematerial=length))).print_history(
            since=None, limit=10
        )

        assert [run.filament_used_mm for run in page.runs] == [None]

    @pytest.mark.parametrize(
        "unknown",
        [
            pytest.param(row(usagetime=0, printfinish=0), id="end-never-recorded"),
            pytest.param(row(usagetime=0), id="result-without-time"),
            pytest.param(row(usagetime=None), id="no-time"),
            pytest.param(row(usagetime=-5), id="negative-time"),
            pytest.param(row(printfinish=2), id="unknown-result"),
            pytest.param(row(printfinish=None), id="no-result"),
            pytest.param(row(printfinish=True), id="result-of-another-type"),
            pytest.param(row(starttime=0), id="clock-never-set"),
            pytest.param(row(starttime=None), id="no-start"),
            pytest.param(row(starttime="2026-01-01 10:00"), id="start-without-zone"),
            pytest.param(row(starttime=10**15), id="start-out-of-range"),
            pytest.param(row(filename=""), id="no-file"),
            pytest.param(row(filename=f"{ROOT}/../passwd"), id="unsafe-file"),
            pytest.param("bracket.gcode", id="not-a-record"),
        ],
    )
    async def test_passes_over_a_print_it_cannot_tell(self, unknown) -> None:
        known = row(filename=f"{ROOT}/lid.gcode")

        page = await client(IDLE, history(unknown, known)).print_history(
            since=None, limit=10
        )

        assert [run.filename for run in page.runs] == ["lid.gcode"]

    async def test_continues_after_the_last_start(self) -> None:
        rows = [row(starttime=STARTED + hour * 3600) for hour in (3, 2, 1)]

        first = await client(IDLE, history(*rows)).print_history(since=None, limit=2)
        rest = await client(IDLE, history(*rows)).print_history(
            since=first.runs[-1].started_at, limit=2
        )

        assert [run.started_at for run in first.runs] == [
            at(STARTED + 3600),
            at(STARTED + 7200),
        ]
        assert not first.complete
        assert [run.started_at for run in rest.runs] == [at(STARTED + 10800)]
        assert rest.complete

    async def test_reads_an_empty_history(self) -> None:
        page = await client(IDLE, history()).print_history(since=None, limit=10)

        assert (page.runs, page.complete) == ((), True)

    async def test_waits_through_other_messages(self) -> None:
        device = Socket(
            {"connectionCount": 2},
            IDLE,
            HEARTBEAT,
            LISTED,
            {"nozzleTemp": "30.100000"},
            history(row()),
        )

        page = await CrealityLanClient(
            URL, websocket_connector=device.connect
        ).print_history(since=None, limit=10)

        assert len(page.runs) == 1
        assert device.answers == ["ok"]

    @pytest.mark.parametrize("state", [1, 5, 6, 7, 8, 9])
    async def test_asks_nothing_during_a_print(self, state) -> None:
        device = Socket({"state": state}, history(row()))

        with pytest.raises(ProviderError) as error:
            await CrealityLanClient(
                URL, websocket_connector=device.connect
            ).print_history(since=None, limit=10)

        assert error.value.code == "provider_busy"
        assert device.commands == []

    async def test_gives_way_to_a_print_that_starts(self) -> None:
        with pytest.raises(ProviderError) as error:
            await client(IDLE, {"state": 9}, history(row())).print_history(
                since=None, limit=10
            )

        assert error.value.code == "provider_busy"

    @pytest.mark.parametrize(
        ("messages", "code"),
        [
            pytest.param(
                [IDLE, {"historyList": {"id": 1}}],
                "provider_invalid_response",
                id="not-a-list",
            ),
            pytest.param(
                [IDLE, '{"historyList": [{"id": 17'],
                "provider_invalid_response",
                id="cut-short",
            ),
            pytest.param([history(row())], "provider_invalid_response", id="no-status"),
            pytest.param(
                [IDLE, ConnectionClosedError(None, None)],
                "provider_transport_error",
                id="connection-lost",
            ),
            pytest.param([asyncio.Event()], "provider_timeout", id="no-greeting"),
        ],
    )
    async def test_reports_a_history_it_cannot_read(self, messages, code) -> None:
        printer = CrealityLanClient(
            URL, timeout=0.1, websocket_connector=Socket(*messages).connect
        )

        with pytest.raises(ProviderError) as error:
            await printer.print_history(since=None, limit=10)

        assert error.value.code == code

    @pytest.mark.parametrize(
        ("afterwards", "code"),
        [
            pytest.param(IDLE, "provider_history_unanswered", id="still-idle"),
            pytest.param({"state": 1}, "provider_busy", id="printing"),
            pytest.param(asyncio.Event(), "provider_timeout", id="hanging"),
            pytest.param(OSError("no route"), "provider_transport_error", id="gone"),
        ],
    )
    async def test_silence_counts_only_from_a_printer_still_idle(
        self, afterwards, code
    ) -> None:
        device = Socket(
            IDLE, {"nozzleTemp": "25.0"}, asyncio.Event(), refresh=Socket(afterwards)
        )
        printer = CrealityLanClient(
            URL, timeout=0.1, websocket_connector=device.connect
        )

        with pytest.raises(ProviderError) as error:
            await printer.print_history(since=None, limit=10)

        assert error.value.code == code
        assert len(device.commands) == 1

    async def test_rejects_an_empty_page(self) -> None:
        with pytest.raises(ValueError, match="history limit"):
            await client(IDLE, history()).print_history(since=None, limit=0)

    @pytest.mark.parametrize(
        "broken",
        [
            pytest.param('{"historyList": [{"id": 17', id="cut-short"),
            pytest.param(b'{"historyList": [{"id": 17', id="binary"),
            pytest.param('{"historyList": [{"id": 1, "id": 2}]}', id="repeated-field"),
        ],
    )
    async def test_the_monitor_survives_a_broken_history(self, broken) -> None:
        updates = await collect(PRINTING, broken, {"state": 2})

        assert [update.state for update in updates] == ["printing", "complete"]
