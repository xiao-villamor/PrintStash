"""Tasmota reads against bounded synthetic MQTT streams and DNS answers."""

import asyncio
import json
import socket
import ssl
from datetime import UTC, datetime, timedelta, timezone
from ipaddress import ip_network

import pytest
import pytest_asyncio
from pydantic import SecretStr

from app.modules.printing.energy import (
    CounterCycle,
    CounterOrigin,
    CounterProfile,
    EnergyEndpoint,
    EnergyError,
    ErrorCode,
    ReadingQuality,
    SourceUnit,
    mqtt_transport,
)
from app.modules.printing.energy.tasmota import TasmotaClient, tasmota_topic

pytestmark = pytest.mark.asyncio

_DEVICE = "printer_1"
_TOPIC = b"tele/printer_1/SENSOR"
_LAN_IP = "10.207.42.81"
_USERNAME = "example-reader"
_PASSWORD = "example-password"
_CONNACK = b"\x20\x02\x00\x00"
_SUBACK = b"\x90\x03\x00\x01\x00"


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def _endpoint(
    origin: str = "https://meter.test:8883",
    *,
    allowed: str = "10.0.0.0/8",
    denied: str | None = None,
    ca_pem: str | None = None,
) -> EnergyEndpoint:
    return EnergyEndpoint(
        origin,
        (ip_network(allowed),),
        allow_http=origin.startswith("http:"),
        ca_pem=ca_pem,
        denied_networks=(ip_network(denied),) if denied else (),
    )


def _client(endpoint: EnergyEndpoint | None = None) -> TasmotaClient:
    return TasmotaClient(
        endpoint or _endpoint(),
        username=SecretStr(_USERNAME),
        password=SecretStr(_PASSWORD),
    )


def _length(size: int) -> bytes:
    if size < 128:
        return bytes((size,))
    return bytes(((size % 128) | 128,)) + _length(size // 128)


def _field(data: bytes) -> bytes:
    return len(data).to_bytes(2, "big") + data


def _publish(payload: bytes, *, topic: bytes = _TOPIC, flags: int = 0x30) -> bytes:
    body = _field(topic) + payload
    return bytes((flags,)) + _length(len(body)) + body


def _sample(
    instant: datetime | str | None,
    *,
    energy: object = None,
    retained: bool = False,
) -> bytes:
    payload = {
        "Time": instant.isoformat() if isinstance(instant, datetime) else instant,
        "ENERGY": {"Power": 0, "Total": 1.234567} if energy is None else energy,
    }
    return _publish(json.dumps(payload).encode(), flags=0x31 if retained else 0x30)


class _BrokerStream:
    """Respond only to CONNECT and SUBSCRIBE, with no socket or worker task."""

    def __init__(self) -> None:
        self.addresses: tuple[str, ...] = (_LAN_IP,)
        self.dns_calls: list[tuple[str, int]] = []
        self.dials: list[tuple[str, int, str, ssl.SSLContext]] = []
        self.frames: list[bytes] = []
        self.closed = False
        self.reader = asyncio.StreamReader()
        self.connected_reply = _CONNACK
        self.subscribed_reply = _SUBACK
        self.disconnect = False
        self.held = asyncio.Event()
        self.transport = self
        self.failure: OSError | None = None

    async def resolve(self, host: str, port: int, **_: object) -> list:
        self.dns_calls.append((host, port))
        return [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port))
            for ip in self.addresses
        ]

    async def open(
        self,
        host: str,
        port: int,
        *,
        ssl: ssl.SSLContext,
        server_hostname: str,
        **_: object,
    ) -> tuple[asyncio.StreamReader, "_BrokerStream"]:
        self.dials.append((host, port, server_hostname, ssl))
        if self.failure is not None:
            raise self.failure
        return self.reader, self

    def write(self, data: bytes) -> None:
        self.frames.append(data)
        match data[0]:
            case 0x10:
                self.reader.feed_data(self.connected_reply)
            case 0x82:
                self.reader.feed_data(self.subscribed_reply)
                self.held.set()
                if self.disconnect:
                    self.reader.feed_eof()
            case _:
                pytest.fail("Unexpected client MQTT frame")

    async def drain(self) -> None:
        pass

    def abort(self) -> None:
        self.closed = True


@pytest_asyncio.fixture
async def broker(monkeypatch: pytest.MonkeyPatch) -> _BrokerStream:
    stream = _BrokerStream()
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", stream.resolve)
    monkeypatch.setattr(asyncio, "open_connection", stream.open)
    monkeypatch.setattr(mqtt_transport, "_OBSERVATION_SECONDS", 0.01)
    return stream


class TestTasmota:
    async def test_reads_exact_topic_on_verified_pinned_tls(
        self, broker: _BrokerStream
    ) -> None:
        instant = _now()
        # MQTT can deliver telemetry for the subscription before its SUBACK.
        broker.subscribed_reply = _sample(instant) + _SUBACK

        total, power = await _client().read(_DEVICE)

        assert broker.dns_calls == [("meter.test", 8883)]
        [(ip, port, tls_name, tls)] = broker.dials
        assert (ip, port, tls_name) == (_LAN_IP, 8883, "meter.test")
        assert tls.check_hostname and tls.verify_mode == ssl.CERT_REQUIRED
        assert tls.minimum_version >= ssl.TLSVersion.TLSv1_2
        connect, subscribe = broker.frames
        assert connect[2:12] == b"\x00\x04MQTT\x04\xc2\x00\x0a"
        assert connect.endswith(_field(_USERNAME.encode()) + _field(_PASSWORD.encode()))
        assert subscribe == b"\x82\x1a\x00\x01" + _field(_TOPIC) + b"\x00"
        assert broker.closed
        assert (total.value, total.source.unit) == (1_234_567, SourceUnit.KILOWATT_HOUR)
        assert total.source.counter_profile == CounterProfile(
            CounterCycle.LIFETIME, CounterOrigin.MEASURED
        )
        assert (power.value, power.source.unit) == (0, SourceUnit.WATT)
        for reading in (total, power):
            assert reading.source.provider.value == "tasmota"
            assert reading.source.channel == tasmota_topic(_DEVICE) == _TOPIC.decode()
            assert reading.source_at == instant
            assert reading.quality == ReadingQuality.REPORTED
            assert reading.requested_at <= reading.received_at

    async def test_rejects_unsafe_origin(self, broker: _BrokerStream) -> None:
        with pytest.raises(EnergyError) as error:
            await _client(_endpoint("http://meter.test:8883")).read(_DEVICE)
        assert error.value.code == ErrorCode.UNSAFE_TARGET
        assert broker.dns_calls == broker.dials == []

    @pytest.mark.parametrize(
        ("other", "allowed", "denied"),
        [
            ("203.0.113.77", "0.0.0.0/0", None),
            ("10.215.1.1", "10.207.0.0/16", None),
            ("10.215.1.1", "10.0.0.0/8", "10.215.0.0/16"),
            ("127.0.0.1", "0.0.0.0/0", None),
        ],
        ids=["public", "outside-allowlist", "denylist", "loopback"],
    )
    async def test_rejects_dns_answers_outside_policy(
        self, broker: _BrokerStream, other: str, allowed: str, denied: str | None
    ) -> None:
        broker.addresses = (_LAN_IP, other)
        with pytest.raises(EnergyError) as error:
            await _client(_endpoint(allowed=allowed, denied=denied)).read(_DEVICE)
        assert error.value.code == ErrorCode.UNSAFE_TARGET
        assert broker.dials == []

    async def test_classifies_dns_failure(self, broker: _BrokerStream) -> None:
        broker.addresses = ()
        with pytest.raises(EnergyError) as error:
            await _client().read(_DEVICE)
        assert error.value.code == ErrorCode.DNS_FAILURE
        assert broker.dials == []

    @pytest.mark.parametrize(
        "device", ["", "a" * 65, "tele/x/SENSOR", "+", "#", "a\x00", "á"]
    )
    async def test_rejects_bad_topic_segment(
        self, broker: _BrokerStream, device: str
    ) -> None:
        with pytest.raises(EnergyError) as error:
            await _client().read(device)
        assert error.value.code == ErrorCode.INVALID_SELECTION
        assert broker.dns_calls == []

    async def test_rejects_nonpositive_max_age(self, broker: _BrokerStream) -> None:
        with pytest.raises(EnergyError) as error:
            await _client().read(_DEVICE, max_age=timedelta(0))
        assert error.value.code == ErrorCode.INVALID_SELECTION
        assert broker.dns_calls == []

    @pytest.mark.parametrize(
        ("username", "password"),
        [
            ("", _PASSWORD),
            ("x\x00hidden", _PASSWORD),
            (_USERNAME, "é" * 513),
            (_USERNAME, "\ud800"),
        ],
    )
    async def test_rejects_invalid_credentials(
        self, broker: _BrokerStream, username: str, password: str
    ) -> None:
        with pytest.raises(EnergyError) as error:
            TasmotaClient(
                _endpoint(), username=SecretStr(username), password=SecretStr(password)
            )
        assert str(error.value) == ErrorCode.INVALID_CREDENTIAL
        assert broker.dns_calls == []

    async def test_discards_stale_reports(self, broker: _BrokerStream) -> None:
        now = _now()
        old = now - timedelta(minutes=3)
        broker.subscribed_reply += (
            _sample(old, retained=True) + _sample(old) + _sample(now)
        )
        assert [reading.source_at for reading in await _client().read(_DEVICE)] == [
            now,
            now,
        ]

    async def test_reports_unavailable_when_all_reports_are_stale(
        self,
        broker: _BrokerStream,
    ) -> None:
        broker.subscribed_reply += _sample(_now() - timedelta(minutes=3), retained=True)
        with pytest.raises(EnergyError) as error:
            await _client().read(_DEVICE)
        assert error.value.code == ErrorCode.UNAVAILABLE

    async def test_deduplicates_by_device_instant(
        self, broker: _BrokerStream, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        now = _now()
        shifted = now.astimezone(timezone(timedelta(hours=-3)))
        earlier = now - timedelta(seconds=2)
        broker.subscribed_reply += (
            _sample(now, retained=True)
            + _sample(shifted, energy={"Power": 6})
            + _sample(earlier, energy={"Power": 7})
        )
        earlier_power, total, power = await _client().read(_DEVICE)
        assert earlier_power.source_at == earlier
        assert total.report_id == power.report_id
        assert power.value == 0

        replay = _BrokerStream()
        replay.subscribed_reply += _sample(shifted, energy={"Power": 9})
        monkeypatch.setattr(asyncio, "open_connection", replay.open)
        (replayed_power,) = await _client().read(_DEVICE)
        assert replayed_power.source_at == power.source_at
        assert replayed_power.report_id == power.report_id
        assert replayed_power.source == power.source
        assert replayed_power.value == 9_000

    @pytest.mark.parametrize(
        "instant", [None, "2026-12-11T12:00:00", "garbage", "2999-01-01T12:00:00+00:00"]
    )
    async def test_rejects_unreliable_time(
        self, broker: _BrokerStream, instant: str | None
    ) -> None:
        broker.subscribed_reply += _sample(instant, retained=True)
        with pytest.raises(EnergyError) as error:
            await _client().read(_DEVICE)
        assert error.value.code == ErrorCode.INVALID_TIMESTAMP

    @pytest.mark.parametrize(
        ("energy", "code"),
        [
            ({"Total": 1, "Power": True}, ErrorCode.INVALID_VALUE),
            ({"Total": "1.5"}, ErrorCode.INVALID_VALUE),
            ({"Power": -1}, ErrorCode.INVALID_VALUE),
            ({"Power": None}, ErrorCode.INVALID_VALUE),
            ({}, ErrorCode.INCOMPATIBLE_SENSOR),
            ([], ErrorCode.INCOMPATIBLE_SENSOR),
        ],
    )
    async def test_rejects_invalid_telemetry(
        self, broker: _BrokerStream, energy: object, code: ErrorCode
    ) -> None:
        broker.subscribed_reply += _sample(_now(), energy=energy)
        with pytest.raises(EnergyError) as error:
            await _client().read(_DEVICE)
        assert error.value.code == code

    @pytest.mark.parametrize(
        "payload", [b"\xff", b"[]", b'{"Time":1,"Time":2}', b'{"x":NaN}']
    )
    async def test_rejects_invalid_json(
        self, broker: _BrokerStream, payload: bytes
    ) -> None:
        broker.subscribed_reply += _publish(payload)
        with pytest.raises(EnergyError) as error:
            await _client().read(_DEVICE)
        assert error.value.code == ErrorCode.INVALID_RESPONSE

    async def test_keeps_valid_telemetry_after_unusable_report(
        self,
        broker: _BrokerStream,
    ) -> None:
        instant = _now()
        broker.subscribed_reply += _sample(None, retained=True) + _sample(
            instant.isoformat().replace("+00:00", "Z")
        )
        assert [reading.source_at for reading in await _client().read(_DEVICE)] == [
            instant,
            instant,
        ]

    @pytest.mark.parametrize(
        "wire",
        [
            _publish(b"secret", topic=b"tele/other/SENSOR"),
            _publish(b"secret", flags=0x32),
            b"\x30\x01\x00",
            b"\x30\x80\x00",
            b"\x30\x80\x80\x80\x80",
        ],
        ids=[
            "wrong-topic",
            "unsupported-qos",
            "truncated-topic",
            "overlong-length",
            "long-length",
        ],
    )
    async def test_refuses_unexpected_publish(
        self, broker: _BrokerStream, wire: bytes
    ) -> None:
        broker.subscribed_reply += wire
        with pytest.raises(EnergyError) as error:
            await _client().read(_DEVICE)
        assert error.value.code == ErrorCode.INVALID_RESPONSE

    async def test_surfaces_disconnect_after_observation(
        self, broker: _BrokerStream
    ) -> None:
        broker.subscribed_reply += _sample(_now())
        broker.disconnect = True
        with pytest.raises(EnergyError) as error:
            await _client().read(_DEVICE)
        assert error.value.code == ErrorCode.TRANSPORT_FAILURE
        assert broker.closed

    async def test_limits_publish_count(self, broker: _BrokerStream) -> None:
        now = _now()
        broker.subscribed_reply += b"".join(
            _sample(now - timedelta(seconds=i), energy={"Power": i}) for i in range(9)
        )
        readings = await _client().read(_DEVICE)
        assert [reading.value for reading in readings] == list(range(7_000, -1, -1_000))
        assert broker.closed

    async def test_refuses_oversized_packet_before_body(
        self, broker: _BrokerStream
    ) -> None:
        broker.subscribed_reply += b"\x30" + _length(32_769)
        with pytest.raises(EnergyError) as error:
            await _client().read(_DEVICE)
        assert error.value.code == ErrorCode.RESPONSE_TOO_LARGE

    async def test_accepts_packet_at_size_limit(self, broker: _BrokerStream) -> None:
        payload = json.dumps(
            {"Time": _now().isoformat(), "ENERGY": {"Total": 0.1}}
        ).encode()
        broker.subscribed_reply += _publish(payload.ljust(32_768 - len(_field(_TOPIC))))
        (total,) = await _client().read(_DEVICE)
        assert (total.value, total.source.unit) == (100_000, SourceUnit.KILOWATT_HOUR)

    @pytest.mark.parametrize(
        "read_reply", [b"", _SUBACK], ids=["no-suback", "no-message"]
    )
    async def test_bounds_read_time(
        self, broker: _BrokerStream, read_reply: bytes
    ) -> None:
        broker.subscribed_reply = read_reply
        with pytest.raises(EnergyError) as error:
            await asyncio.wait_for(_client().read(_DEVICE), timeout=1)
        assert error.value.code == ErrorCode.TIMEOUT
        assert broker.closed

    async def test_bounds_setup_time(
        self, broker: _BrokerStream, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        broker.connected_reply = b""
        monkeypatch.setattr(mqtt_transport, "_SETUP_SECONDS", 0.01)
        with pytest.raises(EnergyError) as error:
            await asyncio.wait_for(_client().read(_DEVICE), timeout=1)
        assert error.value.code == ErrorCode.TIMEOUT
        assert broker.closed

    async def test_closes_stream_on_cancellation(
        self, broker: _BrokerStream, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(mqtt_transport, "_OBSERVATION_SECONDS", 3)
        async with asyncio.TaskGroup() as task_group:
            task = task_group.create_task(_client().read(_DEVICE))
            await asyncio.wait_for(broker.held.wait(), timeout=1)
            task.cancel()
        assert task.cancelled()
        assert broker.closed

    @pytest.mark.parametrize("status", [4, 5])
    async def test_classifies_broker_authentication_failure(
        self, broker: _BrokerStream, status: int
    ) -> None:
        broker.connected_reply = b"\x20\x02\x00" + bytes((status,))
        with pytest.raises(EnergyError) as error:
            await _client().read(_DEVICE)
        assert error.value.code == ErrorCode.AUTHENTICATION
        assert len(broker.frames) == 1
        assert broker.closed

    async def test_refuses_rejected_subscription(self, broker: _BrokerStream) -> None:
        broker.subscribed_reply = b"\x90\x03\x00\x01\x80" + _sample(_now())
        with pytest.raises(EnergyError) as error:
            await _client().read(_DEVICE)
        assert error.value.code == ErrorCode.UPSTREAM_FAILURE

    async def test_rejects_invalid_ca_without_dialing(
        self, broker: _BrokerStream
    ) -> None:
        with pytest.raises(EnergyError) as error:
            await _client(_endpoint(ca_pem="example-invalid-ca")).read(_DEVICE)
        assert str(error.value) == ErrorCode.TLS_CONFIGURATION
        assert broker.dials == []

    async def test_redacts_foreign_failures(self, broker: _BrokerStream) -> None:
        broker.failure = ssl.SSLCertVerificationError(_PASSWORD)
        with pytest.raises(EnergyError) as error:
            await _client().read(_DEVICE)
        assert str(error.value) == ErrorCode.TRANSPORT_FAILURE
        assert error.value.__suppress_context__
