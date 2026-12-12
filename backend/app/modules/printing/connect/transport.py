"""One bounded request per local gateway connection. No printer addresses here."""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from printstash_core.printers import ProviderError

from app.core.config import settings
from app.db.models.types import DISPATCH_OUTCOME_UNKNOWN

SITE_PATTERN = r"[A-Za-z0-9_-]{1,64}"
MAX_LINE = 1 << 20
MAX_UPLOAD = 4 << 30
MAX_SITES = 128
# A remote endpoint may only supply one of the agreed error codes. Its text,
# the request payload and local filesystem details stay out of user errors.
_FAILURES = frozenset(
    {
        "connect_offline",
        "connect_unavailable",
        "connect_busy",
        "connect_denied",
        "connect_invalid",
        "connect_conflict",
        "connect_stale",
        "connect_storage",
        "connect_printer_unavailable",
        "printer_not_ready",
        DISPATCH_OUTCOME_UNKNOWN,
    }
)


def failure(code: str) -> ProviderError:
    return ProviderError(code, code=code)


def _directory() -> Path:
    root = Path(settings.connect_dir)
    if (
        not root.is_absolute()
        or root.resolve() != root
        or not root.is_dir()
        or root.stat().st_mode & 0o077
        or root.stat().st_uid != os.geteuid()
    ):
        raise failure("connect_disabled")
    return root


def discover() -> list[str]:
    try:
        sites = []
        for candidate in _directory().glob("*.sock"):
            if (
                re.fullmatch(SITE_PATTERN, candidate.stem)
                and not candidate.is_symlink()
                and candidate.is_socket()
            ):
                sites.append(candidate.stem)
                if len(sites) > MAX_SITES:
                    raise failure("connect_invalid")
        return sorted(sites)
    except OSError:
        raise failure("connect_unavailable") from None


@asynccontextmanager
async def _open(
    site: str,
) -> AsyncIterator[tuple[asyncio.StreamReader, asyncio.StreamWriter]]:
    if not re.fullmatch(SITE_PATTERN, site):
        raise failure("connect_invalid")
    try:
        path = _directory() / f"{site}.sock"
        if path.is_symlink() or not path.is_socket():
            raise failure("connect_offline")
        async with asyncio.timeout(3):
            reader, writer = await asyncio.open_unix_connection(path, limit=MAX_LINE)
    except OSError:
        raise failure("connect_offline") from None
    try:
        yield reader, writer
    finally:
        writer.close()


async def _send(writer: asyncio.StreamWriter, body: dict[str, Any]) -> None:
    data = json.dumps(body, separators=(",", ":"), allow_nan=False).encode() + b"\n"
    if len(data) > MAX_LINE:
        raise failure("connect_invalid")
    writer.write(data)
    await writer.drain()


async def _reply(reader: asyncio.StreamReader) -> dict[str, Any]:
    line = await reader.readline()
    if not line:
        raise ConnectionError
    if len(line) > MAX_LINE or not line.endswith(b"\n"):
        raise ValueError
    result = json.loads(line)
    if not isinstance(result, dict):
        raise ValueError
    if (
        result.get("ok") is False
        and isinstance(result.get("error"), str)
        and result["error"] in _FAILURES
    ):
        raise failure(result["error"])
    if result.get("ok") is not True or not isinstance(result.get("data"), dict):
        raise ValueError
    return result["data"]


async def call(site: str, op: str, **fields: Any) -> dict[str, Any]:
    async with _open(site) as (reader, writer):
        try:
            async with asyncio.timeout(145 if op == "start" else 15):
                await _send(writer, {"op": op, **fields})
                return await _reply(reader)
        except (OSError, ValueError, RecursionError) as exc:
            # Even a malformed reply can follow an accepted physical start.
            if op == "start":
                raise failure(DISPATCH_OUTCOME_UNKNOWN) from None
            code = (
                "connect_offline"
                if isinstance(exc, OSError)
                else "connect_invalid_response"
            )
            raise failure(code) from None


async def publish(
    site: str,
    manifest: dict[str, Any],
    path: Path,
    before_publish: Callable[[], Awaitable[None]],
) -> None:
    """Only immutable staging may resume. Never replay a publish after a lost reply."""
    size = manifest["size"]
    if not 0 < size <= MAX_UPLOAD:
        raise failure("connect_storage")
    for attempt in range(3):
        staged = False
        try:
            async with _open(site) as (reader, writer):
                async with asyncio.timeout(30):
                    await _send(writer, {"op": "upload", **manifest})
                    offset = (await _reply(reader)).get("offset")
                if type(offset) is not int or not 0 <= offset <= size:
                    raise failure("connect_invalid_response")
                with path.open("rb") as stream:
                    stream.seek(offset)
                    while offset < size:
                        async with asyncio.timeout(30):
                            chunk = await asyncio.to_thread(
                                stream.read, min(96 * 1024, size - offset)
                            )
                            if not chunk:
                                raise failure("connect_storage")
                            writer.write(chunk)
                            await writer.drain()
                            offset += len(chunk)
                async with asyncio.timeout(145):
                    if (await _reply(reader)).get("staged") is not True:
                        raise failure("connect_invalid_response")
                staged = True
                await before_publish()
                async with asyncio.timeout(145):
                    await _send(writer, {"op": "publish"})
                    await _reply(reader)
                return
        except RecursionError, ValueError:
            raise failure("connect_invalid_response") from None
        except (ProviderError, OSError) as exc:
            if isinstance(exc, ProviderError) and exc.code != "connect_offline":
                raise
            if staged or attempt == 2:
                raise failure("connect_offline") from None
            await asyncio.sleep(2**attempt)
