"""An HTTP-only Flashforge LAN device with a replaceable /detail reading."""

import argparse
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Literal

import uvicorn
from fastapi import FastAPI, Request

from .flashforge_traces import FLASHFORGE_TRACES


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

    def advance(self) -> bool:
        if not self.upcoming:
            return False
        self.detail = self.upcoming.pop(0)
        return True


def create_app(trace: str = "5m") -> tuple[FastAPI, FlashForgeDevice]:
    app = FastAPI()
    device = FlashForgeDevice()
    if trace != "5m":
        device.detail, *device.upcoming = deepcopy(FLASHFORGE_TRACES[trace])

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
        device.detail["status"] = status
        return {"status": status}

    @app.post("/detail")
    async def detail(request: Request) -> dict[str, object]:
        device.requests += 1
        if await request.json() != {
            "serialNumber": device.serial,
            "checkCode": device.check_code,
        }:
            return {"code": 1, "message": "Access code is different"}
        return {"code": 0, "message": "Success", "detail": device.detail.copy()}

    return app, device


def printing_device() -> FastAPI:
    return create_app()[0]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8898)
    parser.add_argument("--trace", choices=["5m", *FLASHFORGE_TRACES], default="5m")
    args = parser.parse_args()
    uvicorn.run(create_app(args.trace)[0], host=args.host, port=args.port)


if __name__ == "__main__":
    main()
