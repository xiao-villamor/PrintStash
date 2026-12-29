"""Whether a print had ended when Klipper restarted under it.

``SAVE_CONFIG``, ``RESTART`` and ``FIRMWARE_RESTART`` stop Klipper before it can
say ``complete``, and Moonraker then records the job as ``klippy_disconnect``,
like a restart in the middle of a print. Only the file tells them apart:
``virtual_sdcard.file_position`` is where the running line begins, so what
follows it was never printed. Progress alone proves nothing, because slicers
write their settings behind the last command.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any

import httpx

from ..networking.http_address import require_http_address

_LONGEST_REST = 1024 * 1024
_READ_TIMEOUT = 5.0
_MOVE = re.compile(r"(?:N\d+\s*)?G[0-35](?!\d)", re.IGNORECASE)
_PRINTS_NOTHING = re.compile(
    r"(?:M\d.*|SAVE_CONFIG|RESTART|FIRMWARE_RESTART)?", re.IGNORECASE
)


@dataclass(frozen=True)
class RestOfFile:
    """The part of a printed file from the line Klipper was running."""

    filename: str
    position: int
    size: int

    async def read(self, response: httpx.Response) -> str | None:
        """This part of the file, or None if the answer is anything else.

        A printer can send more than it announced, so no more is read than fits.
        """
        if (
            response.status_code != HTTPStatus.PARTIAL_CONTENT
            or response.headers.get("content-range")
            != f"bytes {self.position}-{self.size - 1}/{self.size}"
            or "content-encoding" in response.headers
        ):
            return None
        length = self.size - self.position
        content = bytearray()
        async for block in response.aiter_bytes():
            content += block
            if len(content) > length:
                return None
        return content.decode("utf-8", "replace") if len(content) == length else None


class PrintedFileTracker:
    """Follows how far Klipper got in the file, from every status delta."""

    def __init__(self) -> None:
        self._fields: dict[str, object] = {}

    def observe(self, status: Mapping[str, Any]) -> None:
        for name in ("print_stats", "virtual_sdcard"):
            fields = status.get(name)
            if isinstance(fields, Mapping):
                self._fields.update(fields)

    def rest(self) -> RestOfFile | None:
        """What a running print has left, or None when Klipper did not say."""
        filename = self._fields.get("filename")
        position = self._fields.get("file_position")
        size = self._fields.get("file_size")
        if (
            self._fields.get("state") != "printing"
            or not isinstance(filename, str)
            or not filename
            or type(position) is not int
            or type(size) is not int
            or not 0 < position <= size
        ):
            return None
        return RestOfFile(filename, position, size)


def prints_nothing(rest: str) -> bool:
    """Whether a file has no more to print from its running line on.

    The running line may be a macro of any name, which is how most files end. A
    macro behind it could still print, so it proves nothing.
    """
    running, *later = [line.split(";", 1)[0].strip() for line in rest.splitlines()]
    return _MOVE.match(running) is None and all(
        _PRINTS_NOTHING.fullmatch(line) for line in later
    )


async def had_printed_out(
    rest: RestOfFile, http: httpx.AsyncClient, url: str, headers: Mapping[str, str]
) -> bool:
    """Whether the file at ``url`` proves that its print had ended."""
    if rest.position == rest.size:
        return True
    if rest.size - rest.position > _LONGEST_REST:
        return False
    wanted = {
        **headers,
        "Accept-Encoding": "identity",
        "Range": f"bytes={rest.position}-{rest.size - 1}",
    }
    try:
        require_http_address(url)
        async with asyncio.timeout(_READ_TIMEOUT):
            async with http.stream("GET", url, headers=wanted) as response:
                left = await rest.read(response)
    except httpx.HTTPError, httpx.InvalidURL, TimeoutError:
        return False
    return left is not None and prints_nothing(left)
