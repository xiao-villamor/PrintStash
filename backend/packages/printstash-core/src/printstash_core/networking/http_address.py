"""Validation of an operator-entered HTTP address before a request uses it."""

from __future__ import annotations

import httpx

_MAX_PORT = 65535


def require_http_address(url: str) -> None:
    """Raise ``httpx.InvalidURL`` when no request can be addressed to ``url``.

    ``httpx`` rejects a non-numeric port itself. A port past the TCP range and a
    malformed international host name would otherwise escape from the network
    layer as errors that no transport handler expects.
    """
    try:
        address = httpx.URL(url)
        port = address.port if address.host else None
    except UnicodeError as exc:
        raise httpx.InvalidURL("Invalid host name") from exc
    if port is not None and port > _MAX_PORT:
        raise httpx.InvalidURL("Port out of range")
