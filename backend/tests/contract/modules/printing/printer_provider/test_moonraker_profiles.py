"""Exercise native Klipper object names over loopback before client normalization."""

from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

import httpx
import pytest
from websockets.sync.client import ClientConnection, connect

from tests.fakes.mock_printer import MockState, create_app
from tests.fakes.server import start_server


@contextmanager
def _printer(
    profile: str | None = None, *, controls: bool = False
) -> Generator[tuple[httpx.Client, MockState]]:
    app, state = create_app(profile=profile, controls=controls, print_seconds=600)
    server = start_server(app)
    try:
        with httpx.Client(base_url=server.base_url, trust_env=False) as client:
            yield client, state
    finally:
        server.stop()


def _status(client: httpx.Client, **fields: str) -> dict[str, Any]:
    response = client.get("/printer/objects/query", params=fields)
    return response.raise_for_status().json()["result"]["status"]


@contextmanager
def _subscribe(
    client: httpx.Client, objects: dict[str, list[str] | None]
) -> Generator[tuple[ClientConnection, dict[str, Any]]]:
    url = client.base_url.copy_with(scheme="ws", path="/websocket")
    with connect(str(url), proxy=None, open_timeout=5) as ws:
        ws.send(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "printer.objects.subscribe",
                    "params": {"objects": objects},
                }
            )
        )
        reply = json.loads(ws.recv(timeout=5))
        assert reply["id"] == 1
        yield ws, reply["result"]["status"]


def _next_change(ws: ClientConnection, previous: dict[str, Any]) -> dict[str, Any]:
    deadline = time.monotonic() + 5
    while True:
        frame = json.loads(ws.recv(timeout=deadline - time.monotonic()))
        assert frame["method"] == "notify_status_update"
        status = frame["params"][0]
        if status != previous:
            return status


class TestCreateApp:
    def test_reports_u1_tools(self) -> None:
        with _printer("snapmaker_u1") as (client, _):
            status = _status(client)

        assert status["toolhead"]["extruder"] == "extruder2"
        assert status["extruder"]["temperature"] == 31
        assert status["extruder1"]["temperature"] == 42
        assert status["extruder2"]["temperature"] == 220
        assert status["extruder3"]["temperature"] == 205
        assert "extruder0" not in status
        assert status["temperature_sensor cavity"] == {"temperature": 34}
        assert status["fan"]["speed"] == 0.6
        assert status["fan_generic e1_fan"]["speed"] == 0.1
        assert status["fan_generic e2_fan"]["speed"] == 0.6
        assert status["fan_generic e3_fan"]["speed"] == 0.4
        assert status["fan_generic cavity_fan"]["speed"] == 0.25

    @pytest.mark.parametrize(
        ("profile", "fans"),
        [
            pytest.param(
                "sovol_sv08",
                {
                    "fan_generic fan0": 0.6,
                    "fan_generic fan1": 0.6,
                    "fan_generic fan3": 0.25,
                },
                id="sv08",
            ),
            pytest.param(
                "sovol_sv08_max",
                {
                    "fan_generic fan0": 0.6,
                    "fan_generic fan1": 0.6,
                    "fan_generic fan2": 0.4,
                    "fan_generic fan3": 0.25,
                },
                id="max",
            ),
            pytest.param("sovol_sv06_ace", {"fan": 0.6}, id="ace"),
            pytest.param("sovol_sv06_plus_ace", {"fan": 0.6}, id="plus-ace"),
            pytest.param(
                "sovol_zero",
                {
                    "fan_generic fan0": 0.6,
                    "fan_generic fan2": 0.4,
                    "temperature_fan exhaust_fan": 0.8,
                },
                id="zero",
            ),
        ],
    )
    def test_reports_sovol_objects(self, profile: str, fans: dict[str, float]) -> None:
        with _printer(profile) as (client, _):
            status = _status(client)

        assert status["toolhead"]["extruder"] == "extruder"
        assert status["extruder"] == {
            "temperature": 215,
            "target": 215,
            "can_extrude": True,
        }
        assert "extruder1" not in status
        assert {k: v["speed"] for k, v in status.items() if "fan" in k} == fans
        assert not any("chamber" in name or "cavity" in name for name in status)

    def test_reports_k2_objects_under_creality_names(self) -> None:
        with _printer("creality_k2") as (client, _):
            status = _status(client)
            components = client.get("/server/info").json()["result"]["components"]
            spool = client.get("/server/spoolman/spool_id")

        assert status["output_pin fan0"] == {"value": 0.6}
        assert status["temperature_sensor chamber_temp"] == {"temperature": 33.0}
        assert "fan" not in status
        assert "spoolman" not in components
        assert spool.status_code == 404

    def test_reflects_direct_tool_selection(self) -> None:
        with _printer("snapmaker_u1") as (client, state):
            state.active_extruder = "extruder3"

            selected = _status(client, toolhead="extruder", extruder3="temperature")

        assert selected == {
            "toolhead": {"extruder": "extruder3"},
            "extruder3": {"temperature": 205},
        }

    @pytest.mark.parametrize(
        ("profile", "expected"),
        [
            pytest.param("sovol_sv08", {"fan_generic fan0"}, id="sv08"),
            pytest.param(
                "sovol_sv08_max", {"fan_generic fan0", "fan_generic fan2"}, id="max"
            ),
            pytest.param(
                "sovol_zero", {"fan_generic fan0", "fan_generic fan2"}, id="zero"
            ),
            pytest.param("sovol_sv06_ace", {"fan"}, id="ace"),
            pytest.param("sovol_sv06_plus_ace", {"fan"}, id="plus-ace"),
        ],
    )
    def test_subscribes_to_native_fans(self, profile: str, expected: set[str]) -> None:
        objects: dict[str, list[str] | None] = {
            "fan": ["speed"],
            "fan_generic fan0": ["speed"],
            "fan_generic fan2": ["speed"],
        }
        with (
            _printer(profile) as (client, _),
            _subscribe(client, objects) as (_, initial),
        ):
            observed = _status(client, **dict.fromkeys(objects, "speed"))

        assert initial == observed
        present = {name for name in initial if initial[name]["speed"] is not None}
        assert present == expected

    @pytest.mark.parametrize(
        ("profile", "temperature"),
        [(None, 210), ("snapmaker_u1", 31), ("sovol_sv08_max", 215)],
        ids=["generic", "u1", "max"],
    )
    def test_preserves_simulation(self, profile: str | None, temperature: int) -> None:
        with _printer(profile, controls=True) as (client, _):
            client.post(
                "/printer/print/start?filename=existing.gcode"
            ).raise_for_status()
            running = _status(client)
            client.post("/emulator/finish").raise_for_status()
            finished = _status(client)

        assert running["print_stats"]["state"] == "printing"
        assert running["heater_bed"]["temperature"] == 60
        assert running["extruder"]["temperature"] == temperature
        assert finished["print_stats"]["state"] == "complete"
        assert finished["heater_bed"]["temperature"] == 25

    def test_rejects_unknown_profile(self) -> None:
        with pytest.raises(ValueError, match="unknown_model"):
            create_app(profile="unknown_model")


class TestToolControl:
    def test_streams_tool_change(self) -> None:
        objects = {
            "toolhead": ["extruder"],
            "extruder2": ["temperature"],
            "extruder3": ["temperature"],
            "fan": ["speed"],
            "fan_generic e3_fan": ["speed"],
            "temperature_sensor cavity": ["temperature"],
            "extruder0": None,
        }
        with (
            _printer("snapmaker_u1", controls=True) as (client, state),
            _subscribe(client, objects) as (ws, initial),
        ):
            client.post("/emulator/tool?index=3").raise_for_status()
            changed = _next_change(ws, initial)

        assert initial == {
            "toolhead": {"extruder": "extruder2"},
            "extruder2": {"temperature": 220},
            "extruder3": {"temperature": 205},
            "fan": {"speed": 0.6},
            "fan_generic e3_fan": {"speed": 0.4},
            "temperature_sensor cavity": {"temperature": 34},
            "extruder0": {},
        }
        assert changed == {
            "toolhead": {"extruder": "extruder3"},
            "fan": {"speed": 0.4},
        }
        assert state.active_extruder == "extruder3"

    @pytest.mark.parametrize(
        ("index", "tool"), [(0, "extruder"), (1, "extruder1")], ids=["t0", "t1"]
    )
    def test_selects_installed_tool(self, index: int, tool: str) -> None:
        with _printer("snapmaker_u1", controls=True) as (client, state):
            client.post("/emulator/tool", params={"index": index}).raise_for_status()
            selected = _status(client, toolhead="extruder")

        assert selected == {"toolhead": {"extruder": tool}}
        assert state.active_extruder == tool

    @pytest.mark.parametrize(
        ("profile", "index"),
        [("snapmaker_u1", -1), ("snapmaker_u1", 4), ("sovol_zero", 1), (None, 1)],
        ids=["negative", "past-last", "single", "generic"],
    )
    def test_rejects_missing_tool(self, profile: str | None, index: int) -> None:
        with _printer(profile, controls=True) as (client, _):
            initial = _status(client, toolhead="extruder")

            response = client.post("/emulator/tool", params={"index": index})

            assert response.status_code == 422, response.text
            assert _status(client, toolhead="extruder") == initial


class TestChamberControl:
    @pytest.mark.parametrize(
        ("profile", "source", "temperature"),
        [
            pytest.param(None, "temperature_sensor chamber", 32.5, id="sensor"),
            pytest.param(None, "heater_generic chamber", 0.0, id="heater"),
            pytest.param(
                "sovol_sv08_max", "heater_generic chamber_temp", 38.5, id="max"
            ),
            pytest.param(
                "sovol_zero", "heater_generic chamber_heater", 41.0, id="zero"
            ),
        ],
    )
    def test_streams_chamber(
        self, profile: str | None, source: str, temperature: float
    ) -> None:
        with (
            _printer(profile, controls=True) as (client, state),
            _subscribe(client, {source: ["temperature"]}) as (ws, initial),
        ):
            client.post(
                "/emulator/chamber",
                params={"source": source, "temperature": temperature},
            ).raise_for_status()
            changed = _next_change(ws, initial)
            observed = _status(client, **{source: "temperature"})
            client.post(
                "/emulator/chamber", params={"source": source}
            ).raise_for_status()
            removed = _next_change(ws, changed)

        assert initial == {source: {"temperature": None}}
        assert changed == observed == {source: {"temperature": temperature}}
        assert removed == {source: {"temperature": None}}
        assert state.chamber_temperatures == {}

    def test_removes_cavity(self) -> None:
        with _printer("snapmaker_u1", controls=True) as (client, _):
            client.post(
                "/emulator/chamber?source=temperature_sensor%20chamber&temperature=32.5"
            ).raise_for_status()
            client.post(
                "/emulator/chamber?source=temperature_sensor%20cavity"
            ).raise_for_status()

            status = _status(
                client,
                **{
                    "temperature_sensor cavity": "temperature",
                    "temperature_sensor chamber": "temperature",
                },
            )

        assert status == {
            "temperature_sensor cavity": {"temperature": None},
            "temperature_sensor chamber": {"temperature": 32.5},
        }

    @pytest.mark.parametrize(
        ("source", "temperature"),
        [
            ("extruder", "20"),
            ("temperature_sensor cavity", "nan"),
            ("temperature_sensor cavity", "inf"),
        ],
        ids=["wrong-object", "nan", "infinity"],
    )
    def test_rejects_invalid_chamber(self, source: str, temperature: str) -> None:
        with _printer("snapmaker_u1", controls=True) as (client, _):
            response = client.post(
                "/emulator/chamber",
                params={"source": source, "temperature": temperature},
            )

            assert response.status_code == 422, response.text
            assert _status(client)["temperature_sensor cavity"] == {"temperature": 34}

    @pytest.mark.parametrize(
        "path",
        ["tool?index=3", "chamber?source=temperature_sensor%20cavity&temperature=0"],
        ids=["tool", "chamber"],
    )
    def test_omits_controls_by_default(self, path: str) -> None:
        with _printer("snapmaker_u1") as (client, _):
            response = client.post(f"/emulator/{path}")

        assert response.status_code == 404, response.text


async def _listen_url(stderr: asyncio.StreamReader) -> str:
    output = bytearray()
    async with asyncio.timeout(15):
        while line := await stderr.readline():
            output.extend(line)
            match = re.search(rb"http://127\.0\.0\.1:\d+", line)
            if match:
                return match[0].decode()
    raise AssertionError(
        f"Emulator exited before startup: {output.decode(errors='replace')}"
    )


class TestMain:
    @pytest.mark.asyncio
    async def test_serves_cli_profile(self) -> None:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "printstash_core_testkit.mock_printer",
            "--port",
            "0",
            "--profile",
            "snapmaker_u1",
            "--controls",
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            assert process.stderr is not None
            url = await _listen_url(process.stderr)
            async with httpx.AsyncClient(base_url=url, trust_env=False) as client:
                (await client.post("/emulator/tool?index=3")).raise_for_status()
                result = await client.get(
                    "/printer/objects/query?toolhead=extruder&extruder3=temperature"
                )
        finally:
            if process.returncode is None:
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except TimeoutError:
                process.kill()
                await process.wait()

        assert result.json()["result"]["status"] == {
            "toolhead": {"extruder": "extruder3"},
            "extruder3": {"temperature": 205},
        }
