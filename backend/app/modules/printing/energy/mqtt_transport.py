"""One bounded MQTT 3.1.1 subscription over verified, LAN-pinned TLS."""

import asyncio
import ssl
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

import httpx
from printstash_core.networking.url_safety import UnsafeUrlError, resolve_http_target
from pydantic import SecretStr

from .providers import EnergyError, ErrorCode
from .transport import EnergyEndpoint

_SETUP_SECONDS = 3.0
_OBSERVATION_SECONDS = 3.0
_MAX_PACKET_BODY = 32_768
_MAX_MESSAGES = 8
_MAX_CREDENTIAL_BYTES = 1024
_SUBSCRIBE_ID = b"\x00\x01"


@dataclass(frozen=True, slots=True)
class MqttCredentials:
    username: SecretStr
    password: SecretStr

    def __post_init__(self) -> None:
        for secret in (self.username, self.password):
            value = secret.get_secret_value()
            if not 0 < len(value) <= _MAX_CREDENTIAL_BYTES:
                raise EnergyError(ErrorCode.INVALID_CREDENTIAL)
            try:
                encoded_size = len(value.encode("utf-8"))
            except UnicodeError:
                raise EnergyError(ErrorCode.INVALID_CREDENTIAL) from None
            if encoded_size > _MAX_CREDENTIAL_BYTES:
                raise EnergyError(ErrorCode.INVALID_CREDENTIAL)
        if "\x00" in self.username.get_secret_value():
            raise EnergyError(ErrorCode.INVALID_CREDENTIAL)


@dataclass(frozen=True, slots=True)
class TelemetryMessage:
    payload: bytes
    received_at: datetime


async def read_telemetry(
    endpoint: EnergyEndpoint, topic: bytes, credentials: MqttCredentials
) -> tuple[TelemetryMessage, ...]:
    if not endpoint.base_url.startswith("https://"):
        raise EnergyError(ErrorCode.UNSAFE_TARGET)
    writer: asyncio.StreamWriter | None = None
    try:
        async with asyncio.timeout(_SETUP_SECONDS):
            target = await resolve_http_target(
                endpoint.base_url, ip_validator=endpoint._allows_address
            )
            reader, writer = await asyncio.open_connection(
                target.ip,
                target.port,
                ssl=_tls_context(endpoint),
                server_hostname=target.host,
                limit=_MAX_PACKET_BODY,
            )
            writer.write(_connect_packet(credentials))
            await writer.drain()
            await _accept_connection(reader)

        return await _read_subscription(reader, writer, topic)
    except UnsafeUrlError as exc:
        code = (
            ErrorCode.DNS_FAILURE
            if exc.reason == "url_dns_resolution_failed"
            else ErrorCode.UNSAFE_TARGET
        )
        raise EnergyError(code) from None
    except TimeoutError:
        raise EnergyError(ErrorCode.TIMEOUT) from None
    except OSError, asyncio.IncompleteReadError:
        raise EnergyError(ErrorCode.TRANSPORT_FAILURE) from None
    finally:
        if writer is not None:
            # There is no session or publish to flush. Abort also bounds teardown
            # when the peer withholds TLS close_notify or the caller cancels.
            writer.transport.abort()


def _tls_context(endpoint: EnergyEndpoint) -> ssl.SSLContext:
    try:
        context = httpx.create_ssl_context(verify=True, trust_env=False)
        if endpoint.ca_pem is not None:
            context.load_verify_locations(cadata=endpoint.ca_pem)
    except OSError, ValueError:
        raise EnergyError(ErrorCode.TLS_CONFIGURATION) from None
    return context


def _connect_packet(credentials: MqttCredentials) -> bytes:
    # MQTT 3.1.1, clean session, username/password, no Will, 10 s keepalive.
    variable_header = b"\x00\x04MQTT\x04\xc2\x00\x0a"
    client_id = b"ps" + uuid4().hex[:21].encode("ascii")
    payload = (
        _field(client_id)
        + _field(credentials.username.get_secret_value().encode("utf-8"))
        + _field(credentials.password.get_secret_value().encode("utf-8"))
    )
    return _packet(0x10, variable_header + payload)


def _field(value: bytes) -> bytes:
    return len(value).to_bytes(2, "big") + value


def _packet(header: int, body: bytes) -> bytes:
    prefix = bytearray((header,))
    remaining = len(body)
    while remaining >= 128:
        remaining, digit = divmod(remaining, 128)
        prefix.append(digit | 128)
    prefix.append(remaining)
    return bytes(prefix) + body


async def _read_packet(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    header = (await reader.readexactly(1))[0]
    size = 0
    for shift in range(0, 28, 7):
        digit = (await reader.readexactly(1))[0]
        size |= (digit & 127) << shift
        if not digit & 128:
            if shift and digit == 0:
                raise EnergyError(ErrorCode.INVALID_RESPONSE)
            if size > _MAX_PACKET_BODY:
                raise EnergyError(ErrorCode.RESPONSE_TOO_LARGE)
            return header, await reader.readexactly(size)
    raise EnergyError(ErrorCode.INVALID_RESPONSE)


async def _accept_connection(reader: asyncio.StreamReader) -> None:
    header, body = await _read_packet(reader)
    # Clean Session forbids Session Present even on a successful connection.
    if header != 0x20 or len(body) != 2 or body[0] != 0:
        raise EnergyError(ErrorCode.INVALID_RESPONSE)
    match body[1]:
        case 0:
            return
        case 4 | 5:
            raise EnergyError(ErrorCode.AUTHENTICATION)
        case 1 | 2 | 3:
            raise EnergyError(ErrorCode.UPSTREAM_FAILURE)
        case _:
            raise EnergyError(ErrorCode.INVALID_RESPONSE)


async def _read_subscription(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, topic: bytes
) -> tuple[TelemetryMessage, ...]:
    messages: list[TelemetryMessage] = []
    subscribed = False
    window = asyncio.timeout(_OBSERVATION_SECONDS)
    try:
        async with window:
            writer.write(_packet(0x82, _SUBSCRIBE_ID + _field(topic) + b"\x00"))
            await writer.drain()
            while len(messages) < _MAX_MESSAGES:
                header, body = await _read_packet(reader)
                if header == 0x90 and not subscribed:
                    _accept_subscription(body)
                    subscribed = True
                elif header in (0x30, 0x31):
                    # A broker may send PUBLISH before SUBACK. Only release the
                    # batch if SUBACK also grants this exact QoS 0 subscription.
                    messages.append(_read_publish(body, topic))
                else:
                    raise EnergyError(ErrorCode.INVALID_RESPONSE)
    except TimeoutError:
        if not (window.expired() and subscribed and messages):
            raise
    if not subscribed:
        raise EnergyError(ErrorCode.INVALID_RESPONSE)
    return tuple(messages)


def _accept_subscription(body: bytes) -> None:
    if body == _SUBSCRIBE_ID + b"\x80":
        raise EnergyError(ErrorCode.UPSTREAM_FAILURE)
    if body != _SUBSCRIBE_ID + b"\x00":
        raise EnergyError(ErrorCode.INVALID_RESPONSE)


def _read_publish(body: bytes, topic: bytes) -> TelemetryMessage:
    prefix = _field(topic)
    if not body.startswith(prefix):
        raise EnergyError(ErrorCode.INVALID_RESPONSE)
    return TelemetryMessage(body[len(prefix) :], datetime.now(UTC))
