"""A disposable, stateful gateway speaking the public Connect Unix protocol."""

import asyncio
import hashlib
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

FINGERPRINT = "a" * 64
GENERATION = "b" * 64


def approval(printer: str) -> dict[str, str]:
    return {"fingerprint": FINGERPRINT, "generation": GENERATION, "printer": printer}


class Gateway:
    def __init__(self) -> None:
        self.state = "online"
        self.prefix = ""
        self.generation = GENERATION
        self.fail_start = False
        self.fail_resolution = False
        self.calls: list[dict[str, Any]] = []
        self.files: dict[str, bytes] = {}
        self.before_publish: Callable[[], None] | None = None

    @property
    def starts(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if call["op"] == "start"]

    async def serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        async def send(data):
            writer.write(json.dumps(data).encode() + b"\n")
            await writer.drain()

        async def ok(**data):
            await send({"ok": True, "data": data})

        try:
            line = await reader.readline()
            if not line:
                return
            request = json.loads(line)
            self.calls.append(request)
            op = request["op"]
            if op == "site":
                printers = [
                    {
                        "name": self.prefix + key.title(),
                        "id": key,
                        "generation": self.generation,
                        "provider": provider,
                        "upload": key != "monitor",
                        "start": key in {"moon", "bambu"},
                    }
                    for key, provider in (
                        ("moon", "moonraker"),
                        ("bambu", "bambu_lan"),
                        ("monitor", "moonraker"),
                        ("upload", "moonraker"),
                    )
                ]
                await ok(
                    state=self.state,
                    fingerprint=FINGERPRINT if self.state != "unpaired" else None,
                    printers=printers if self.state == "online" else [],
                )
            elif op == "invite":
                self.state = "pending"
                await ok(invitation="single-use-secret")
            elif request.get("fingerprint") != FINGERPRINT:
                await send({"ok": False, "error": "connect_stale"})
            elif op in {"approve", "revoke"}:
                self.state = "online" if op == "approve" else "revoked"
                await ok()
            elif self.state != "online" or request.get("generation") != self.generation:
                await send({"ok": False, "error": "connect_denied"})
            elif op == "status":
                await ok(
                    print_stats={"state": "standby"}, virtual_sdcard={"progress": 0.0}
                )
            elif op == "upload":
                await ok(offset=0)
                data = await reader.readexactly(request["size"])
                if self.before_publish:
                    self.before_publish()
                await ok(staged=True)
                line = await reader.readline()
                if (
                    line
                    and json.loads(line) == {"op": "publish"}
                    and hashlib.sha256(data).hexdigest() == request["sha256"]
                ):
                    self.files[request["name"]] = data
                    await ok()
            elif op == "start" and not self.fail_start:
                await ok()
            elif op == "resolve":
                if self.fail_resolution:
                    await send({"ok": False, "error": "connect_busy"})
                else:
                    await ok()
        finally:
            writer.close()


async def _main(socket: Path) -> None:
    """Expose the same disposable lab to browser tests."""
    gateway = Gateway()
    gateway.state = "unpaired"
    gateway.prefix = f"{socket.stem} "
    server = await asyncio.start_unix_server(gateway.serve, socket)
    socket.chmod(0o600)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(_main(Path(sys.argv[1])))
