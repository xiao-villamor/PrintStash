"""Stock Creality WebSocket emulator with deterministic, step-by-step replay."""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from .printer_traces import CREALITY_TRACES


@dataclass
class CrealityDevice:
    frames: list[dict[str, object]]
    position: int = 0
    commands: int = 0
    connections: int = 0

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
        return report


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
        try:
            if trace == "hi":
                await socket.send_json({"connectionCount": 1})
            await socket.send_json(device.greeting(sent))
            while True:
                while sent < device.position:
                    sent += 1
                    await socket.send_json(device.frames[sent])
                try:
                    async with asyncio.timeout(0.05):
                        message = await socket.receive()
                except TimeoutError:
                    continue
                if message["type"] == "websocket.disconnect":
                    return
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
    args = parser.parse_args()
    uvicorn.run(create_app(args.trace)[0], host=args.host, port=args.port, ws="wsproto")


if __name__ == "__main__":
    main()
