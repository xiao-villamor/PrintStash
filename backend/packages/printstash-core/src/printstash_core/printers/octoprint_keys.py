"""Get an API key from OctoPrint's Application Keys plugin.

Somebody asks for a key, the owner presses Allow in OctoPrint, and whoever holds the
request's token collects it. OctoPrint drops a request nobody asks about for five seconds.
See https://docs.octoprint.org/en/dev/bundledplugins/appkeys.html.

Token and key are secrets: they stay out of errors, and the requests bypass HTTPX's own
client, which logs every URL. Only the address given is contacted. Redirects and the
addresses OctoPrint's answers carry are ignored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum, auto

import httpx

from ..networking.http_address import require_http_address
from .dialing import http_transport
from .discovery.models import json_object
from .octoprint import OctoPrintError

_SECONDS = 5.0
_MAX_BODY = 16 * 1024
_TOKEN = re.compile(r"[A-Za-z0-9_-]{8,255}")


@dataclass(frozen=True)
class KeyGranted:
    api_key: str = field(repr=False)


class KeyWithheld(Enum):
    PENDING = auto()
    # Denied and forgotten requests get the same answer.
    CLOSED = auto()


async def _exchange(
    base_url: str, method: str, path: str, body: dict[str, str] | None = None
) -> tuple[int, dict[str, object]]:
    try:
        require_http_address(base_url)
        request = httpx.Request(
            method,
            f"{base_url.rstrip('/')}/plugin/appkeys/{path}",
            headers={"Accept": "application/json", "Accept-Encoding": "identity"},
            json=body,
            extensions={"timeout": httpx.Timeout(_SECONDS).as_dict()},
        )
        async with http_transport(trust_env=False) as transport:
            response = await transport.handle_async_request(request)
            try:
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content += chunk
                    if len(content) > _MAX_BODY:
                        raise _invalid()
            finally:
                await response.aclose()
    except httpx.TimeoutException:
        raise OctoPrintError("octoprint_timeout", code="provider_timeout") from None
    except httpx.HTTPError, httpx.InvalidURL:
        raise OctoPrintError("octoprint_unreachable") from None
    return response.status_code, json_object(bytes(content)) or {}


def _invalid() -> OctoPrintError:
    return OctoPrintError(
        "octoprint_invalid_response", code="provider_invalid_response"
    )


def _secret(value: object) -> str:
    if not isinstance(value, str) or _TOKEN.fullmatch(value) is None:
        raise _invalid()
    return value


async def grants_keys(base_url: str) -> bool:
    """Whether an OctoPrint at ``base_url`` can be asked for a key."""
    try:
        status, _ = await _exchange(base_url, "GET", "probe")
    except OctoPrintError:
        return False
    return status == 204


async def request_key(base_url: str, app: str) -> str:
    """Ask for a key and return the token that collects it."""
    status, answer = await _exchange(base_url, "POST", "request", {"app": app})
    if status != 201:
        raise _invalid()
    return _secret(answer.get("app_token"))


async def collect_key(base_url: str, app_token: str) -> KeyGranted | KeyWithheld:
    status, answer = await _exchange(base_url, "GET", f"request/{_secret(app_token)}")
    match status:
        case 200:
            return KeyGranted(_secret(answer.get("api_key")))
        case 202:
            return KeyWithheld.PENDING
        case 404:
            return KeyWithheld.CLOSED
        case _:
            raise _invalid()
