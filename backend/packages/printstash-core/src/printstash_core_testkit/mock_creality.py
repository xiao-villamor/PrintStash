"""Stock Creality WebSocket emulator with deterministic, step-by-step replay.

Every message goes to every connected client, as the firmware does: one client's
file listing reaches a monitor that never asked for it. No command gets a reply of
its own. A start shows in the status a moment later. Pause, resume and stop show a
transitional state at once, and the state they lead to when the test advances.

``files`` lets it list and start a file, ``unindexed`` hides them from that many
listings, ``cfs`` connects a filament station and ``boxes`` is what it says when asked, None for
no answer at all, ``heartbeat_seconds`` is the time between heartbeats, and
``drops_hurried_starts`` loses a start whose connection closes right behind it. A
heartbeat without an answer after ``heartbeat_patience_seconds`` closes its connection.

``history`` lets it answer a history request with its prints, the newest first. A
request during a print gets no answer, and neither does any request without it.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import dataclass, field

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from starlette.types import Message

from .printer_traces import CREALITY_TRACES

_ROOT_THAT_CLOSES = "/usr/data/"
_GCODE_ROOT = "/usr/data/printer_data/gcodes"
_HURRIED_S = 0.1
_START_STEP_S = 0.05

_Fields = dict[str, object]


def _material(position: int, state: int, *told: str, percent: int = 100) -> _Fields:
    """One slot: ``told`` is its material, brand and color, or nothing."""
    material, brand, color = told or ("", "", "")
    return {
        "id": position,
        "vendor": brand,
        "type": material,
        "name": f"{brand} {material}".strip(),
        "rfid": "",
        "color": color,
        "percent": percent,
        "state": state,
        "selected": 0,
        "editStatus": 0 if state == 2 else 1,
        "minTemp": 190,
        "maxTemp": 240,
        "pressure": 0.04,
    }


def cfs_boxes() -> list[_Fields]:
    """The spool holder, then one unit: tagged, empty, typed in and unrecognised."""
    return [
        {
            "id": 0,
            "state": 0,
            "type": 1,
            "materials": [_material(0, 1, "TPU", "Sample Maker", "#02b8a3e")],
        },
        {
            "id": 1,
            "state": 1,
            "type": 0,
            "temp": 27,
            "humidity": 34,
            "sn": "SAMPLE-UNIT",
            "materials": [
                _material(0, 2, "PLA", "Creality", "#01f6feb", percent=64),
                _material(1, 0, "ABS", "Creality", "#0ffffff", percent=0),
                _material(2, 1, "PETG", "Sample Maker", "#0e8590c"),
                _material(3, 1),
            ],
        },
    ]


@dataclass
class CrealityDevice:
    frames: list[dict[str, object]]
    position: int = 0
    commands: int = 0
    connections: int = 0
    connected: int = 0
    files: list[str] | None = None
    unindexed: int = 0
    cfs: bool = False
    boxes: list[_Fields] | None = field(default_factory=cfs_boxes)
    cfs_questions: int = 0
    heartbeat_seconds: float | None = None
    heartbeat_patience_seconds: float = 5
    heartbeats_answered: int = 0
    dropped: int = 0
    drops_hurried_starts: bool = False
    history: list[dict[str, object]] | None = None
    history_requests: int = 0
    starts: list[str] = field(default_factory=list)
    controls: list[str] = field(default_factory=list)
    broadcasts: list[dict[str, object] | str] = field(default_factory=list)

    def advance(self) -> bool:
        if self.position >= len(self.frames) - 1:
            return False
        self.position += 1
        return True

    def greeting(self, position: int) -> dict[str, object]:
        report: dict[str, object] = {}
        for frame in self.frames[: position + 1]:
            if frame.get("state") == 9:
                for key in (
                    "printId",
                    "printStartTime",
                    "printJobTime",
                    "printLeftTime",
                    "printProgress",
                    "usedMaterialLength",
                    "layer",
                    "TotalLayer",
                ):
                    report.pop(key, None)
            report.update(frame)
        if self.cfs:
            report["cfsConnect"] = 1
        return report

    def _then(self, *frames: dict[str, object]) -> None:
        self.frames = [*self.frames[: self.position + 1], *frames]
        self.position += 1

    def _control(self, params: dict[str, object]) -> bool:
        state = self.greeting(self.position).get("state")
        if "stop" in params and state in (1, 5, 6, 8):
            self._then(
                {"state": 7},
                {"targetNozzleTemp": 0, "targetBedTemp0": 0},
                {"state": 4},
            )
            self.controls.append("stop")
        elif params.get("pause") == 1 and state == 1:
            self._then({"state": 6}, {"state": 5})
            self.controls.append("pause")
        elif params.get("pause") == 0 and state == 5:
            self._then({"state": 8}, {"state": 1})
            self.controls.append("resume")
        else:
            return False
        return True

    def list_files(self) -> None:
        shown = [] if self.unindexed else self.files or []
        self.unindexed = max(self.unindexed - 1, 0)
        self.broadcasts.append(
            {
                "retGcodeFileInfo2": [
                    {
                        "type": 8,
                        "name": path.rpartition("/")[2],
                        "path": path,
                        "file_size": 4096,
                        "timeCost": 600,
                    }
                    for path in shown
                ]
            }
        )

    def describe_cfs(self) -> None:
        self.cfs_questions += 1
        if self.boxes is not None:
            self.broadcasts.append(
                {"boxsInfo": {"enable": 1, "materialBoxs": self.boxes}}
            )

    def change_slot(self, unit: int, position: int, *, state: int) -> None:
        """Change one slot and mention it to every client, as the firmware does."""
        for box in self.boxes or ():
            materials = box["materials"]
            if box["id"] == unit and isinstance(materials, list):
                materials[position]["state"] = state
        self.broadcasts.append(
            {"materialState": {"boxId": unit, "materialId": position, "state": state}}
        )

    def printed(
        self,
        name: str,
        started_at: int,
        *,
        seconds: int = 0,
        millimetres: float = 0,
        finished: bool = False,
    ) -> None:
        """Add one print to the history. A row keeps its zeros until the print ends."""
        self.history = [
            {
                "id": started_at,
                "filename": f"{_GCODE_ROOT}/{name}",
                "size": 204800,
                "ctime": started_at - 60,
                "starttime": started_at,
                "startway": 1,
                "usagetime": seconds,
                "usagematerial": millimetres,
                "printfinish": int(finished),
                "thumbnail": f"/usr/data/creality/userdata/history/humbnail/{started_at}.png",
                "filemd5": f"{started_at:032x}",
            },
            *(self.history or []),
        ]

    def load_history(self) -> None:
        """A finished print, a stopped one and one whose end was never recorded."""
        self.printed(
            "bracket.gcode", 1700100000, seconds=5400, millimetres=8120.5, finished=True
        )
        self.printed("clip.gcode", 1700200000, seconds=240, millimetres=310.25)
        self.printed("lid.gcode", 1700300000)

    def _list_history(self) -> None:
        self.history_requests += 1
        if self.history is None or self.greeting(self.position).get("state") not in (
            0,
            2,
            3,
            4,
        ):
            return
        self.broadcasts.append(
            {
                "totalJob": len(self.history),
                "totalUsageTime": 86400,
                "totalUsageMaterial": 120000,
                "historyList": self.history,
            }
        )

    async def begin(self, path: str) -> None:
        self.starts.append(path)
        self._then(
            {"state": 9},
            {"printStartTime": 1700000900, "printFileName": path},
            {"printId": "900"},
            {"state": 1},
        )
        for _ in range(3):
            await asyncio.sleep(_START_STEP_S)
            self.advance()

    def take(self, message: str) -> str | None:
        """Act on one command, and return the path of a start it asks for."""
        command = json.loads(message)
        params = command["params"]
        if self.files is not None and params.get("reqGcodeFile"):
            self.list_files()
            return None
        if self.cfs and params.get("boxsInfo"):
            self.describe_cfs()
            return None
        if params.get("reqHistory"):
            self._list_history()
            return None
        path = str(params.get("opGcodeFile", "")).removeprefix("printprt:")
        if path in (self.files or ()):
            return path
        if not self._control(params):
            self.commands += 1
        return None


async def _left_at_once(socket: WebSocket) -> bool:
    try:
        async with asyncio.timeout(_HURRIED_S):
            return (await socket.receive())["type"] == "websocket.disconnect"
    except TimeoutError:
        return False


def create_app(trace: str = "finish") -> tuple[FastAPI, CrealityDevice]:
    app = FastAPI()
    device = CrealityDevice(CREALITY_TRACES[trace])
    prints: set[asyncio.Task[None]] = set()

    @app.get("/health")
    async def health() -> dict[str, object]:
        return {"trace": trace, "frame": device.position, "commands": device.commands}

    @app.post("/emulator/advance")
    async def advance() -> dict[str, bool]:
        return {"advanced": device.advance()}

    @app.websocket("/")
    async def status(socket: WebSocket) -> None:
        await socket.accept()
        device.connections += 1
        device.connected += 1
        try:
            await serve(socket)
        except WebSocketDisconnect:
            return
        finally:
            device.connected -= 1
            device.broadcasts.append({"connectionCount": device.connected})

    async def serve(socket: WebSocket) -> None:
        sent = device.position
        heard = len(device.broadcasts)
        device.broadcasts.append({"connectionCount": device.connected})
        answered = True
        next_heartbeat = asyncio.get_running_loop().time()
        patience_ends = next_heartbeat
        if trace == "hi":
            await socket.send_json({"connectionCount": 1})
        await socket.send_json(device.greeting(sent))
        pending: asyncio.Task[Message] | None = None
        try:
            while True:
                while heard < len(device.broadcasts):
                    heard += 1
                    message = device.broadcasts[heard - 1]
                    await socket.send_text(
                        message if isinstance(message, str) else json.dumps(message)
                    )
                while sent < device.position:
                    sent += 1
                    await socket.send_json(device.frames[sent])
                now = asyncio.get_running_loop().time()
                if not answered and now >= patience_ends:
                    device.dropped += 1
                    await socket.close(code=1001)
                    return
                if (
                    device.heartbeat_seconds is not None
                    and answered
                    and now >= next_heartbeat
                ):
                    await socket.send_json({"ModeCode": "heart_beat"})
                    answered = False
                    next_heartbeat = now + device.heartbeat_seconds
                    patience_ends = now + device.heartbeat_patience_seconds
                if pending is None:
                    pending = asyncio.create_task(socket.receive())
                ready, _ = await asyncio.wait((pending,), timeout=0.05)
                if not ready:
                    continue
                message = pending.result()
                pending = None
                if message["type"] == "websocket.disconnect":
                    return
                text = message.get("text")
                if text == "ok":
                    answered = True
                    device.heartbeats_answered += 1
                    continue
                if text is None or (path := device.take(text)) is None:
                    continue
                if device.drops_hurried_starts and await _left_at_once(socket):
                    return
                job = asyncio.create_task(device.begin(path))
                prints.add(job)
                job.add_done_callback(prints.discard)
                if path.startswith(_ROOT_THAT_CLOSES):
                    await socket.close(code=1000)
                    return
        finally:
            if pending is not None:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)

    return app, device


def printing_device() -> FastAPI:
    return create_app()[0]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9999)
    parser.add_argument("--trace", choices=CREALITY_TRACES, default="finish")
    parser.add_argument("--file", action="append", help="printer path it can start")
    parser.add_argument("--cfs", action="store_true", help="connect a CFS")
    parser.add_argument("--history", action="store_true", help="keep three past prints")
    parser.add_argument("--heartbeat", type=float, help="seconds between heartbeats")
    args = parser.parse_args()
    app, device = create_app(args.trace)
    device.files = args.file
    device.cfs = args.cfs
    device.heartbeat_seconds = args.heartbeat
    if args.history:
        device.load_history()
    uvicorn.run(app, host=args.host, port=args.port, ws="wsproto")


if __name__ == "__main__":
    main()
