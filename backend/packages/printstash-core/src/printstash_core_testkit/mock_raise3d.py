"""Loopback RaiseTouch API. Run python -m printstash_core_testkit.mock_raise3d.

Job, basic and both nozzle readings for the running case, with synthetic file and ID:
https://github.com/ptro46/kore.io.raise3d/blob/c37ac8620e999322f870a335312ba8e8e61ecc40/README.md
Login, running status and errors follow the published protocol examples:
https://github.com/Cobular/Raise3d/tree/ce54c696db85f74533bf6aa6b0ca93ff46d7c6f7/raise3d-client/docs
All other states are synthetic.

With writes allowed it follows the published job calls: a refusal carries an error
code, a control shows as ``busy`` in the next reading before its result, and the
view of a finished job refuses a new one until somebody closes it at the printer.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import secrets
from dataclasses import dataclass, field
from ipaddress import ip_address
from time import monotonic
from typing import Any, Literal, get_args

import uvicorn
from fastapi import FastAPI, Request
from starlette.datastructures import UploadFile

Scenario = Literal["running", "paused", "idle", "completed", "stopped", "busy", "error"]


@dataclass
class Raise3DDevice:
    password: str = field(default="test-password", repr=False)
    status: Scenario = "running"
    tokens: dict[str, float] = field(default_factory=dict, repr=False)
    uploaded: bytes = b""
    name: str = "demo.gcode"
    starts: int = 0
    logins: int = 0
    requests: int = 0
    settling: int = 0

    def running_status(self) -> str:
        if self.settling:
            self.settling -= 1
            return "busy"
        return "idle" if self.status == "stopped" else self.status

    def job(self) -> dict[str, Any]:
        if self.status in ("idle", "busy", "error"):
            return {}
        finished = self.status == "completed"
        return {
            "file_name": f"Local/{self.name}",
            "job_id": f"TESTSERIAL01_TESTSERIAL02_{self.starts}"
            if self.starts
            else "TESTSERIAL01_TESTSERIAL02_demo",
            "job_status": self.status,
            "print_progress": 100 if finished else 1.1019070148468018,
            "printed_layer": 43 if finished else 6,
            "printed_time": 3689 if finished else 444,
            "total_layer": 43,
            "total_time": 3689,
        }


def _refusal(code: int, message: str) -> dict[str, Any]:
    return {"status": 0, "error": {"code": code, "msg": message}}


def _enable_queue(app: FastAPI, device: Raise3DDevice) -> None:
    @app.post("/v1/fileops/upload")
    @app.post("/v1/job/newjob/set")
    @app.post("/v1/job/currentjob/set")
    async def write(request: Request, token: str = "") -> dict[str, Any]:
        if device.tokens.get(token, 0) <= monotonic():
            return _refusal(401, "token error")
        if request.url.path.endswith("/upload"):
            async with request.form() as form:
                file = form.get("file")
                desc = form.get("desc")
                if (
                    not isinstance(file, UploadFile)
                    or not file.filename
                    or not isinstance(desc, str)
                    or json.loads(desc) != {"dir_path": "Local"}
                ):
                    return _refusal(10005, "wrong directory")
                device.uploaded = await file.read()
                device.name = file.filename
        elif request.url.path.endswith("/newjob/set"):
            if (
                device.status not in ("idle", "stopped")
                or not device.uploaded
                or await request.json() != {"file_path": f"Local/{device.name}"}
            ):
                return _refusal(500, "refused")
            device.starts += 1
            device.status = "running"
        else:
            match (await request.json()).get("operate"), device.status:
                case "pause", "running":
                    device.status = "paused"
                case "resume", "paused":
                    device.status = "running"
                case "stop", "running" | "paused":
                    device.status = "stopped"
                case _:
                    return _refusal(500, "refused")
            device.settling = 1
        return {"status": 1}


def create_app(*, allow_writes: bool = False) -> tuple[FastAPI, Raise3DDevice]:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    device = Raise3DDevice()

    @app.get("/v1/login")
    async def login(sign: str = "", timestamp: str = "") -> dict[str, Any]:
        message = f"password={device.password}&timestamp={timestamp}".encode()
        digest = hashlib.sha1(message).hexdigest()
        expected = hashlib.md5(digest.encode()).hexdigest()
        if (
            len(timestamp) != 13
            or not timestamp.isascii()
            or not timestamp.isdecimal()
            or not secrets.compare_digest(sign.encode(), expected.encode())
        ):
            return {
                "status": 0,
                "error": {"code": 10000, "msg": "sign error or password error"},
            }
        device.logins += 1
        token = secrets.token_hex(16)
        now = monotonic()
        device.tokens = {
            key: expiry for key, expiry in device.tokens.items() if expiry > now
        }
        device.tokens[token] = now + 86400
        return {"status": 1, "data": {"token": token}}

    @app.get("/v1/printer/runningstatus")
    @app.get("/v1/job/currentjob")
    @app.get("/v1/printer/basic")
    @app.get("/v1/printer/nozzle1")
    @app.get("/v1/printer/nozzle2")
    async def read(request: Request, token: str = "") -> dict[str, Any]:
        if token not in device.tokens or device.tokens[token] <= monotonic():
            return _refusal(401, "token error")
        device.requests += 1
        data: dict[str, Any]
        match request.url.path:
            case "/v1/printer/runningstatus":
                data = {"running_status": device.running_status()}
            case "/v1/job/currentjob":
                data = device.job()
            case "/v1/printer/basic":
                data = {
                    "fan_cur_speed": 50,
                    "fan_tar_speed": 50,
                    "feed_cur_rate": 100,
                    "feed_tar_rate": 100,
                    "heatbed_cur_temp": 99,
                    "heatbed_tar_temp": 100,
                }
            case "/v1/printer/nozzle1" | "/v1/printer/nozzle2":
                rate = 98 if request.url.path.endswith("1") else 100
                data = {
                    "flow_cur_rate": rate,
                    "flow_tar_rate": rate,
                    "nozzle_cur_temp": 276,
                    "nozzle_tar_temp": 275,
                }
            case _:
                raise AssertionError
        return {"status": 1, "data": data}

    @app.get("/health")
    async def health() -> dict[str, int]:
        return {
            "requests": device.requests,
            "logins": device.logins,
            "starts": device.starts,
        }

    @app.post("/emulator/state")
    async def state(status: Scenario) -> dict[str, str]:
        device.status = status
        return {"status": status}

    if allow_writes:
        _enable_queue(app, device)
    return app, device


def printing_device() -> FastAPI:
    return create_app()[0]


def idle_device() -> FastAPI:
    """A printer that waits and accepts a file, a start and the controls."""
    app, device = create_app(allow_writes=True)
    device.status = "idle"
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=10800)
    parser.add_argument("--state", choices=get_args(Scenario), default="running")
    args = parser.parse_args()
    if args.host != "localhost" and not ip_address(args.host).is_loopback:
        parser.error("Use a loopback address")
    app, device = create_app()
    device.status = args.state
    uvicorn.run(app, host=args.host, port=args.port, access_log=False, ws="none")


if __name__ == "__main__":
    main()
