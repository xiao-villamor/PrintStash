"""Bounded GETs to explicitly admitted LAN origins with DNS pinning."""

import asyncio
import errno
import json
import re
import socket
import ssl
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from ipaddress import (
    IPv4Address,
    IPv4Network,
    IPv6Address,
    IPv6Network,
    ip_address,
    ip_network,
)
from math import ceil
from urllib.parse import urlsplit
from urllib.request import parse_http_list

import httpx
from printstash_core.networking.url_safety import (
    UnsafeUrlError,
    normalize_http_url,
    resolve_http_target,
)

from .providers import EnergyError, ErrorCode

_LAN_NETWORKS = tuple(
    ip_network(net)
    for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)
_METADATA_ADDRESS = ip_address("fd00:ec2::254")
_HOST = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*"
)
_REQUEST_TIMEOUT = 3.0
_PASS_TIMEOUT = 10.0


def _is_remote_lan_address(address: IPv4Address | IPv6Address) -> bool:
    if isinstance(address, IPv6Address) and (
        address.ipv4_mapped is not None or address.scope_id is not None
    ):
        return False
    if address == _METADATA_ADDRESS or not any(address in net for net in _LAN_NETWORKS):
        return False

    # Wildcard listeners can expose infrastructure on any local interface.
    # An ephemeral bind checks locality without connecting to the address.
    family = socket.AF_INET if address.version == 4 else socket.AF_INET6
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((str(address), 0))
        except OSError as exc:
            return exc.errno in {errno.EADDRNOTAVAIL, errno.ENODEV}
    return False


@dataclass(frozen=True, slots=True)
class EnergyEndpoint:
    base_url: str = field(repr=False)
    allowed_networks: tuple[IPv4Network | IPv6Network, ...]
    allow_http: bool = False
    ca_pem: str | None = field(default=None, repr=False)
    denied_networks: tuple[IPv4Network | IPv6Network, ...] = ()

    def __post_init__(self) -> None:
        raw = self.base_url
        if (
            len(raw) > 512
            or any(not 33 <= ord(char) <= 126 for char in raw)
            or any(mark in raw for mark in ("\\", "%", "@", "?", "#"))
            or not self.allowed_networks
        ):
            raise EnergyError(ErrorCode.UNSAFE_TARGET)
        try:
            origin = normalize_http_url(raw)
            parts = urlsplit(origin)
            host = parts.hostname or ""
            try:
                ip_address(host)
                valid_host = True
            except ValueError:
                valid_host = len(host) <= 253 and _HOST.fullmatch(host) is not None
            if (
                not valid_host
                or parts.path != "/"
                or parts.port == 0
                or (parts.scheme == "http" and not self.allow_http)
            ):
                raise UnsafeUrlError("invalid_energy_origin")
            origin = str(httpx.URL(origin)).removesuffix("/")
        except UnsafeUrlError, ValueError, httpx.InvalidURL:
            raise EnergyError(ErrorCode.UNSAFE_TARGET) from None
        object.__setattr__(self, "base_url", origin)

    def _allows_address(self, raw: str) -> bool:
        address = ip_address(raw)
        return (
            any(address in net for net in self.allowed_networks)
            and not any(address in net for net in self.denied_networks)
            and _is_remote_lan_address(address)
        )


@asynccontextmanager
async def energy_session(endpoint: EnergyEndpoint) -> AsyncGenerator["EnergySession"]:
    """Resolve anew for each pass and keep the chosen peer through the pass."""
    try:
        async with asyncio.timeout(_PASS_TIMEOUT):
            async with asyncio.timeout(_REQUEST_TIMEOUT):
                target = await resolve_http_target(
                    endpoint.base_url, ip_validator=endpoint._allows_address
                )
            origin = httpx.URL(target.url)
            # Dial the validated numeric IP while preserving HTTP authority
            # and the original hostname for TLS SNI and verification.
            pinned = origin.copy_with(host=target.ip)
            try:
                verify = httpx.create_ssl_context(verify=True, trust_env=False)
                if endpoint.ca_pem is not None:
                    verify.load_verify_locations(cadata=endpoint.ca_pem)
            except ssl.SSLError, ValueError:
                raise EnergyError(ErrorCode.TLS_CONFIGURATION) from None
            async with httpx.AsyncClient(
                verify=verify,
                timeout=_REQUEST_TIMEOUT,
                follow_redirects=False,
                event_hooks={"response": [_prepare_response]},
                trust_env=False,
                headers={
                    "Host": origin.netloc.decode("ascii"),
                    "Accept-Encoding": "identity",
                },
            ) as client:
                yield EnergySession(client, pinned, target.host)
    except UnsafeUrlError as exc:
        code = (
            ErrorCode.DNS_FAILURE
            if exc.reason == "url_dns_resolution_failed"
            else ErrorCode.UNSAFE_TARGET
        )
        raise EnergyError(code) from None
    except TimeoutError, httpx.TimeoutException:
        raise EnergyError(ErrorCode.TIMEOUT) from None
    except httpx.HTTPError, OSError:
        raise EnergyError(ErrorCode.TRANSPORT_FAILURE) from None


@dataclass(slots=True)
class EnergySession:
    _client: httpx.AsyncClient
    _pinned: httpx.URL
    _server_name: str

    async def get_json(
        self,
        path: str,
        *,
        max_bytes: int = 32_768,
        bearer_token: str | None = None,
        digest_password: str | None = None,
    ) -> object:
        headers = {"Authorization": f"Bearer {bearer_token}"} if bearer_token else {}
        auth = (
            httpx.DigestAuth("admin", digest_password)
            if digest_password is not None
            else None
        )
        try:
            async with (
                asyncio.timeout(_REQUEST_TIMEOUT),
                self._client.stream(
                    "GET",
                    self._pinned.copy_with(raw_path=path.encode("ascii")),
                    headers=headers,
                    auth=auth,
                    extensions={
                        "sni_hostname": self._server_name,
                        "energy_digest": auth is not None,
                    },
                ) as response,
            ):
                return await _read_json(response, max_bytes)
        except KeyError, NotImplementedError, ValueError:
            # Malformed Digest challenges can fail inside HTTPX's auth flow.
            raise EnergyError(ErrorCode.INVALID_RESPONSE) from None


async def _prepare_response(response: httpx.Response) -> None:
    if 300 <= response.status_code < 400:
        # Refuse before HTTPX interprets the upstream Location header.
        raise EnergyError(ErrorCode.REDIRECT)
    if response.status_code != 401 or not response.request.extensions["energy_digest"]:
        return
    challenge = next(
        (
            value
            for value in response.headers.get_list("WWW-Authenticate")
            if value.lower().startswith("digest ")
        ),
        "",
    )
    if len(challenge) > 2048:
        raise EnergyError(ErrorCode.AUTHENTICATION)
    fields = {}
    for directive in parse_http_list(challenge[7:]):
        key, separator, value = directive.strip().partition("=")
        if not separator or not value or key in fields:
            raise EnergyError(ErrorCode.AUTHENTICATION)
        fields[key] = value.strip('"')
    if (
        fields.get("algorithm", "").upper() != "SHA-256"
        or fields.get("qop") != "auth"
        or not fields.get("realm")
        or not fields.get("nonce")
    ):
        raise EnergyError(ErrorCode.AUTHENTICATION)
    if isinstance(response.stream, httpx.AsyncByteStream):
        # HTTPX otherwise buffers the entire 401 body before Digest retries.
        await response.stream.aclose()
        response.stream = httpx.ByteStream(b"")


async def _read_json(response: httpx.Response, max_bytes: int) -> object:
    status = response.status_code
    if status in (401, 403):
        raise EnergyError(ErrorCode.AUTHENTICATION)
    if status == 404:
        raise EnergyError(ErrorCode.NOT_FOUND)
    if status in (429, 503):
        code = ErrorCode.RATE_LIMITED if status == 429 else ErrorCode.UPSTREAM_FAILURE
        raise EnergyError(
            code,
            retry_after_seconds=_retry_after(response.headers.get("Retry-After", "")),
        )
    if status != 200:
        raise EnergyError(ErrorCode.UPSTREAM_FAILURE)
    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
        raise EnergyError(ErrorCode.INVALID_RESPONSE)
    size = response.headers.get("Content-Length")
    if size is not None and (len(size) > 12 or int(size) > max_bytes):
        raise EnergyError(ErrorCode.RESPONSE_TOO_LARGE)

    body = bytearray()
    async for chunk in response.aiter_raw():
        if len(body) + len(chunk) > max_bytes:
            raise EnergyError(ErrorCode.RESPONSE_TOO_LARGE)
        body.extend(chunk)
    try:
        return json.loads(body, parse_float=Decimal)
    except ValueError, RecursionError, InvalidOperation:
        raise EnergyError(ErrorCode.INVALID_RESPONSE) from None


def _retry_after(value: str) -> int | None:
    if not value or len(value) > 64:
        return None
    if re.fullmatch(r"[0-9]+", value):
        return min(int(value), 300)
    try:
        deadline = parsedate_to_datetime(value)
    except ValueError, OverflowError:
        return None
    if deadline.tzinfo is None:
        return None
    return max(0, min(300, ceil((deadline - datetime.now(UTC)).total_seconds())))
