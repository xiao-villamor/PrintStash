"""Loopback UltiMaker local v1 emulator. Run python -m printstash_core_testkit.mock_ultimaker.

The demo combines synthetic temperatures and identity with the printing numbers from
https://github.com/helloingob/Ultimaster/blob/231090a155db6502307087f02341c5ce033344f1/Ultimaster-API/src/test/resources/de/fhl/ultimaster/api/v1/response/print_job/PrintJobGetLive.json
Cleanup temperatures, timing and empty result come from
https://github.com/Ultimaker/Cura/issues/1110#issuecomment-332885291
The four completed jobs retain the durations of the public PrintJobs history in the
same Ultimaster fixtures. Names, times, IDs and all other outcomes are synthetic.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
from typing import Any, Literal, get_args
from uuid import UUID

import uvicorn
from fastapi import FastAPI, HTTPException, Query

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
]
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
        if device.status == "idle":
            return _printer("idle", (22, 0), [(25, 0), (26, 0)])
        if device.status == "wait_cleanup":
            return _printer("printing", (22.8, 0), [(27.7, 0), (27.6, 0)])
        return _printer("printing", (44.4, 60), [(22.8, 0), (210, 215)])

    @app.get("/api/v1/print_job")
    async def print_job() -> dict[str, Any]:
        device.requests += 1
        status = device.status
        if status == "idle":
            raise HTTPException(404)
        identity = {"uuid": _DEMO_ID, "name": "demo.gcode"}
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
    async def state(status: Scenario) -> dict[str, str]:
        device.status = status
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
