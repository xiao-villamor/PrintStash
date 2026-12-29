"""Stock Creality WebSocket emulator with deterministic, step-by-step replay.

Without a file listing it accepts no command. ``files`` lets it answer a listing
request and a start, ``cfs`` connects a filament station, and
``heartbeat_seconds`` closes a connection whose last heartbeat got no answer.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import dataclass, field

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from .printer_traces import CREALITY_TRACES


@dataclass
class CrealityDevice:
    frames: list[dict[str, object]]
    position: int = 0
    commands: int = 0
    connections: int = 0
    files: list[str] | None = None
    cfs: bool = False
    heartbeat_seconds: float | None = None
    heartbeats_answered: int = 0
    dropped: int = 0
    starts: list[str] = field(default_factory=list)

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

    def answer(self, message: str) -> dict[str, object] | None:
        """The reply to one command, or None for a command it does not take."""
        if self.files is None:
            return None
        params = json.loads(message)["params"]
        if params.get("reqGcodeFile"):
            return {"retGcodeFileInfo2": [{"path": path} for path in self.files]}
        path = str(params.get("opGcodeFile", "")).removeprefix("printprt:")
        if path not in self.files:
            return None
        self.starts.append(path)
        self.frames = [
            *self.frames[: self.position + 1],
            {"state": 1, "printFileName": path, "printId": "900"},
        ]
        self.position += 1
        return {"opGcodeFile": "ok"}


def create_app(trace: str = "finish") -> tuple[FastAPI, CrealityDevice]:
    app = FastAPI()
    device = CrealityDevice(CREALITY_TRACES[trace])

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
        sent = device.position
        answered = True
        next_heartbeat = asyncio.get_running_loop().time()
        try:
            if trace == "hi":
                await socket.send_json({"connectionCount": 1})
            await socket.send_json(device.greeting(sent))
            while True:
                while sent < device.position:
                    sent += 1
                    await socket.send_json(device.frames[sent])
                now = asyncio.get_running_loop().time()
                if device.heartbeat_seconds is not None and now >= next_heartbeat:
                    if not answered:
                        device.dropped += 1
                        await socket.close(code=1001)
                        return
                    await socket.send_json({"ModeCode": "heart_beat"})
                    answered = False
                    next_heartbeat = now + device.heartbeat_seconds
                try:
                    async with asyncio.timeout(0.05):
                        message = await socket.receive()
                except TimeoutError:
                    continue
                if message["type"] == "websocket.disconnect":
                    return
                text = message.get("text")
                if text == "ok":
                    answered = True
                    device.heartbeats_answered += 1
                    continue
                if text and (reply := device.answer(text)) is not None:
                    await socket.send_json(reply)
                    continue
                device.commands += 1
                await socket.close(code=1008)
                return
        except WebSocketDisconnect:
            return

    return app, device


def printing_device() -> FastAPI:
    return create_app()[0]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9999)
    parser.add_argument("--trace", choices=CREALITY_TRACES, default="finish")
    parser.add_argument("--file", action="append", help="printer path it can start")
    parser.add_argument("--cfs", action="store_true")
    parser.add_argument("--heartbeat", type=float, help="seconds between heartbeats")
    args = parser.parse_args()
    app, device = create_app(args.trace)
    device.files = args.file
    device.cfs = args.cfs
    device.heartbeat_seconds = args.heartbeat
    uvicorn.run(app, host=args.host, port=args.port, ws="wsproto")


if __name__ == "__main__":
    main()
