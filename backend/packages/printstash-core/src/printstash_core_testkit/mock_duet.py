"""Loopback Duet 3 SBC emulator. Run python -m printstash_core_testkit.mock_duet.

Idle telemetry is reduced from a Duet 3 MB6HC /machine/status recording:
https://github.com/DanalEstes/DuetWebAPI/issues/2#issuecomment-750845479
The object model after a print has the shape of a DSF 3.4.1 capture:
https://forum.duet3d.com/post/290039
Other scenarios are synthetic. Session handling follows the DSF OpenAPI:
https://github.com/Duet3D/DuetSoftwareFramework/blob/7ad51f2c58c0e12537bd7ccac228b59303e70f2d/OpenAPI.yaml

It takes a file and M32, M25, M24, M0, M112 and M999. A code answers with text once
it is done, whether it worked or not, and M0 needs a paused print:
https://forum.duet3d.com/post/365451 and https://forum.duet3d.com/post/216319
``macro_seconds`` is how long a pause, resume or cancel macro runs, and
``late_result_seconds`` lets the status go on showing it after the answer to M0.
"""

from __future__ import annotations

import argparse
import asyncio
import math
import re
import secrets
import time
from dataclasses import dataclass, field
from ipaddress import ip_address
from typing import Any, Literal, get_args

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response

Scenario = Literal[
    "idle",
    "processing",
    "pausing",
    "paused",
    "resuming",
    "simulating",
    "cancelling",
    "stopping",
    "completed",
    "cancelled",
    "aborted",
    "halted",
]


def _idle() -> dict[str, Any]:
    return {
        "state": {"status": "idle", "machineMode": "FFF", "currentTool": 0},
        "job": {
            "file": {"fileName": None, "size": 0, "numLayers": 0},
            "filePosition": 0,
            "duration": None,
            "layer": None,
            "lastDuration": 0,
            "lastFileName": None,
            "lastFileAborted": False,
            "lastFileCancelled": False,
            "lastFileSimulated": False,
        },
        "tools": [
            {"number": 0, "heaters": [1], "fans": [5]},
            {"number": 1, "heaters": [2], "fans": [6]},
        ],
        "heat": {
            "bedHeaters": [0] + [-1] * 11,
            "chamberHeaters": [-1] * 4,
            "heaters": [
                {"current": 29.6, "active": 0, "standby": 0, "state": "off"},
                {"current": 56.4, "active": 220, "standby": 220, "state": "off"},
                {"current": 64.9, "active": 220, "standby": 220, "state": "off"},
                {"current": -273.1, "active": 0, "standby": 0, "state": "off"},
            ],
        },
        "fans": [
            None,
            {"actualValue": 1},
            {"actualValue": 1},
            {"actualValue": 1},
            None,
            {"actualValue": 0},
            {"actualValue": 0},
            {"actualValue": 0},
        ],
        "move": {"speedFactor": 1},
    }


def _model(status: Scenario, filename: str = "0:/gcodes/cube.gcode") -> dict[str, Any]:
    model = _idle()
    if status in ("halted", "cancelling"):
        model["state"]["status"] = status
    elif status == "stopping":
        model["job"]["file"] = {"fileName": filename, "size": 40000, "numLayers": 40}
    elif status in ("processing", "pausing", "paused", "resuming", "simulating"):
        model["state"]["status"] = status
        model["job"].update(
            file={"fileName": filename, "size": 40000, "numLayers": 40},
            filePosition=10000,
            duration=120,
            layer=10,
            timesLeft={"slicer": 90},
        )
        if status != "simulating":
            model["heat"]["heaters"][0].update(current=59.5, active=60, state="active")
            model["heat"]["heaters"][1].update(current=218.5, state="active")
            model["fans"][5]["actualValue"] = 0.5
            model["move"]["speedFactor"] = 1.25
    elif status in ("completed", "cancelled", "aborted"):
        model["job"].update(
            file={"fileName": None, "size": 40000, "numLayers": 40},
            filePosition=39990 if status == "completed" else 10000,
            lastFileName=filename,
            lastDuration=210 if status == "completed" else 120,
            lastFileAborted=status == "aborted",
            lastFileCancelled=status == "cancelled",
        )
    return model


@dataclass
class DuetDevice:
    password: str | None = field(default=None, repr=False)
    model: dict[str, Any] = field(default_factory=lambda: _model("processing"))
    sessions: dict[str, float] = field(default_factory=dict, repr=False)
    session_seconds: float = 8
    requests: int = 0
    files: dict[str, bytes] = field(default_factory=dict)
    codes: list[str] = field(default_factory=list)
    filename: str = "0:/gcodes/cube.gcode"
    macro_seconds: float = 0.05
    late_result_seconds: float = 0

    def set_state(self, status: Scenario) -> None:
        self.model = _model(status, self.filename)

    def session(self, request: Request) -> str:
        key = request.headers.get("X-Session-Key")
        now = time.monotonic()
        if not key or now - self.sessions.get(key, -math.inf) > self.session_seconds:
            raise HTTPException(403)
        self.sessions[key] = now
        return key

    async def _macro(self, during: Scenario, after: Scenario, reply: str) -> str:
        self.set_state(during)
        await asyncio.sleep(self.macro_seconds)
        self.set_state(after)
        return reply

    async def execute(self, code: str) -> str:
        """Run one code and return its reply, which names an error in its text."""
        self.codes.append(code)
        status = self.model["state"]["status"]
        printing = status in ("processing", "pausing", "paused", "resuming")
        if start := re.fullmatch(r'M32 "(.+)"', code):
            if printing:
                return "Error: a file is already being printed"
            if start[1] not in self.files:
                return f"Error: Could not find file {start[1]}"
            self.filename = start[1]
            self.set_state("processing")
            return f"File {start[1]} selected for printing"
        match code, status:
            case "M25", "processing":
                reply = "Resume state saved\nPrinting paused at X10.0 Y10.0 Z2.0"
                return await self._macro("pausing", "paused", reply)
            case "M25", _:
                return "Error: M25: no file is being printed"
            case "M24", "paused":
                return await self._macro("resuming", "processing", "Printing resumed")
            case "M24", _:
                return "Error: M24: no file is selected"
            case "M0", "paused":
                if not self.late_result_seconds:
                    return await self._macro("cancelling", "cancelled", "")
                await self._macro("cancelling", "cancelling", "")
                asyncio.get_running_loop().call_later(
                    self.late_result_seconds, self.set_state, "cancelled"
                )
                return ""
            case "M0", _:
                return "Error: M0: Pause the print first" if printing else ""
            case "M112", _:
                self.set_state("halted")
                return ""
            case "M999", _:
                self.set_state("idle")
                return ""
            case _:
                return "Error: unsupported by the emulator"


def create_app() -> tuple[FastAPI, DuetDevice]:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    device = DuetDevice()

    @app.get("/machine/connect")
    async def connect(password: str | None = None) -> dict[str, str]:
        if device.password is not None and password != device.password:
            raise HTTPException(403)
        key = secrets.token_hex(16)
        device.sessions[key] = time.monotonic()
        return {"sessionKey": key}

    @app.get("/machine/model")
    @app.get("/machine/status")
    async def status(request: Request) -> dict[str, Any]:
        device.session(request)
        device.requests += 1
        return device.model

    @app.get("/machine/disconnect")
    async def disconnect(request: Request) -> Response:
        device.sessions.pop(request.headers.get("X-Session-Key", ""), None)
        return Response(status_code=204)

    @app.put("/machine/file/{filename:path}")
    async def upload(filename: str, request: Request) -> Response:
        device.session(request)
        device.files[filename] = await request.body()
        return Response(status_code=201)

    @app.post("/machine/code")
    async def code(request: Request) -> Response:
        device.session(request)
        reply = await device.execute((await request.body()).decode())
        return Response(reply, media_type="text/plain")

    @app.get("/health")
    async def health() -> dict[str, int]:
        return {"requests": device.requests, "sessions": len(device.sessions)}

    @app.post("/emulator/state")
    async def state(status: Scenario) -> dict[str, str]:
        device.set_state(status)
        return {"status": status}

    return app, device


def printing_device() -> FastAPI:
    return create_app()[0]


def protected_device() -> FastAPI:
    app, device = create_app()
    device.password = "test-password"
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--state", choices=get_args(Scenario), default="processing")
    args = parser.parse_args()
    if args.host != "localhost" and not ip_address(args.host).is_loopback:
        parser.error("Use a loopback address")
    app, device = create_app()
    device.set_state(args.state)
    uvicorn.run(app, host=args.host, port=args.port, access_log=False, ws="none")


if __name__ == "__main__":
    main()
