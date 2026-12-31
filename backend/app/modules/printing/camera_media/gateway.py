"""Lifetime of stream registrations in the dedicated go2rtc instance."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import httpx
from anyio import move_on_after

from app.modules.printing.camera_media.network import CameraUnavailable


@dataclass
class _Registration:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0
    ready: bool = False


class GatewayStreams:
    def __init__(self) -> None:
        self._active: dict[tuple[str, str], _Registration] = {}

    @asynccontextmanager
    async def acquire(
        self,
        client: httpx.AsyncClient,
        root: str,
        gateway_address: str,
        streams: dict[str, str],
    ) -> AsyncIterator[None]:
        key = (gateway_address, next(iter(streams)))
        entry = self._active.setdefault(key, _Registration())
        entry.users += 1
        api = f"{root}/api/streams"
        try:
            async with entry.lock:
                if not entry.ready:
                    for name, source in streams.items():
                        # PATCH changes only the running registry. PUT also writes config.
                        async with client.stream(
                            "PATCH", api, params={"name": name, "src": source}
                        ) as response:
                            if response.status_code != 200:
                                raise CameraUnavailable(
                                    "camera_gateway_registration_failed"
                                )
                    entry.ready = True
            yield
        finally:
            entry.users -= 1
            if entry.users == 0:
                try:
                    async with entry.lock:
                        if entry.users == 0:
                            entry.ready = False
                            # DELETE removes the in-memory registration even with
                            # configuration persistence disabled, when it returns
                            # an error for the skipped config write.
                            with move_on_after(0.5, shield=True):
                                for name in reversed(streams):
                                    try:
                                        async with client.stream(
                                            "DELETE", api, params={"src": name}
                                        ):
                                            pass
                                    except httpx.HTTPError:
                                        pass
                finally:
                    if entry.users == 0:
                        self._active.pop(key, None)
