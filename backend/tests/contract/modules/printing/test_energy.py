"""Read-only energy client contract across an isolated HTTP socket."""

import asyncio
import socket
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from hashlib import sha256
from ipaddress import ip_address, ip_network
from pathlib import Path
from urllib.request import parse_http_list, parse_keqv_list

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from app.modules.printing.energy import (
    CounterCycle,
    CounterOrigin,
    CounterProfile,
    EnergyEndpoint,
    EnergyError,
    ErrorCode,
    HomeAssistantClient,
    HomeAssistantSelection,
    ReadingQuality,
    ReadingUnit,
    ShellyClient,
    transport,
)
from tests.fakes.server import RunningServer, start_server
from tests.fakes.tls_storage import tls_storage

pytestmark = pytest.mark.asyncio

_SELECTION = HomeAssistantSelection("sensor.printer_power")
_TOKEN = "placeholder-token"


@pytest.fixture
def serve() -> Iterator[
    Callable[[Callable[[Request], Awaitable[Response]]], RunningServer]
]:
    servers: list[RunningServer] = []

    def start(handler: Callable[[Request], Awaitable[Response]]) -> RunningServer:
        app = Starlette(
            routes=[
                Route(
                    "/{path:path}",
                    handler,
                    methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
                )
            ]
        )
        server = start_server(app)
        servers.append(server)
        return server

    yield start
    for server in reversed(servers):
        server.stop()


@pytest.fixture
def loopback_policy(monkeypatch: pytest.MonkeyPatch) -> tuple:
    # Only the LAN locality predicate is substituted. DNS, allowlist, pinning,
    # client sockets, TLS and request policy are all real.
    monkeypatch.setattr(
        transport,
        "_is_remote_lan_address",
        lambda address: address == ip_address("127.0.0.1"),
    )
    return (ip_network("127.0.0.1/32"),)


def _state(
    entity_id: str = "sensor.printer_power",
    value: str = "0",
    unit: str = "W",
    device_class: str = "power",
    state_class: str = "measurement",
) -> dict:
    stamp = datetime.now(UTC).isoformat()
    return {
        "entity_id": entity_id,
        "state": value,
        "attributes": {
            "unit_of_measurement": unit,
            "device_class": device_class,
            "state_class": state_class,
            "friendly_name": entity_id,
        },
        "last_reported": stamp,
        "last_updated": stamp,
    }


def _ha(server: RunningServer, loopback_policy) -> HomeAssistantClient:
    return HomeAssistantClient(
        EnergyEndpoint(server.base_url, loopback_policy, allow_http=True), _TOKEN
    )


class TestEnergyEndpoint:
    @pytest.mark.parametrize(
        "url",
        [
            "http://energy.test",
            "https://user:placeholder-password@energy.test",
            "https://energy.test/api/services",
            "https://energy.test/?secret=placeholder-password",
            "https://energy.test/#fragment",
            "https://energy.test:0",
            "https://energy.test\\path",
        ],
        ids=["http", "userinfo", "path", "query", "fragment", "port", "backslash"],
    )
    async def test_rejects_unsafe_target_before_dns(
        self, url: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def unexpected_dns(*args: object, **kwargs: object) -> None:
            pytest.fail("Unsafe URL reached DNS")

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", unexpected_dns)
        with pytest.raises(EnergyError) as error:
            client = HomeAssistantClient(
                EnergyEndpoint(url, (ip_network("192.168.1.0/24"),)), _TOKEN
            )
            await client.read(_SELECTION)
        assert error.value.code == ErrorCode.UNSAFE_TARGET
        assert "placeholder-password" not in str(error.value)

    async def test_rejects_mixed_dns_answers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def mixed_dns(*args: object, **kwargs: object) -> list:
            return [
                (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 443))
                for ip in ("192.168.1.10", "203.0.113.77")
            ]

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", mixed_dns)
        client = HomeAssistantClient(
            EnergyEndpoint("https://energy.test", (ip_network("192.168.1.0/24"),)),
            _TOKEN,
        )
        with pytest.raises(EnergyError) as error:
            await client.read(_SELECTION)
        assert error.value.code == ErrorCode.UNSAFE_TARGET

    async def test_refuses_redirect_without_forwarding_credentials(
        self, serve, loopback_policy
    ) -> None:
        received = []

        async def sink(request: Request) -> Response:
            received.append(request.headers.get("Authorization"))
            return Response()

        other = serve(sink)

        async def redirect(request: Request) -> Response:
            assert request.headers["Authorization"] == f"Bearer {_TOKEN}"
            return Response(status_code=302, headers={"Location": other.base_url})

        origin = serve(redirect)
        client = HomeAssistantClient(
            EnergyEndpoint(origin.base_url, loopback_policy, allow_http=True), _TOKEN
        )
        with pytest.raises(EnergyError) as error:
            await client.read(_SELECTION)
        assert error.value.code == ErrorCode.REDIRECT
        assert received == []

    async def test_rejects_malformed_redirect_without_exposing_location(
        self, serve, loopback_policy
    ) -> None:
        async def redirect(request: Request) -> Response:
            return Response(
                status_code=302,
                headers={"Location": "http://[invalid-placeholder-secret"},
            )

        origin = serve(redirect)
        client = HomeAssistantClient(
            EnergyEndpoint(origin.base_url, loopback_policy, allow_http=True), _TOKEN
        )
        with pytest.raises(EnergyError) as error:
            await client.read(_SELECTION)
        assert error.value.code == ErrorCode.REDIRECT
        assert "placeholder-secret" not in repr(error.value)

    @pytest.mark.parametrize("result", ["trusted", "untrusted", "wrong-host"], ids=str)
    async def test_tls_verifies_original_hostname(
        self,
        serve,
        loopback_policy,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        result: str,
    ) -> None:
        seen: list[tuple[str, str | None]] = []

        async def state(request: Request) -> Response:
            seen.append((request.headers["Host"], request.headers.get("Authorization")))
            return JSONResponse(_state())

        name = "wrong-host.invalid" if result == "wrong-host" else "localhost"

        async def local_dns(host: str, port: int, **kwargs: object) -> list:
            assert host == name
            return [
                (
                    socket.AF_INET,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    "",
                    ("127.0.0.1", port),
                )
            ]

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", local_dns)
        with tls_storage(serve(state).base_url, tmp_path) as tls:
            url = tls.endpoint.replace("127.0.0.1", name)
            pem = None if result == "untrusted" else tls.ca_file.read_text()
            client = HomeAssistantClient(
                EnergyEndpoint(url, loopback_policy, ca_pem=pem), _TOKEN
            )
            if result == "trusted":
                assert (
                    await client.read(_SELECTION)
                ).quality == ReadingQuality.REPORTED
                assert seen == [(url.removeprefix("https://"), f"Bearer {_TOKEN}")]
            else:
                with pytest.raises(EnergyError) as error:
                    await client.read(_SELECTION)
                assert error.value.code == ErrorCode.TRANSPORT_FAILURE
                assert seen == []

    async def test_connects_to_pinned_ip_then_revalidates_on_next_read(
        self, serve, loopback_policy, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        queries = []
        observed_headers = []

        async def state(request: Request) -> Response:
            observed_headers.append(request.headers["Host"])
            return JSONResponse(_state())

        server = serve(state)

        async def rebind_dns(host: str, port: int, **kwargs: object) -> list:
            queries.append(host)
            address = "127.0.0.1" if len(queries) == 1 else "203.0.113.77"
            return [
                (
                    socket.AF_INET,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    "",
                    (address, port),
                )
            ]

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", rebind_dns)
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
        monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
        monkeypatch.delenv("NO_PROXY", raising=False)
        endpoint = EnergyEndpoint(
            f"http://energy.test:{server.port}", loopback_policy, allow_http=True
        )
        client = HomeAssistantClient(endpoint, _TOKEN)
        assert (await client.read(_SELECTION)).value == 0
        with pytest.raises(EnergyError) as error:
            await client.read(_SELECTION)
        assert error.value.code == ErrorCode.UNSAFE_TARGET
        assert queries == ["energy.test", "energy.test"]
        assert observed_headers == [f"energy.test:{server.port}"]

    @pytest.mark.parametrize(
        "address",
        [
            "127.0.0.1",
            "169.254.169.254",
            "100.100.100.200",
            "fd00:ec2::254",
            "::ffff:192.168.1.1",
            "224.0.0.1",
            "2606:4700::1111",
        ],
        ids=[
            "self",
            "link-local",
            "cgnat-metadata",
            "ula-metadata",
            "mapped",
            "multicast",
            "public-v6",
        ],
    )
    async def test_refuses_special_addresses_even_with_broad_allowlist(
        self,
        address: str,
    ) -> None:
        host = f"[{address}]" if ":" in address else address
        client = HomeAssistantClient(
            EnergyEndpoint(
                f"https://{host}", (ip_network("0.0.0.0/0"), ip_network("::/0"))
            ),
            _TOKEN,
        )
        with pytest.raises(EnergyError) as error:
            await client.read(_SELECTION)
        assert error.value.code == ErrorCode.UNSAFE_TARGET

    async def test_aborts_response_over_request_deadline(
        self, serve, loopback_policy, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def slow(_: Request) -> Response:
            async def chunks():
                while True:
                    yield b" "
                    await asyncio.sleep(0.01)

            return StreamingResponse(chunks())

        monkeypatch.setattr(transport, "_REQUEST_TIMEOUT", 0.3)
        with pytest.raises(EnergyError) as error:
            await _ha(serve(slow), loopback_policy).read(_SELECTION)
        assert error.value.code == ErrorCode.TIMEOUT

    async def test_denylist_excludes_infrastructure_inside_allowlist(
        self,
        loopback_policy,
    ) -> None:
        client = HomeAssistantClient(
            EnergyEndpoint(
                "https://127.0.0.1", loopback_policy, denied_networks=loopback_policy
            ),
            _TOKEN,
        )
        with pytest.raises(EnergyError) as error:
            await client.read(_SELECTION)
        assert error.value.code == ErrorCode.UNSAFE_TARGET

    @pytest.mark.parametrize(
        ("status", "header", "expected", "delay"),
        [
            (429, "99999", ErrorCode.RATE_LIMITED, 300),
            (429, "placeholder-upstream-body", ErrorCode.RATE_LIMITED, None),
            (
                503,
                format_datetime(datetime(2099, 1, 1, tzinfo=UTC)),
                ErrorCode.UPSTREAM_FAILURE,
                300,
            ),
        ],
        ids=["delta", "invalid", "http-date"],
    )
    async def test_exposes_only_capped_retry_delay(
        self,
        serve,
        loopback_policy,
        status: int,
        header: str,
        expected: ErrorCode,
        delay: int | None,
    ) -> None:
        async def unavailable(_: Request) -> Response:
            return Response(status_code=status, headers={"Retry-After": header})

        with pytest.raises(EnergyError) as error:
            await _ha(serve(unavailable), loopback_policy).read(_SELECTION)
        assert error.value.code == expected
        assert error.value.retry_after_seconds == delay
        assert "placeholder-upstream-body" not in repr(error.value)

    async def test_refuses_compressed_body(self, serve, loopback_policy) -> None:
        async def compressed(_: Request) -> Response:
            return Response(b"unused", headers={"Content-Encoding": "gzip"})

        with pytest.raises(EnergyError) as error:
            await _ha(serve(compressed), loopback_policy).read(_SELECTION)
        assert error.value.code == ErrorCode.INVALID_RESPONSE


class TestShellyClient:
    async def test_refuses_weaker_shelly_digest_before_sending_proof(
        self, serve, loopback_policy
    ) -> None:
        seen: list[str | None] = []

        async def challenge(request: Request) -> Response:
            seen.append(request.headers.get("Authorization"))
            return Response(
                status_code=401,
                headers={
                    "WWW-Authenticate": 'Digest realm="shelly",nonce="nonce",algorithm=MD5,qop="auth"'
                },
            )

        server = serve(challenge)
        client = ShellyClient(
            EnergyEndpoint(server.base_url, loopback_policy, allow_http=True),
            "placeholder-password",
        )
        with pytest.raises(EnergyError) as error:
            await client.discover()
        assert error.value.code == ErrorCode.AUTHENTICATION
        assert seen == [None]

    async def test_shelly_queries_only_selected_switches(
        self, serve, loopback_policy
    ) -> None:
        device = {"id": "shellypro4pm-a1b2c3", "model": "SPSW-004PE16EU", "gen": 2}
        requests: list[tuple[str, str]] = []

        async def rpc(request: Request) -> Response:
            target = request.url.path
            channel = request.query_params.get("id")
            requests.append(
                (
                    request.method,
                    f"{target}?{request.url.query}" if request.url.query else target,
                )
            )
            if target == "/rpc/Shelly.GetDeviceInfo":
                return JSONResponse(device)
            assert target == "/rpc/Switch.GetStatus"
            assert channel in ("0", "2")
            if channel == "2":
                return JSONResponse({"id": 2, "apower": 0})
            return Response(
                '{"id":0,"apower":12.345,"aenergy":{"total":400.001,"minute_ts":1730000000},'
                '"ret_aenergy":{"total":88}}',
                media_type="application/json",
            )

        server = serve(rpc)
        client = ShellyClient(
            EnergyEndpoint(server.base_url, loopback_policy, allow_http=True)
        )
        first, second = await client.discover((0, 2))
        counter, watts = first.readings
        assert (counter.value, counter.unit) == (400_001, ReadingUnit.MILLIWATT_HOUR)
        assert (watts.value, watts.unit) == (12_345, ReadingUnit.MILLIWATT)
        assert counter.source.device_key == device["id"]
        assert counter.source.channel == "0"
        assert counter.source_at is None
        assert counter.report_id is None
        assert counter.quality == ReadingQuality.QUERY_WINDOW
        assert counter.requested_at <= counter.received_at
        assert second.readings[0].source.channel == "2"
        assert second.readings[0].value == 0
        assert [reading.source for reading in await client.read(second.selection)] == [
            second.readings[0].source
        ]
        assert requests == [
            ("GET", "/rpc/Shelly.GetDeviceInfo"),
            ("GET", "/rpc/Switch.GetStatus?id=0"),
            ("GET", "/rpc/Switch.GetStatus?id=2"),
            ("GET", "/rpc/Shelly.GetDeviceInfo"),
            ("GET", "/rpc/Shelly.GetDeviceInfo"),
            ("GET", "/rpc/Switch.GetStatus?id=2"),
            ("GET", "/rpc/Shelly.GetDeviceInfo"),
        ]

    @pytest.mark.parametrize("when", ["before-switch", "during-switch"], ids=str)
    async def test_shelly_rejects_replacement_at_same_address(
        self, serve, loopback_policy, when: str
    ) -> None:
        device = {"id": "shellypro4pm-original", "model": "SPSW-004PE16EU", "gen": 2}
        replace_on_status = False
        switch_reads = 0

        async def rpc(request: Request) -> Response:
            nonlocal switch_reads
            if request.url.path == "/rpc/Shelly.GetDeviceInfo":
                return JSONResponse(device)
            assert request.url.path == "/rpc/Switch.GetStatus"
            switch_reads += 1
            if replace_on_status:
                device["id"] = "shellypro4pm-replacement"
            return JSONResponse({"id": 0, "apower": 100})

        server = serve(rpc)
        client = ShellyClient(
            EnergyEndpoint(server.base_url, loopback_policy, allow_http=True)
        )
        (outlet,) = await client.discover()
        if when == "before-switch":
            device["id"] = "shellypro4pm-replacement"
        else:
            replace_on_status = True
        with pytest.raises(EnergyError) as error:
            await client.read(outlet.selection)
        assert error.value.code == ErrorCode.IDENTITY_CHANGED
        assert switch_reads == (1 if when == "before-switch" else 2)

    async def test_authenticates_shelly_with_sha256_digest(
        self, serve, loopback_policy
    ) -> None:
        password = "placeholder-password"
        seen: list[str] = []

        async def shelly(request: Request) -> Response:
            authorization = request.headers.get("Authorization")
            if authorization is None:

                async def ignored_body():
                    while True:
                        yield b"challenge body to discard"
                        await asyncio.sleep(0.01)

                return StreamingResponse(
                    ignored_body(),
                    status_code=401,
                    headers={
                        "WWW-Authenticate": 'Digest realm="shelly",nonce="nonce",algorithm=SHA-256,qop="auth"'
                    },
                )
            assert authorization.startswith("Digest ")
            assert password not in authorization
            parsed = parse_keqv_list(
                parse_http_list(authorization.removeprefix("Digest "))
            )
            uri = request.url.path
            if request.url.query:
                uri = f"{uri}?{request.url.query}"
            assert parsed["uri"] == uri
            ha1 = sha256(f"admin:shelly:{password}".encode()).hexdigest()
            ha2 = sha256(f"GET:{uri}".encode()).hexdigest()
            expected = f"{ha1}:nonce:{parsed['nc']}:{parsed['cnonce']}:auth:{ha2}"
            assert parsed["response"] == sha256(expected.encode()).hexdigest()
            seen.append(uri)
            if uri == "/rpc/Shelly.GetDeviceInfo":
                return JSONResponse(
                    {"id": "shelly-device", "model": "SPSW-004PE16EU", "gen": 2}
                )
            assert uri == "/rpc/Switch.GetStatus?id=0"
            return JSONResponse({"id": 0, "apower": 0})

        server = serve(shelly)
        client = ShellyClient(
            EnergyEndpoint(server.base_url, loopback_policy, allow_http=True), password
        )
        (outlet,) = await client.discover()
        assert outlet.readings[0].value == 0
        assert seen == [
            "/rpc/Shelly.GetDeviceInfo",
            "/rpc/Switch.GetStatus?id=0",
            "/rpc/Shelly.GetDeviceInfo",
        ]

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            ({"id": 2, "apower": 10}, ErrorCode.IDENTITY_CHANGED),
            ({"id": 0, "ret_aenergy": {"total": 400}}, ErrorCode.UNAVAILABLE),
            ({"id": 0, "apower": -1}, ErrorCode.INVALID_VALUE),
        ],
        ids=["other-switch", "returned-energy-only", "negative"],
    )
    async def test_shelly_refuses_unusable_channel_status(
        self, serve, loopback_policy, payload: dict, expected: ErrorCode
    ) -> None:
        async def shelly(request: Request) -> Response:
            if request.url.path == "/rpc/Shelly.GetDeviceInfo":
                return JSONResponse(
                    {"id": "shelly-device", "model": "SPSW-004PE16EU", "gen": 2}
                )
            assert request.url.path == "/rpc/Switch.GetStatus"
            return JSONResponse(payload)

        server = serve(shelly)
        client = ShellyClient(
            EnergyEndpoint(server.base_url, loopback_policy, allow_http=True)
        )
        with pytest.raises(EnergyError) as error:
            await client.discover()
        assert error.value.code == expected


class TestHomeAssistantClient:
    async def test_reads_independent_ha_entities_from_one_origin(
        self, serve, loopback_policy
    ) -> None:
        states = {
            "sensor.tasmota_outlet_1": _state(
                "sensor.tasmota_outlet_1", "400", "Wh", "energy", "total_increasing"
            ),
            "sensor.shelly_strip_outlet_2": _state(
                "sensor.shelly_strip_outlet_2", "0.12", "kW"
            ),
        }

        async def get_state(request: Request) -> Response:
            assert request.method == "GET"
            assert request.headers["Authorization"] == f"Bearer {_TOKEN}"
            prefix = "/api/states/"
            assert request.url.path.startswith(prefix)
            return JSONResponse(states[request.url.path.removeprefix(prefix)])

        client = _ha(serve(get_state), loopback_policy)
        counter, power = [
            await client.read(HomeAssistantSelection(entity)) for entity in states
        ]
        assert counter.source.device_key == power.source.device_key
        assert counter.source.channel == "sensor.tasmota_outlet_1"
        assert power.source.channel == "sensor.shelly_strip_outlet_2"
        assert (counter.value, counter.unit) == (400_000, ReadingUnit.MILLIWATT_HOUR)
        assert (power.value, power.unit) == (120_000, ReadingUnit.MILLIWATT)

    async def test_discovery_projects_supported_ha_candidates(
        self, serve, loopback_policy
    ) -> None:
        async def states(request: Request) -> Response:
            assert (request.method, request.url.path) == ("GET", "/api/states")
            assert request.headers["Authorization"] == f"Bearer {_TOKEN}"
            return JSONResponse(
                [
                    _state(),
                    _state("sensor.energy", "0.4", "kWh", "energy", "total"),
                    _state("switch.printer"),
                    _state("sensor.battery", "5", "%", "battery"),
                    _state("sensor.electricity_cost", "5", "EUR", "monetary", "total"),
                    _state("sensor.offline", "unavailable"),
                ]
            )

        power, total = await _ha(serve(states), loopback_policy).discover()
        assert power.entity_id == _SELECTION.entity_id
        assert power.preview.value == 0
        assert not power.requires_total_confirmation
        assert total.entity_id == "sensor.energy"
        assert total.requires_total_confirmation

    @pytest.mark.parametrize("kind", ["states", "candidates", "bytes"], ids=str)
    async def test_discovery_limit_preserves_direct_read(
        self, serve, loopback_policy, kind: str
    ) -> None:
        async def states(request: Request) -> Response:
            if request.url.path != "/api/states":
                return JSONResponse(_state())
            if kind == "bytes":
                # Streaming response forces the client to count bytes rather than
                # rely on the Content-Length header.
                async def chunks():
                    for _ in range(17):
                        yield b" " * 65_536

                return StreamingResponse(chunks(), media_type="application/json")
            if kind == "states":
                return JSONResponse([{"entity_id": "input_boolean.example"}] * 2049)
            return JSONResponse([_state(f"sensor.power_{i}") for i in range(129)])

        client = _ha(serve(states), loopback_policy)
        with pytest.raises(EnergyError) as error:
            await client.discover()
        assert error.value.code == (
            ErrorCode.RESPONSE_TOO_LARGE
            if kind == "bytes"
            else ErrorCode.DISCOVERY_LIMIT
        )
        assert (await client.read(_SELECTION)).value == 0

    @pytest.mark.parametrize(
        ("response_kind", "expected"),
        [
            ("missing", ErrorCode.NOT_FOUND),
            ("unknown", ErrorCode.UNAVAILABLE),
            ("unavailable", ErrorCode.UNAVAILABLE),
            ("null", ErrorCode.UNAVAILABLE),
            ("bad-unit", ErrorCode.INCOMPATIBLE_SENSOR),
            ("bad-state-class", ErrorCode.INCOMPATIBLE_SENSOR),
            ("future", ErrorCode.INVALID_TIMESTAMP),
            ("incoherent", ErrorCode.INVALID_TIMESTAMP),
            ("another-entity", ErrorCode.IDENTITY_CHANGED),
        ],
        ids=lambda item: item.value if isinstance(item, ErrorCode) else str(item),
    )
    async def test_ha_refuses_unusable_state(
        self, serve, loopback_policy, response_kind: str, expected: ErrorCode
    ) -> None:
        async def state(_: Request) -> Response:
            if response_kind == "missing":
                return Response(status_code=404)
            payload = _state()
            match response_kind:
                case "unknown" | "unavailable":
                    payload["state"] = response_kind
                case "null":
                    payload["state"] = None
                case "bad-unit":
                    payload["attributes"]["unit_of_measurement"] = "VA"
                case "bad-state-class":
                    payload["attributes"]["state_class"] = "total"
                case "future":
                    payload["last_reported"] = (
                        datetime.now(UTC) + timedelta(minutes=5)
                    ).isoformat()
                case "incoherent":
                    payload["last_reported"] = (
                        datetime.now(UTC) - timedelta(minutes=5)
                    ).isoformat()
                case "another-entity":
                    payload["entity_id"] = "sensor.different"
            return JSONResponse(payload)

        with pytest.raises(EnergyError) as error:
            await _ha(serve(state), loopback_policy).read(_SELECTION)
        assert error.value.code == expected

    async def test_ha_total_requires_explicit_consumption_profile(
        self, serve, loopback_policy
    ) -> None:
        async def state(_: Request) -> Response:
            return JSONResponse(
                _state(_SELECTION.entity_id, "0.4", "kWh", "energy", "total")
            )

        client = _ha(serve(state), loopback_policy)
        with pytest.raises(EnergyError) as error:
            await client.read(_SELECTION)
        assert error.value.code == ErrorCode.CONFIRM_CONSUMPTION_TOTAL

        profile = CounterProfile(CounterCycle.DAILY, CounterOrigin.DERIVED)
        reading = await client.read(
            HomeAssistantSelection(_SELECTION.entity_id, consumption_counter=profile)
        )
        assert reading.value == 400_000
        assert reading.source.counter_profile == profile

    async def test_ha_detects_semantic_drift_for_selected_entity(
        self, serve, loopback_policy
    ) -> None:
        payload = _state()

        async def state(_: Request) -> Response:
            return JSONResponse(payload)

        client = _ha(serve(state), loopback_policy)
        first = await client.read(_SELECTION)
        payload["attributes"]["unit_of_measurement"] = "kW"
        with pytest.raises(EnergyError) as error:
            await client.read(
                HomeAssistantSelection(
                    _SELECTION.entity_id, expected_source=first.source
                )
            )
        assert error.value.code == ErrorCode.IDENTITY_CHANGED

    async def test_repeated_ha_poll_preserves_origin_report_identity(
        self, serve, loopback_policy
    ) -> None:
        payload = _state()
        stamp = datetime.now(UTC) - timedelta(minutes=4)
        payload["last_reported"] = payload["last_updated"] = stamp.isoformat()

        async def state(_: Request) -> Response:
            return JSONResponse(payload)

        client = _ha(serve(state), loopback_policy)
        first = await client.read(_SELECTION)
        second = await client.read(_SELECTION)
        assert first.report_id == second.report_id == stamp.isoformat()
        assert first.source_at == second.source_at == stamp
        assert first.quality == second.quality == ReadingQuality.STALE
        assert first.received_at < second.received_at

    async def test_ha_update_only_is_unverifiable(self, serve, loopback_policy) -> None:
        payload = _state()
        payload.pop("last_reported")

        async def state(_: Request) -> Response:
            return JSONResponse(payload)

        reading = await _ha(serve(state), loopback_policy).read(_SELECTION)
        assert reading.source_at == reading.last_updated_at
        assert reading.source_at is not None
        assert reading.last_updated_at == datetime.fromisoformat(
            payload["last_updated"]
        )
        assert reading.report_id is None
        assert reading.quality == ReadingQuality.FRESHNESS_UNVERIFIABLE

    async def test_sanitizes_ha_authentication_failure(
        self, serve, loopback_policy
    ) -> None:
        async def denied(request: Request) -> Response:
            return JSONResponse(
                {"reflected": request.headers["Authorization"]}, status_code=401
            )

        with pytest.raises(EnergyError) as error:
            await _ha(serve(denied), loopback_policy).read(_SELECTION)
        assert error.value.code == ErrorCode.AUTHENTICATION
        assert _TOKEN not in repr(error.value)

    @pytest.mark.parametrize(
        "selection",
        ["switch.relay", "sensor.x/../services", "sensor.x?target=relay"],
        ids=["relay", "path", "query"],
    )
    async def test_rejects_non_sensor_ha_selector(self, selection: str) -> None:
        with pytest.raises(EnergyError) as error:
            HomeAssistantSelection(selection)
        assert error.value.code == ErrorCode.INVALID_SELECTION
