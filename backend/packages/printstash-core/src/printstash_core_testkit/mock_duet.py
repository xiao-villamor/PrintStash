"""Loopback Duet 3 SBC emulator. Run python -m printstash_core_testkit.mock_duet.

Idle telemetry is reduced from a Duet 3 MB6HC /machine/status recording:
https://github.com/DanalEstes/DuetWebAPI/issues/2#issuecomment-750845479
Other scenarios are synthetic. Session handling follows the DSF OpenAPI:
https://github.com/Duet3D/DuetSoftwareFramework/blob/7ad51f2c58c0e12537bd7ccac228b59303e70f2d/OpenAPI.yaml
"""

from __future__ import annotations

import argparse
import secrets
from dataclasses import dataclass, field
from ipaddress import ip_address
from typing import Any, Literal, get_args

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response

Scenario = Literal[
    "idle", "processing", "paused", "simulating", "completed", "cancelled", "aborted"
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


def _model(status: Scenario) -> dict[str, Any]:
    model = _idle()
    filename = "0:/gcodes/cube.gcode"
    if status in ("processing", "paused", "simulating"):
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
    sessions: set[str] = field(default_factory=set, repr=False)
    requests: int = 0

    def set_state(self, status: Scenario) -> None:
        self.model = _model(status)

    def session(self, request: Request) -> str:
        key = request.headers.get("X-Session-Key")
        if not key or key not in self.sessions:
            raise HTTPException(403)
        return key


def create_app() -> tuple[FastAPI, DuetDevice]:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    device = DuetDevice()

    @app.get("/machine/connect")
    async def connect(password: str | None = None) -> dict[str, str]:
        if password != device.password:
            raise HTTPException(403)
        key = secrets.token_hex(16)
        device.sessions.add(key)
        return {"sessionKey": key}

    @app.get("/machine/status")
    async def status(request: Request) -> dict[str, Any]:
        device.session(request)
        device.requests += 1
        return device.model

    @app.get("/machine/disconnect")
    async def disconnect(request: Request) -> Response:
        device.sessions.remove(device.session(request))
        return Response(status_code=204)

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
