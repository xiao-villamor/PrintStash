"""Loopback UltiMaker local v1 emulator. Run python -m printstash_core_testkit.mock_ultimaker.

The demo combines synthetic temperatures and identity with the printing numbers from
https://github.com/helloingob/Ultimaster/blob/231090a155db6502307087f02341c5ce033344f1/Ultimaster-API/src/test/resources/de/fhl/ultimaster/api/v1/response/print_job/PrintJobGetLive.json
Cleanup temperatures, timing and empty result come from
https://github.com/Ultimaker/Cura/issues/1110#issuecomment-332885291
The four completed jobs retain the durations of the public PrintJobs history in the
same Ultimaster fixtures. Names, times, IDs and all other outcomes are synthetic.

A write needs the Digest credentials of an approved pairing. The new state goes in
an object, the form that Cura sent; a bare string is refused:
https://github.com/Ultimaker/Cura/blob/00e22d6c112bb5e750d115876b9b4d1cdc777c44/plugins/UM3NetworkPrinting/src/LegacyUM3PrinterOutputController.py#L32-L34
A pause while the print resumes stops the printer, as firmware 8.0 did:
https://community.ultimaker.com/topic/42906-firmware-81-bug-err999-on-api-pause-call/
The sources of a pause are those of the official API document:
https://gist.github.com/SimonIT/ea672554e9d642b517202125b10d3b37
The other refusals are synthetic.
"""

from __future__ import annotations

import argparse
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import md5
from ipaddress import ip_address
from typing import Any, Literal, get_args
from urllib.request import parse_http_list, parse_keqv_list
from uuid import UUID, uuid4

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request, Response
from starlette.datastructures import UploadFile

Scenario = Literal[
    "idle",
    "pre_print",
    "printing",
    "pausing",
    "paused",
    "resuming",
    "wait_user_action",
    "post_print",
    "wait_cleanup",
    "finished",
    "aborted",
    "failed",
    "error",
]
PauseSource = Literal["unknown", "gcode", "display", "flowsensor", "printer", "api"]
_RESULTS = {"finished": "Finished", "aborted": "Aborted", "failed": "Failed"}
_DEMO_ID = "5504ddbe-b785-4aba-8e98-e18851fe0f09"


def _printer(
    status: str, bed: tuple[float, float], nozzles: list[tuple[float, float]]
) -> dict[str, Any]:
    return {
        "status": status,
        "bed": {"temperature": {"current": bed[0], "target": bed[1]}},
        "heads": [
            {
                "extruders": [
                    {"hotend": {"temperature": {"current": current, "target": target}}}
                    for current, target in nozzles
                ]
            }
        ],
    }


@dataclass
class UltiMakerDevice:
    """Seed history in wire order, newest first."""

    status: Scenario = "printing"
    requests: int = 0
    history: list[dict[str, Any]] = field(default_factory=list)
    pairing: tuple[str, str] = ("user", "secret")
    submissions: list[bytes] = field(default_factory=list)
    controls: list[str] = field(default_factory=list)
    pause_source: PauseSource = "unknown"
    job_name: str = "demo.gcode"
    job_id: str = _DEMO_ID

    def advance(self) -> None:
        """Finish what the printer is doing on the way to another state."""
        ends: dict[str, Scenario] = {
            "pre_print": "printing",
            "pausing": "paused",
            "resuming": "printing",
        }
        self.status = ends.get(self.status, self.status)

    def authorize(self, request: Request) -> None:
        scheme, _, sent = request.headers.get("authorization", "").partition(" ")
        given = parse_keqv_list(parse_http_list(sent)) if scheme == "Digest" else {}
        user, key = self.pairing
        secret = md5(f"{user}:printer:{key}".encode()).hexdigest()
        target = md5(f"{request.method}:{request.url.path}".encode()).hexdigest()
        middle = ":".join(given.get(part, "") for part in ("nonce", "nc", "cnonce"))
        expected = md5(f"{secret}:{middle}:auth:{target}".encode()).hexdigest()
        if given.get("username") != user or given.get("response") != expected:
            nonce = secrets.token_hex(8)
            challenge = f'Digest realm="printer", nonce="{nonce}", qop="auth"'
            raise HTTPException(401, headers={"WWW-Authenticate": challenge})

    def change(self, target: object) -> None:
        match target, self.status:
            case "pause", "resuming":
                self.status = "error"
            case "pause", "printing" | "pre_print":
                self.status, self.pause_source = "pausing", "api"
            case "print", "paused":
                self.status = "resuming"
            case (
                "abort",
                "pre_print" | "printing" | "pausing" | "paused" | "resuming",
            ):
                self.status = "aborted"
            case _:
                raise HTTPException(400)
        self.controls.append(str(target))

    def load_history(self) -> None:
        """Replay a pending cleanup, two interrupted jobs and four finished prints."""
        now = datetime.now(UTC).replace(tzinfo=None, microsecond=0)
        records = []
        for i, (result, elapsed, estimate, wall) in enumerate(
            [
                ("", 9249, 9248, 9250),
                ("Failed", 0, 100, 10),
                ("Aborted", 0, 100, 5),
                ("Finished", 1261.0, 1265, 1517),
                ("Finished", 1136.0, 1142, 1438),
                ("Finished", 1905.0, 1803, 2073),
                ("Finished", 1438.0, 1346, 1703),
            ]
        ):
            start = now - timedelta(hours=i + 3)
            records.append(
                {
                    "uuid": str(UUID(int=i + 1, version=4)),
                    "name": "sample.gcode",
                    "datetime_started": start.isoformat(),
                    "datetime_finished": (start + timedelta(seconds=wall)).isoformat(),
                    "result": result,
                    "time_elapsed": elapsed,
                    "time_estimated": estimate,
                    "time_total": 0,
                }
            )
        self.history = records


def create_app() -> tuple[FastAPI, UltiMakerDevice]:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    device = UltiMakerDevice()

    @app.get("/api/v1/printer")
    async def printer() -> dict[str, Any]:
        device.requests += 1
        if device.status in ("idle", "error"):
            return _printer(device.status, (22, 0), [(25, 0), (26, 0)])
        if device.status == "wait_cleanup":
            return _printer("printing", (22.8, 0), [(27.7, 0), (27.6, 0)])
        return _printer("printing", (44.4, 60), [(22.8, 0), (210, 215)])

    @app.get("/api/v1/print_job")
    async def print_job() -> dict[str, Any]:
        device.requests += 1
        status = device.status
        if status in ("idle", "error"):
            raise HTTPException(404)
        identity = {"uuid": device.job_id, "name": device.job_name}
        if status == "wait_cleanup":
            return {
                **identity,
                "state": "wait_cleanup",
                "progress": 1.0,
                "time_elapsed": 9249,
                "time_total": 9248,
                "result": "",
            }
        if status == "printing":
            return {
                **identity,
                "state": "printing",
                "progress": 0.25226004420178255,
                "time_elapsed": 1085,
                "time_total": 4303,
                "result": "",
            }
        result = _RESULTS.get(status)
        progress = (
            1.0
            if status in ("post_print", "finished")
            else 0.0
            if status == "pre_print"
            else 0.25
        )
        return {
            **identity,
            "state": "wait_cleanup" if result else status,
            "result": result or "",
            "progress": progress,
            "time_elapsed": int(progress * 4800),
            "time_total": 4800,
        }

    @app.post("/api/v1/print_job", status_code=201)
    async def submit(request: Request) -> dict[str, str]:
        device.authorize(request)
        if device.status != "idle":
            raise HTTPException(405)
        async with request.form() as form:
            file, name = form.get("file"), form.get("jobname")
            if not isinstance(file, UploadFile) or not isinstance(name, str):
                raise HTTPException(400)
            device.submissions.append(await file.read())
        device.status, device.job_name = "pre_print", name
        device.job_id = str(uuid4())
        return {"message": "accepted", "uuid": device.job_id}

    @app.get("/api/v1/print_job/state")
    async def job_state() -> str:
        return (await print_job())["state"]

    @app.get("/api/v1/print_job/pause_source")
    async def pause_source() -> str:
        await print_job()
        return device.pause_source

    @app.put("/api/v1/print_job/state", status_code=204)
    async def change_state(request: Request) -> Response:
        device.authorize(request)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400)
        device.change(body.get("target"))
        return Response(status_code=204)

    @app.get("/api/v1/history/print_jobs")
    async def history(
        offset: int = Query(0, ge=0), count: int = Query(50, ge=0)
    ) -> list[dict[str, Any]]:
        return device.history[offset : offset + count]

    @app.get("/health")
    async def health() -> dict[str, int]:
        return {"requests": device.requests}

    @app.post("/emulator/history")
    async def load_history() -> dict[str, int]:
        device.load_history()
        return {"records": len(device.history)}

    @app.post("/emulator/state")
    async def state(
        status: Scenario, pause_source: PauseSource = "unknown"
    ) -> dict[str, str]:
        device.status, device.pause_source = status, pause_source
        return {"status": status}

    return app, device


def printing_device() -> FastAPI:
    return create_app()[0]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--state", choices=get_args(Scenario), default="printing")
    args = parser.parse_args()
    if args.host != "localhost" and not ip_address(args.host).is_loopback:
        parser.error("Use a loopback address")
    app, device = create_app()
    device.status = args.state
    uvicorn.run(app, host=args.host, port=args.port, access_log=False, ws="none")


if __name__ == "__main__":
    main()
