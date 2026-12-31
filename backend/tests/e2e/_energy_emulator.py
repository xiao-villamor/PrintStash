"""Loopback Home Assistant state API and child entry point for the real vault."""

import sys
from datetime import UTC, datetime
from ipaddress import ip_address
from threading import Lock
from unittest.mock import patch

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

ENTITY = "sensor.printer_energy"


class HomeAssistant:
    def __init__(self, token: str) -> None:
        self._lock = Lock()
        self._token = token
        self._value = "10.000"
        self._reported_at: datetime | None = None
        self._statuses: list[int] = []
        self.app = Starlette(
            routes=[
                Route("/api/states", self._read),
                Route("/api/states/{entity_id}", self._read),
            ]
        )

    def publish(self, value: str) -> datetime:
        with self._lock:
            self._value = value
            self._reported_at = datetime.now(UTC)
            return self._reported_at

    def rotate(self, token: str) -> None:
        with self._lock:
            self._token = token

    @property
    def statuses(self) -> tuple[int, ...]:
        with self._lock:
            return tuple(self._statuses)

    async def _read(self, request: Request) -> JSONResponse:
        with self._lock:
            if request.headers.get("authorization") != f"Bearer {self._token}":
                self._statuses.append(401)
                return JSONResponse({"message": "Unauthorized"}, status_code=401)
            entity = request.path_params.get("entity_id")
            if entity is not None and entity != ENTITY:
                self._statuses.append(404)
                return JSONResponse({"message": "Unknown entity"}, status_code=404)
            self._statuses.append(200)
            stamp = (self._reported_at or datetime.now(UTC)).isoformat()
            state = {
                "entity_id": ENTITY,
                "state": self._value,
                "attributes": {
                    "device_class": "energy",
                    "state_class": "total_increasing",
                    "unit_of_measurement": "kWh",
                },
                "last_updated": stamp,
                "last_reported": stamp,
            }
            return JSONResponse(state if entity else [state])


def main(fd: int) -> None:
    from app.core.config import ensure_dirs
    from app.db.migrate import run_migrations
    from app.modules.printing.energy import transport

    ensure_dirs()
    run_migrations()
    # Same locality exception as the energy contract fixture. The settings
    # allowlist, address pinning, HTTP requests and production JobEngine run as shipped.
    with patch.object(
        transport,
        "_is_remote_lan_address",
        new=lambda address: address == ip_address("127.0.0.1"),
    ):
        uvicorn.run("app.main:app", fd=fd, lifespan="on", log_level="warning")


if __name__ == "__main__":
    main(int(sys.argv[1]))
