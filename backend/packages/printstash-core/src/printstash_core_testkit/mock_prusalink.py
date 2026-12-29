# pyright: basic
"""A mock PrusaLink v1 service for client contract tests.

Two programs answer to this name, and ``storage_path`` chooses between them.
``/usb`` is the one inside Prusa's Buddy firmware (MINI, MK3.5, MK3.9, MK4, XL,
CORE One). ``/local`` is the one on a Raspberry Pi beside an MK2.5 or MK3. The
differences that matter to a client are kept: file names, folders, login prompts,
refusals, and how long a result stays. ``docs/provider-support.md`` names the
sources.

Two credential modes are exercised: **digest** (401 challenge, real nonce
validation) and **``X-Api-Key``**.

Run standalone::

    python -m tests.e2e.fakes.mock_prusalink --port 8080 --auth-mode api_key --api-key secret
"""

from __future__ import annotations

import argparse
import hashlib
import re
import secrets
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from .print_sim import PrintSim

RESULT_SECONDS = 11.0
_BUDDY_ROOT = "/usb"
_PRINTABLE = (".gcode", ".gco", ".g", ".bgcode", ".bgc")
_PI_FOLDER = "PrusaLink gcodes"
_STATES = {
    "printing": "PRINTING",
    "paused": "PAUSED",
    "complete": "FINISHED",
    "cancelled": "STOPPED",
    "error": "ERROR",
    "standby": "IDLE",
}


class PrusaPrint(PrintSim):
    """A print with the job counter both programs keep in the printer's EEPROM."""

    job_id = 0

    def start(self, filename: str) -> None:
        super().start(filename)
        self.job_id += 1


def _md5(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()  # noqa: S324 - RFC 2617 requires MD5


def _parse_digest_header(value: str) -> dict[str, str]:
    parts: dict[str, str] = {}
    for chunk in value[len("Digest ") :].split(","):
        if "=" not in chunk:
            continue
        key, _, raw = chunk.strip().partition("=")
        parts[key.strip()] = raw.strip().strip('"')
    return parts


def _short_name(name: str, taken: set[str]) -> str:
    """The 8.3 name a FAT drive gives a file or folder beside ``taken``."""
    stem, dot, suffix = name.rpartition(".")
    if not dot:
        stem, suffix = name, ""
    plain = re.sub(r"[^A-Z0-9_~-]", "", stem.upper())
    ending = f".{suffix.upper()[:3]}" if suffix else ""
    if len(plain) <= 8 and plain == stem.upper() and len(suffix) <= 3:
        return plain + ending
    return next(
        short
        for number in range(1, 10)
        if (short := f"{plain[:6]}~{number}{ending}") not in taken
    )


@dataclass
class _Drive:
    """What the storage holds, by the long path each file was stored under."""

    short_names: bool
    sizes: dict[str, int] = field(default_factory=dict)
    _short: dict[str, str] = field(default_factory=dict)
    modified: int = field(default_factory=lambda: int(time.time()))

    def store(self, path: str, size: int) -> None:
        self.sizes[path] = size
        parts = PurePosixPath(path).parts
        for depth in range(1, len(parts) + 1):
            entry = "/".join(parts[:depth])
            if entry not in self._short:
                folder = "/".join(parts[: depth - 1])
                taken = {
                    short
                    for known, short in self._short.items()
                    if known.rpartition("/")[0] == folder
                }
                self._short[entry] = _short_name(parts[depth - 1], taken)

    def remove(self, path: str) -> None:
        del self.sizes[path]
        del self._short[path]

    def name(self, path: str) -> str:
        """What the program itself calls the last part of ``path``."""
        return self._short[path] if self.short_names else path.rpartition("/")[2]

    def path(self, path: str) -> str:
        parts = PurePosixPath(path).parts
        return "/".join(
            self.name("/".join(parts[:depth])) for depth in range(1, len(parts) + 1)
        )

    def find(self, asked: str) -> str | None:
        """The stored path behind a long, short or mixed one."""
        found = ""
        for part in PurePosixPath(asked).parts:
            step = next(
                (
                    entry
                    for entry in self._short
                    if entry.rpartition("/")[0] == found
                    and part in (entry.rpartition("/")[2], self.name(entry))
                ),
                None,
            )
            if step is None:
                return None
            found = step
        return found

    def children(self, folder: str) -> list[str]:
        present = {
            "/".join(PurePosixPath(path).parts[:depth])
            for path in self.sizes
            for depth in range(1, len(PurePosixPath(path).parts) + 1)
        }
        return sorted(entry for entry in present if entry.rpartition("/")[0] == folder)


def create_app(
    *,
    total_mm: float = 1200.0,
    total_seconds: float = 600.0,
    print_seconds: float = 5.0,
    auth_mode: str = "api_key",
    api_key: Optional[str] = None,
    username: Optional[str] = None,
    password: Optional[str] = None,
    storage_path: str = "/local",
    file_metadata: dict[str, object] | None = None,
    stored: Sequence[str] = (),
) -> tuple[FastAPI, PrusaPrint]:
    """Build the service and the print it simulates.

    ``stored`` names more files already on the storage, with their folders.
    A Raspberry Pi shows FINISHED or STOPPED for ``RESULT_SECONDS`` before IDLE. Buddy
    firmware shows them until somebody dismisses them.
    """
    storage_name = storage_path.strip("/")
    if not storage_name or "/" in storage_name:
        raise ValueError("storage_path must name one absolute storage root")
    storage_root = f"/{storage_name}"
    buddy = storage_root == _BUDDY_ROOT
    if buddy and file_metadata is not None:
        raise ValueError("Buddy firmware reports no slicer metadata with a job")
    sim = PrusaPrint(
        total_mm=total_mm, total_seconds=total_seconds, print_seconds=print_seconds
    )
    drive = _Drive(short_names=buddy)
    for path in ("existing.gcode", "demo.gcode", *stored):
        drive.store(path, 42)
    realm = "Printer API" if buddy else "Administrator"
    nonce = secrets.token_hex(8)
    challenge = f'Digest realm="{realm}", nonce="{nonce}"' + (
        ", stale=false" if buddy else ', qop="auth", algorithm=MD5'
    )
    result_since: list[float] = []
    app = FastAPI()
    app.state.needs_attention = False

    def _settle() -> None:
        """Latch a completed print, and let a Raspberry Pi forget an old result."""
        sim.progress()
        if buddy or sim.state not in ("complete", "cancelled"):
            result_since.clear()
        elif not result_since:
            result_since.append(time.monotonic())
        elif time.monotonic() - result_since[0] >= RESULT_SECONDS:
            result_since.clear()
            sim.state = "standby"

    def _printer_state() -> str:
        return "ATTENTION" if app.state.needs_attention else _STATES[sim.state]

    def _job_state() -> str:
        """Buddy firmware calls a job that needs attention paused."""
        if buddy and app.state.needs_attention:
            return "PAUSED"
        return _printer_state()

    def _refused_login(offered: str) -> HTTPException:
        return HTTPException(
            status_code=401,
            headers={"WWW-Authenticate": offered},
            detail="Unauthorized",
        )

    def _check_auth(request: Request) -> None:
        if auth_mode == "api_key":
            if api_key and request.headers.get("x-api-key") != api_key:
                if not buddy:
                    raise HTTPException(status_code=403, detail="Bad X-Api-Key.")
                raise _refused_login(f'ApiKey realm="{realm}"')
            return
        authorization = request.headers.get("authorization", "")
        if not authorization.startswith("Digest "):
            raise _refused_login(challenge)
        parts = _parse_digest_header(authorization)
        ha1 = _md5(f"{username}:{realm}:{password}")
        ha2 = _md5(f"{request.method}:{parts.get('uri', request.url.path)}")
        qop = (
            ""
            if buddy
            else f"{parts.get('nc', '')}:{parts.get('cnonce', '')}:{parts.get('qop')}:"
        )
        if (
            parts.get("nonce") != nonce
            or parts.get("username") != username
            or parts.get("response") != _md5(f"{ha1}:{nonce}:{qop}{ha2}")
        ):
            raise _refused_login(challenge)

    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):  # type: ignore[no-untyped-def]
        try:
            _check_auth(request)
        except HTTPException as exc:
            return JSONResponse(
                {"title": f"{exc.status_code}: {exc.detail}", "message": exc.detail},
                status_code=exc.status_code,
                headers=exc.headers,
            )
        return await call_next(request)

    def _progress() -> dict[str, Any]:
        elapsed = sim.elapsed()
        return {
            "id": sim.job_id,
            "progress": round(sim.progress() * 100, 2),
            "time_printing": round(elapsed),
            "time_remaining": max(0, round(sim.total_seconds - elapsed)),
        }

    def _entry(path: str) -> dict[str, Any]:
        """One line of a folder listing. It says nothing about a folder's content."""
        name = drive.name(path)
        folder = path not in drive.sizes
        body: dict[str, Any] = {
            "name": name,
            "display_name": path.rpartition("/")[2],
            "type": "FOLDER" if folder else "PRINT_FILE",
            "ro" if buddy else "read_only": False,
            "m_timestamp": drive.modified,
        }
        if not buddy:
            body["size"] = 0 if folder else drive.sizes[path]
        if not folder:
            body["refs"] = {"download": f"{storage_root}/{drive.path(path)}"}
        return body

    @app.get("/api/v1/status")
    async def status() -> dict:
        _settle()
        active = sim.is_active()
        printer: dict[str, Any] = {
            "state": _printer_state(),
            "temp_bed": 60.0 if active else 25.0,
            "target_bed": 60.0 if active else 0.0,
            "temp_nozzle": 210.0 if active else 25.0,
            "target_nozzle": 210.0 if active else 0.0,
            "axis_z": 20.6,
            "speed": 100,
            "flow": 95,
            "fan_hotend": 4500,
            "fan_print": 5600 if active else 0,
        }
        if sim.state != "printing":
            printer |= {"axis_x": 170.0, "axis_y": 170.0}
        return {
            **({"job": _progress()} if active else {}),
            "storage": {
                "path": f"{storage_root}/",
                "name": storage_name,
                "read_only": False,
            },
            "printer": printer,
        }

    @app.get("/api/v1/info")
    async def info() -> dict:
        return {
            "name": "Mock PrusaLink",
            "hostname": "mock-prusalink",
            "nozzle_diameter": 0.4,
        }

    @app.get("/api/v1/storage")
    async def storage() -> dict:
        return {
            "storage_list": [
                {
                    "path": f"{storage_root}/",
                    "name": storage_name,
                    "type": "USB" if buddy else "LOCAL",
                    "available": True,
                    "read_only": False,
                }
            ]
        }

    @app.get("/api/v1/job")
    async def job() -> Any:
        _settle()
        if not sim.is_active():
            return Response(status_code=204)
        path = PurePosixPath(sim.filename)
        known = drive.find(sim.filename)
        name = drive.path(known) if known else sim.filename
        file: dict[str, Any] = {
            "name": PurePosixPath(name).name,
            "display_name": path.name,
            "path": str(PurePosixPath(storage_root, name).parent)
            if buddy
            else f"/{_PI_FOLDER}/{sim.filename}",
            "size": drive.sizes[known] if known else 42,
            "m_timestamp": drive.modified,
        }
        if file_metadata is not None:
            file["meta"] = file_metadata
        return {**_progress(), "state": _job_state(), "file": file}

    def _require_storage(storage: str) -> None:
        if storage != storage_name:
            # Buddy firmware rejects paths outside /usb as forbidden. This is
            # distinct from authentication, which middleware checks first.
            raise HTTPException(status_code=403, detail="storage forbidden")

    def _require_file(storage: str, path: str) -> str:
        _require_storage(storage)
        found = drive.find(path)
        if found is None or found not in drive.sizes:
            raise HTTPException(status_code=404, detail="Not Found")
        return found

    def _printing(path: str) -> bool:
        return sim.is_active() and sim.filename == path

    @app.get("/api/v1/files/{storage}/{path:path}")
    async def file_info(storage: str, path: str) -> dict:
        _require_storage(storage)
        found = drive.find(path)
        if found is None:
            raise HTTPException(status_code=404, detail="Not Found")
        if found in drive.sizes:
            return {**_entry(found), "size": drive.sizes[found]}
        shown = found.rpartition("/")[2] or storage_name
        return {
            "name": drive.name(found) if found else storage_name,
            "display_name": shown,
            "type": "FOLDER",
            "ro" if buddy else "read_only": False,
            "m_timestamp": drive.modified,
            "children": [_entry(child) for child in drive.children(found)],
        }

    @app.put("/api/v1/files/{storage}/{path:path}")
    async def upload(storage: str, path: str, request: Request) -> Response:
        _require_storage(storage)
        body = await request.body()
        if not path.lower().endswith(_PRINTABLE):
            raise HTTPException(status_code=415, detail="Not a GCODE")
        found = drive.find(path)
        if found is not None and (
            _printing(found) or request.headers.get("overwrite") != "?1"
        ):
            raise HTTPException(status_code=409, detail="File is busy or exists")
        drive.store(found or path, len(body))
        return JSONResponse(
            {**_entry(found or path), "size": len(body)}, status_code=201
        )

    @app.delete("/api/v1/files/{storage}/{path:path}")
    async def delete_file(storage: str, path: str) -> Response:
        found = _require_file(storage, path)
        if _printing(found):
            raise HTTPException(status_code=409, detail="File is busy")
        drive.remove(found)
        return Response(status_code=204)

    @app.post("/api/v1/files/{storage}/{path:path}")
    async def start_print(storage: str, path: str) -> Response:
        found = _require_file(storage, path)
        if sim.is_active() or sim.state == "error" or app.state.needs_attention:
            raise HTTPException(status_code=409, detail="Conflict")
        sim.start(found)
        return Response(status_code=204)

    def _require_job(job_id: int, *states: str) -> None:
        _settle()
        if job_id != sim.job_id:
            raise HTTPException(status_code=404, detail="Not the current job")
        if sim.state not in states:
            raise HTTPException(status_code=409, detail="Conflict")

    @app.put("/api/v1/job/{job_id}/pause")
    async def pause(job_id: int) -> Response:
        _require_job(job_id, "printing")
        sim.pause()
        return Response(status_code=204)

    @app.put("/api/v1/job/{job_id}/resume")
    async def resume(job_id: int) -> Response:
        _require_job(job_id, "paused")
        if app.state.needs_attention:
            raise HTTPException(status_code=409, detail="Conflict")
        sim.resume()
        return Response(status_code=204)

    @app.delete("/api/v1/job/{job_id}")
    async def cancel(job_id: int) -> Response:
        _require_job(job_id, "printing", "paused")
        sim.cancel()
        return Response(status_code=204)

    return app, sim


def main() -> None:
    parser = argparse.ArgumentParser(description="Mock PrusaLink service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--total-mm", type=float, default=1200.0)
    parser.add_argument("--total-seconds", type=float, default=600.0)
    parser.add_argument("--print-seconds", type=float, default=5.0)
    parser.add_argument("--auth-mode", choices=["api_key", "digest"], default="api_key")
    parser.add_argument("--api-key", default="secret")
    parser.add_argument("--username", default="maker")
    parser.add_argument("--password", default="secret")
    parser.add_argument("--storage-path", choices=["/local", "/usb"], default="/local")
    args = parser.parse_args()

    import uvicorn

    app, _ = create_app(
        total_mm=args.total_mm,
        total_seconds=args.total_seconds,
        print_seconds=args.print_seconds,
        auth_mode=args.auth_mode,
        api_key=args.api_key,
        username=args.username,
        password=args.password,
        storage_path=args.storage_path,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
