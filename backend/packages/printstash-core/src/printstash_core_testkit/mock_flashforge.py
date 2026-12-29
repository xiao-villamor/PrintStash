"""An HTTP-only Flashforge LAN device with a replaceable /detail reading.

``start_answer`` lets it take uploads and starts: it can print the file, refuse
the start, or accept it with success and do nothing, as some firmware does.
``/control`` answers every job command with success, and the state follows in
later readings. ``cancelled_state`` is where a cancelled print ends: a Creator 5
Pro stays at ``cancel``, and other firmware is described as returning to ``ready``.
"""

import argparse
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

import uvicorn
from fastapi import FastAPI, Request
from starlette.datastructures import UploadFile

from .flashforge_traces import FLASHFORGE_TRACES


class StartAnswer(StrEnum):
    PRINTS = "prints"
    IGNORES = "ignores"
    REFUSES = "refuses"


_JOB_STATES = {
    "pause": ("pausing", "pause"),
    "continue": ("printing",),
    "cancel": ("canceling",),
}
_ACTIVE = frozenset({"heating", "printing", "pausing", "pause", "canceling"})


def _printing() -> dict[str, object]:
    return {
        "status": "printing",
        "printFileName": "cube.3mf",
        "printProgress": 0.25,
        "printDuration": 120,
        "estimatedTime": 60.5,
        "printLayer": 10,
        "targetPrintLayer": 40,
        "platTemp": 59.5,
        "platTargetTemp": 60,
        "rightTemp": 218.5,
        "rightTargetTemp": 220,
        "coolingFanSpeed": 50,
    }


@dataclass
class FlashForgeDevice:
    serial: str = "TEST-5M"
    check_code: str = field(default="test-code", repr=False)
    detail: dict[str, object] = field(default_factory=_printing)
    requests: int = 0
    upcoming: list[dict[str, object]] = field(default_factory=list)
    start_answer: StartAnswer | None = None
    files: dict[str, bytes] = field(default_factory=dict)
    starts: list[str] = field(default_factory=list)
    cancelled_state: Literal["cancel", "ready"] = "cancel"
    _next_states: list[str] = field(default_factory=list)

    def advance(self) -> bool:
        if not self.upcoming:
            return False
        self.detail = self.upcoming.pop(0)
        return True

    def start(self, name: str) -> int:
        """The code of the reply to one start; zero accepts it."""
        self.starts.append(name)
        if self.detail["status"] in _ACTIVE:
            return 2
        if self.start_answer is StartAnswer.REFUSES or name not in self.files:
            return 3
        if self.start_answer is StartAnswer.PRINTS:
            self.detail = {"status": "heating", "printFileName": name}
        return 0

    def control(self, action: str) -> None:
        self._next_states = list(_JOB_STATES[action])
        if action == "cancel":
            self._next_states.append(self.cancelled_state)

    def read(self) -> dict[str, object]:
        if self._next_states:
            self.detail["status"] = self._next_states.pop(0)
        return self.detail.copy()


def create_app(trace: str = "5m") -> tuple[FastAPI, FlashForgeDevice]:
    app = FastAPI()
    device = FlashForgeDevice()
    if trace != "5m":
        device.detail, *device.upcoming = deepcopy(FLASHFORGE_TRACES[trace])

    def _paired(credentials: Mapping[str, object]) -> bool:
        return (
            credentials.get("serialNumber") == device.serial
            and credentials.get("checkCode") == device.check_code
        )

    @app.get("/health")
    async def health() -> dict[str, object]:
        return {"trace": trace, "requests": device.requests}

    @app.post("/emulator/advance")
    async def advance() -> dict[str, bool]:
        return {"advanced": device.advance()}

    @app.post("/emulator/state")
    async def state(
        status: Literal["ready", "printing", "paused", "completed", "cancel"],
    ) -> dict[str, str]:
        device.detail["status"] = "pause" if status == "paused" else status
        return {"status": status}

    @app.post("/detail")
    async def detail(request: Request) -> dict[str, object]:
        device.requests += 1
        if await request.json() != {
            "serialNumber": device.serial,
            "checkCode": device.check_code,
        }:
            return {"code": 1, "message": "Access code is different"}
        return {"code": 0, "message": "Success", "detail": device.read()}

    @app.post("/uploadGcode")
    async def upload(request: Request) -> dict[str, int]:
        if not _paired(request.headers) or device.start_answer is None:
            return {"code": 1}
        async with request.form() as form:
            file = form["gcodeFile"]
            if not isinstance(file, UploadFile) or file.filename is None:
                return {"code": 2}
            content = await file.read()
        if request.headers.get("fileSize") != str(len(content)):
            return {"code": 2}
        device.files[file.filename] = content
        if request.headers.get("printNow") != "false":
            return {"code": device.start(file.filename)}
        return {"code": 0}

    @app.post("/printGcode")
    async def start(request: Request) -> dict[str, int]:
        body = await request.json()
        if not _paired(body) or device.start_answer is None:
            return {"code": 1}
        return {"code": device.start(body["fileName"])}

    @app.post("/control")
    async def control(request: Request) -> dict[str, int]:
        body = await request.json()
        if not _paired(body):
            return {"code": 1}
        if body["payload"]["cmd"] == "jobCtl_cmd":
            device.control(body["payload"]["args"]["action"])
        return {"code": 0}

    return app, device


def printing_device() -> FastAPI:
    return create_app()[0]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8898)
    parser.add_argument("--trace", choices=["5m", *FLASHFORGE_TRACES], default="5m")
    parser.add_argument("--start", type=StartAnswer, choices=list(StartAnswer))
    args = parser.parse_args()
    app, device = create_app(args.trace)
    device.start_answer = args.start
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
