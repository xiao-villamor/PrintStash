"""Pinned LAN transport for camera sources and the operator's gateway."""

import errno
import ipaddress
import json
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import lru_cache

import httpx
from printstash_core.networking.url_safety import (
    PinnedTarget,
    UnsafeUrlError,
    pinned_transport,
    resolve_http_target,
)
from printstash_core.printers.dialing import dial_host_async

from app.db.models.cameras import CameraHttpAuth

DIRECT_CAMERA_TIMEOUT = 5
GATEWAY_CAMERA_TIMEOUT = 12


class CameraUnavailable(Exception):
    """External camera failure whose upstream details must stay private."""


@lru_cache(maxsize=16)
def allowed_networks(
    value: str,
) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    return tuple(
        ipaddress.ip_network(part.strip()) for part in value.split(",") if part.strip()
    )


def allows_camera_ip(raw: str, networks: str) -> bool:
    address = ipaddress.ip_address(raw)
    if isinstance(address, ipaddress.IPv6Address) and (
        address.ipv4_mapped is not None or address.scope_id is not None
    ):
        return False
    if (
        address.is_unspecified
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address in ipaddress.ip_network("100.100.100.200/32")
        or address in ipaddress.ip_network("fd00:ec2::254/128")
        or not any(address in network for network in allowed_networks(networks))
    ):
        return False

    # A wildcard listener includes every interface, not just hostname answers.
    # An ephemeral bind can identify local addresses without connecting to them.
    family = socket.AF_INET if address.version == 4 else socket.AF_INET6
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((str(address), 0))
        except OSError as exc:
            return exc.errno in {errno.EADDRNOTAVAIL, errno.ENODEV}
    return False


async def camera_target(url: str, networks: str) -> PinnedTarget:
    try:
        if not allowed_networks(networks):
            raise CameraUnavailable("camera_sources_disabled")
        return await resolve_http_target(
            url,
            ip_validator=lambda address: allows_camera_ip(address, networks),
            dial=dial_host_async,
        )
    except UnsafeUrlError, ValueError, OSError:
        raise CameraUnavailable("camera_unsafe_target") from None


async def gateway_target(url: str) -> PinnedTarget:
    """Pin the operator's go2rtc gateway without the camera address policy.

    ``VAULT_CAMERA_GATEWAY_URL`` is deployment configuration, like the database
    or storage endpoints, never user input. The all-in-one image runs its
    bundled gateway on loopback, which the camera policy rightly refuses for a
    source. Every media source the gateway is asked to open is still pinned
    against ``VAULT_CAMERA_ALLOWED_NETWORKS`` before registration.
    """
    try:
        return await resolve_http_target(url, ip_validator=lambda _: True)
    except UnsafeUrlError, ValueError, OSError:
        raise CameraUnavailable("camera_unsafe_target") from None


async def _discard_auth_challenge_body(response: httpx.Response) -> None:
    # Digest needs the challenge headers. HTTPX otherwise buffers the entire
    # intermediate 401 response before retrying an authenticated request.
    if response.status_code == 401 and isinstance(
        response.stream, httpx.AsyncByteStream
    ):
        await response.stream.aclose()
        response.stream = httpx.ByteStream(b"")


@asynccontextmanager
async def camera_client(
    target: PinnedTarget, *, timeout: float = DIRECT_CAMERA_TIMEOUT
) -> AsyncIterator[httpx.AsyncClient]:
    # Secrets may be present even in path components. Event hooks and logs
    # never receive upstream requests from the camera module.
    async with httpx.AsyncClient(
        transport=pinned_transport(target),
        follow_redirects=False,
        trust_env=False,
        timeout=timeout,
        headers={"Accept-Encoding": "identity"},
        event_hooks={"response": [_discard_auth_challenge_body]},
    ) as client:
        yield client


def http_auth(credential: str | None) -> httpx.Auth | None:
    if credential is None:
        return None
    mode, username, password = json.loads(credential)
    if CameraHttpAuth(mode) == CameraHttpAuth.BASIC:
        return httpx.BasicAuth(username, password)
    return httpx.DigestAuth(username, password)


async def bounded_body(response: httpx.Response, max_bytes: int) -> bytes:
    if (
        response.status_code != 200
        or response.headers.get("content-encoding", "identity") != "identity"
    ):
        raise CameraUnavailable("camera_bad_response")

    data = bytearray()
    async for chunk in response.aiter_raw():
        if len(data) + len(chunk) > max_bytes:
            raise CameraUnavailable("camera_frame_too_large")
        data.extend(chunk)
    return bytes(data)
