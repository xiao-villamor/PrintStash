# pyright: basic
"""A mock OctoPrint service for client contract tests.

Speaks the subset of the stable OctoPrint API the client drives: version,
printer/job status, recursive file listing (with folders, to exercise
``_flatten_files``), multipart upload, delete, select+print start, the
``/api/job`` pause/resume/cancel command endpoint, and the push socket with its
state messages and print events. ``X-Api-Key`` only — no digest auth in real
OctoPrint installs.

OctoPrint outlives the printer behind it. ``app.state.link`` says what became of
that connection, and OctoPrint then answers ``/api/printer`` with 409.

Hands out keys the way the bundled Application Keys plugin does. ``POST
/emulator/keys/{decision}`` stands for the person at OctoPrint: ``allow``, ``deny``, or
``expire`` for nobody.

Explicitly asserts the security-relevant contract: a plain upload (no
``print=true``) never starts a print, matching ``OctoPrintClient.upload``'s
call shape (``select=false, print=false``).

Run standalone::

    python -m tests.e2e.fakes.mock_octoprint --port 5000 --print-seconds 5
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, Optional

from fastapi import (
    FastAPI,
    Header,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import UploadFile

from .print_sim import PrintSim

PUSH_INTERVAL_S = 0.5


class PrinterLink(StrEnum):
    """OctoPrint's connection to its printer, by the text it shows for it."""

    OPERATIONAL = "Operational"
    OFFLINE = "Offline"
    CONNECTING = "Connecting"
    LOST = "Offline after error"


_FLAGS = (
    "operational",
    "printing",
    "cancelling",
    "pausing",
    "resuming",
    "finishing",
    "closedOrError",
    "error",
    "paused",
    "ready",
    "sdReady",
)
_LINK_FLAGS = {
    PrinterLink.OFFLINE: {"closedOrError"},
    PrinterLink.CONNECTING: set[str](),
    PrinterLink.LOST: {"closedOrError", "error"},
}
_PRINT_FLAGS = {
    "printing": ("Printing", {"operational", "printing"}),
    "paused": ("Paused", {"operational", "paused"}),
    "finishing": ("Finishing", {"operational", "printing", "finishing"}),
    "cancelled": ("Cancelling", {"operational", "printing", "cancelling"}),
    "error": ("Error", {"closedOrError", "error"}),
}


_UNASKED_REQUEST_SECONDS = 5.0


@dataclass
class _KeyRequest:
    app: str
    token: str = field(default_factory=lambda: secrets.token_hex(16))
    api_key: str | None = None
    asked_at: float = field(default_factory=time.monotonic)

    def forgotten(self) -> bool:
        return time.monotonic() - self.asked_at > _UNASKED_REQUEST_SECONDS


def _add_application_keys(app: FastAPI, granted: set[str]) -> None:
    requests: list[_KeyRequest] = []

    def _alive() -> list[_KeyRequest]:
        requests[:] = [request for request in requests if not request.forgotten()]
        return requests

    @app.get("/plugin/appkeys/probe", status_code=204)
    async def probe() -> Response:
        return Response(status_code=204)

    @app.post("/plugin/appkeys/request", status_code=201)
    async def request_key(request: Request) -> JSONResponse:
        body = await request.json()
        if not body.get("app"):
            raise HTTPException(status_code=400, detail="No app name provided")
        asked = _KeyRequest(body["app"])
        requests.append(asked)
        return JSONResponse(
            {"app_token": asked.token},
            status_code=201,
            headers={"Location": f"{request.url}/{asked.token}"},
        )

    @app.get("/plugin/appkeys/request/{token}")
    async def collect_key(token: str) -> JSONResponse:
        for asked in _alive():
            if secrets.compare_digest(asked.token, token):
                asked.asked_at = time.monotonic()
                if asked.api_key is None:
                    return JSONResponse(
                        {"message": "Awaiting decision"}, status_code=202
                    )
                return JSONResponse({"api_key": asked.api_key})
        raise HTTPException(status_code=404)

    @app.get("/emulator/keys")
    async def waiting() -> list[str]:
        return [asked.app for asked in _alive() if asked.api_key is None]

    @app.post("/emulator/keys/{decision}")
    async def decide(decision: Literal["allow", "deny", "expire"]) -> dict[str, int]:
        decided = [asked for asked in _alive() if asked.api_key is None]
        for asked in decided:
            if decision == "allow":
                asked.api_key = secrets.token_hex(16)
                granted.add(asked.api_key)
            else:
                requests.remove(asked)
        return {"decided": len(decided)}


def create_app(
    *,
    total_mm: float = 1200.0,
    total_seconds: float = 600.0,
    print_seconds: float = 5.0,
    api_key: Optional[str] = None,
    cancel_seconds: float = 4.0,
    finishing_seconds: float = 1.0,
    chamber: tuple[float, float | None] | None = None,
    application_keys: bool = True,
    push: bool = True,
    stored: Sequence[str] = (),
) -> tuple[FastAPI, PrintSim]:
    """Build the service and the print it simulates.

    OctoPrint counts a cancel as printing until it finishes
    (``MachineCom.PRINTING_STATES``), which takes ``cancel_seconds`` here. It announces
    ``PrintDone`` and then counts as printing until the printer has carried out its
    last moves (``STATE_FINISHING``), which takes ``finishing_seconds``.
    ``stored`` names more files, with their folders. Without ``push`` the socket is
    missing, as behind a proxy that does not pass it on.
    """
    sim = PrintSim(
        total_mm=total_mm, total_seconds=total_seconds, print_seconds=print_seconds
    )
    files: list[dict[str, Any]] = [
        {
            "type": "machinecode",
            "name": path.rpartition("/")[2],
            "path": path,
            "size": 42,
            "date": int(time.time()),
        }
        for path in ("existing.gcode", *stored)
    ]
    app = FastAPI()
    app.state.link = PrinterLink.OPERATIONAL
    cancel_began: list[float] = []
    finish_began: list[float] = []
    granted: set[str] = set()
    sessions: set[str] = set()

    def _settle() -> None:
        """Latch a completed print, and end a cancel that has taken its time.

        A lost connection ends the print and deselects its file.
        """
        sim.progress()
        if app.state.link is not PrinterLink.OPERATIONAL:
            sim.emergency_stop()
        if sim.state != "cancelled":
            cancel_began.clear()
        elif not cancel_began:
            cancel_began.append(time.monotonic())
        elif time.monotonic() - cancel_began[0] >= cancel_seconds:
            cancel_began.clear()
            sim.state = "standby"
        if sim.state != "complete":
            finish_began.clear()
        elif not finish_began:
            finish_began.append(time.monotonic())

    def _finishing() -> bool:
        return (
            bool(finish_began)
            and time.monotonic() - finish_began[0] < finishing_seconds
        )

    def _state() -> dict[str, Any]:
        _settle()
        if app.state.link is PrinterLink.OPERATIONAL:
            text, raised = _PRINT_FLAGS.get(
                "finishing" if _finishing() else sim.state,
                ("Operational", {"operational", "ready"}),
            )
        else:
            text, raised = app.state.link.value, _LINK_FLAGS[app.state.link]
        return {"text": text, "flags": {flag: flag in raised for flag in _FLAGS}}

    def _require_operational() -> dict[str, Any]:
        state = _state()
        if not state["flags"]["operational"]:
            raise HTTPException(status_code=409, detail="Printer is not operational")
        return state

    def _job() -> dict[str, Any]:
        """The selected file and its print, which a lost connection forgets.

        A file stays selected after its print. A finished one keeps its figures and a
        cancelled one loses them.
        """
        state = _state()
        selected = sim.filename
        known = next((item for item in files if item["path"] == selected), {})
        begun = bool(selected) and (sim.is_active() or sim.state == "complete")
        elapsed = sim.elapsed()
        return {
            "job": {
                "file": {
                    "name": selected.rpartition("/")[2] or None,
                    "path": selected or None,
                    "display": selected.rpartition("/")[2] or None,
                    "origin": "local" if selected else None,
                    "size": known.get("size"),
                    "date": known.get("date"),
                },
                "estimatedPrintTime": None,
                "filament": None,
            },
            "progress": {
                "completion": round(sim.progress() * 100, 2) if begun else None,
                "filepos": None,
                "printTime": round(elapsed) if begun else None,
                "printTimeLeft": max(0, round(sim.total_seconds - elapsed))
                if begun
                else None,
                "printTimeLeftOrigin": "linear" if begun else None,
            },
            "state": state,
        }

    def _temperature() -> dict[str, dict[str, float | None]]:
        active = sim.is_active()
        temperature: dict[str, dict[str, float | None]] = {
            "bed": {
                "actual": 60.0 if active else 25.0,
                "target": 60.0 if active else 0.0,
            },
            "tool0": {
                "actual": 210.0 if active else 25.0,
                "target": 210.0 if active else 0.0,
            },
        }
        if chamber is not None:
            temperature["chamber"] = {"actual": chamber[0], "target": chamber[1]}
        return temperature

    def _require_ready() -> None:
        """OctoPrint 1.10.3 selects no file while it has a print (``is_ready``)."""
        _require_operational()
        if sim.is_active() or _finishing() or sim.state in ("cancelled", "error"):
            raise HTTPException(
                status_code=409,
                detail="Printer is already printing, cannot select a new file",
            )

    def _check_key(x_api_key: Optional[str]) -> None:
        if api_key and x_api_key != api_key and x_api_key not in granted:
            raise HTTPException(status_code=401, detail="Invalid API key")

    if application_keys:
        _add_application_keys(app, granted)

    @app.get("/api/version")
    async def version(x_api_key: Optional[str] = Header(None)) -> dict:
        _check_key(x_api_key)
        return {"api": "0.1", "server": "1.9.0", "text": "OctoPrint Mock"}

    @app.get("/api/printer")
    async def printer(x_api_key: Optional[str] = Header(None)) -> dict:
        _check_key(x_api_key)
        return {
            "state": _require_operational(),
            "temperature": _temperature(),
            "sd": {"ready": False},
        }

    @app.get("/api/job")
    async def job(x_api_key: Optional[str] = Header(None)) -> dict:
        _check_key(x_api_key)
        reported = _job()
        return {**reported, "state": reported["state"]["text"]}

    @app.post("/api/job")
    async def job_command(
        request: Request, x_api_key: Optional[str] = Header(None)
    ) -> Response:
        _check_key(x_api_key)
        _require_operational()
        body = await request.json()
        command = body.get("command")
        action = body.get("action")
        if command == "cancel":
            if not sim.is_active():
                raise HTTPException(status_code=409, detail="No active job")
            sim.cancel()
        elif command == "pause" and action == "pause":
            if sim.state != "printing":
                raise HTTPException(status_code=409, detail="Not printing")
            sim.pause()
        elif command == "pause" and action == "resume":
            if sim.state != "paused":
                raise HTTPException(status_code=409, detail="Not paused")
            sim.resume()
        else:
            raise HTTPException(status_code=400, detail="Unknown command")
        return Response(status_code=204)

    def _folder(folder: str) -> list[dict[str, Any]]:
        prefix = f"{folder}/" if folder else ""
        inside = [item for item in files if item["path"].startswith(prefix)]
        names = {item["path"][len(prefix) :].partition("/")[::2] for item in inside}
        return [
            {
                "type": "folder",
                "name": name,
                "path": f"{prefix}{name}",
                "children": _folder(f"{prefix}{name}"),
            }
            for name in sorted({name for name, rest in names if rest})
        ] + [
            {**item, "origin": "local"}
            for item in inside
            if "/" not in item["path"][len(prefix) :]
        ]

    @app.get("/api/files")
    async def list_files(
        recursive: bool = False, x_api_key: Optional[str] = Header(None)
    ) -> dict:
        _check_key(x_api_key)
        return {"files": _folder("")}

    @app.post("/api/files/local")
    async def upload(
        request: Request, x_api_key: Optional[str] = Header(None)
    ) -> JSONResponse:
        _check_key(x_api_key)
        form = await request.form()
        upload_file = form["file"]
        if isinstance(upload_file, UploadFile):
            name = upload_file.filename or "upload.gcode"
            size = len(await upload_file.read())
        else:
            name = "upload.gcode"
            size = 0
        subdir = str(form.get("path", "") or "")
        path = f"{subdir}/{name}" if subdir else name
        files[:] = [f for f in files if f["path"] != path]
        files.append(
            {
                "type": "machinecode",
                "name": name,
                "path": path,
                "size": size,
                "date": time.time(),
            }
        )
        # Security contract: OctoPrintClient.upload always sends select=false,
        # print=false — a plain upload must never start a print.
        should_print = str(form.get("print", "")).lower() in ("true", "1", "yes")
        should_select = str(form.get("select", "")).lower() in ("true", "1", "yes")
        if should_print:
            _require_ready()
            sim.start(path)
        return JSONResponse(
            {"done": True, "files": {"local": {"name": name, "path": path}}},
            status_code=201 if not (should_select or should_print) else 200,
        )

    @app.delete("/api/files/local/{path:path}")
    async def delete_file(
        path: str, x_api_key: Optional[str] = Header(None)
    ) -> Response:
        _check_key(x_api_key)
        if sim.is_active() and sim.filename == path:
            raise HTTPException(status_code=409, detail="File is currently in use")
        if not any(item["path"] == path for item in files):
            raise HTTPException(status_code=404)
        files[:] = [f for f in files if f["path"] != path]
        return Response(status_code=204)

    @app.post("/api/files/local/{path:path}")
    async def select_and_print(
        path: str, request: Request, x_api_key: Optional[str] = Header(None)
    ) -> Response:
        _check_key(x_api_key)
        if not any(item["path"] == path for item in files):
            raise HTTPException(status_code=404)
        body = await request.json()
        if body.get("command") == "select":
            _require_ready()
            if body.get("print"):
                sim.start(path)
        return Response(status_code=204)

    def _ended(before: tuple[str, str]) -> list[dict[str, Any]]:
        """The events of the print that was under way in ``before`` and now is over.

        A cancel announces itself twice, as cancelled and then as failed. OctoPrint
        1.11.3 announces a lost connection only for a print that was not paused.
        """
        state, path = before
        cut_off = app.state.link is not PrinterLink.OPERATIONAL
        if cut_off and state == "paused":
            return []
        if state not in ("printing", "paused", "cancelled") or (
            sim.is_active() or sim.state == "cancelled"
        ):
            return []
        if sim.state == "complete":
            endings = [("PrintDone", None)]
        elif cut_off or sim.state == "error":
            endings = [("PrintFailed", "error")]
        else:
            endings = [("PrintCancelled", None), ("PrintFailed", "cancelled")]
        payload = {"name": path.rpartition("/")[2], "path": path, "origin": "local"}
        return [
            {"type": kind, "payload": payload | ({"reason": why} if why else {})}
            for kind, why in endings
        ]

    def _begun(before: tuple[str, str]) -> list[dict[str, Any]]:
        if not sim.is_active() or before[0] in ("printing", "paused"):
            return []
        path = sim.filename
        payload = {"name": path.rpartition("/")[2], "path": path, "origin": "local"}
        return [{"type": "PrintStarted", "payload": payload}]

    async def _follow(ws: WebSocket) -> None:
        kind = "history"
        before = (sim.state, sim.filename)
        while True:
            reported = _job()
            for event in (*_ended(before), *_begun(before)):
                await ws.send_json({"event": event})
            connected = app.state.link is PrinterLink.OPERATIONAL
            before = (sim.state, sim.filename)
            temps = [{"time": int(time.time()), **_temperature()}] if connected else []
            await ws.send_json(
                {kind: {**reported, "temps": temps, "logs": [], "messages": []}}
            )
            kind = "current"
            await asyncio.sleep(PUSH_INTERVAL_S)

    if push:

        @app.post("/api/login")
        async def login(x_api_key: Optional[str] = Header(None)) -> dict[str, str]:
            _check_key(x_api_key)
            session = secrets.token_hex(16)
            sessions.add(session)
            return {"name": "printstash", "session": session}

        @app.websocket("/sockjs/websocket")
        async def push_socket(ws: WebSocket) -> None:
            await ws.accept()
            try:
                await ws.send_json({"connected": {"version": "1.11.3"}})
                offered = str((await ws.receive_json()).get("auth", ""))
                if offered.partition(":")[2] not in sessions:
                    await ws.send_json({"reauthRequired": {"reason": "stale"}})
                    return
                await _follow(ws)
            except WebSocketDisconnect:
                return

    return app, sim


def main() -> None:
    parser = argparse.ArgumentParser(description="Mock OctoPrint service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--total-mm", type=float, default=1200.0)
    parser.add_argument("--total-seconds", type=float, default=600.0)
    parser.add_argument("--print-seconds", type=float, default=5.0)
    parser.add_argument("--api-key", default=None)
    args = parser.parse_args()

    import uvicorn

    app, _ = create_app(
        total_mm=args.total_mm,
        total_seconds=args.total_seconds,
        print_seconds=args.print_seconds,
        api_key=args.api_key,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
