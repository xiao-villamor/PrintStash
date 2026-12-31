"""The Moonraker wire contract: URLs, headers, and the status stream.

Moonraker is the one provider whose live status arrives over a websocket rather
than by polling, and that subscription is the printer's only voice: if it stops
delivering, the fleet view keeps showing a print that finished an hour ago, and
nobody is told. So this file defends the parts of the loop that are easy to get
silently wrong — the identify handshake that a Moonraker with `api_key` set
*requires* before it will accept a subscription, the three different message
shapes the server uses to say "here is the status", and the reconnect, because a
websocket to a printer on a home network drops routinely and a subscription that
gives up after the first drop is indistinguishable from an offline printer.

The HTTP half is simpler but the URLs are the contract: every path here appears
verbatim in Moonraker's API, a filename goes through per-segment percent-encoding
(a model called `my part.gcode` must not become two path segments), and every
non-2xx becomes a `MoonrakerError` carrying the status so the failure reaches the
job record instead of a bare traceback.

`api_key` values here are obviously fake; a real one is a printer credential.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from printstash_core.printers import moonraker, moonraker_lanes
from printstash_core.printers.contracts import PrinterClient
from printstash_core.printers.history import LastRun, RunOutcome
from printstash_core.printers.material_stations import (
    STATION_STATUS_KEY,
    MaterialStation,
    NoStation,
    StationReport,
    StationSlots,
    StationUnread,
)
from printstash_core.printers.models import (
    MachineControlConflict,
    MachineControlError,
    MoonrakerConfig,
    MotionAxis,
    OctoPrintConfig,
    PrinterSnapshot,
    TemperatureSnapshot,
    TuningControl,
)
from printstash_core.printers.moonraker import (
    SUBSCRIPTIONS,
    MoonrakerClient,
    MoonrakerError,
    MoonrakerFactory,
    _default_websocket_connector,  # pyright: ignore[reportPrivateUsage]
)
from printstash_core.printers.moonraker_spoolman import (
    SpoolmanComponentAbsent,
    SpoolmanNativeStatus,
    SpoolmanUnavailable,
    SpoolmanUnavailableReason,
)
from printstash_core.printers.qidi_box import QIDI_FILAMENTS_PATH
from printstash_core.printers.registry import ProviderError

API_KEY = "not-a-real-api-key"
BASE_URL = "http://printer.local:7125/"


def _client(
    handler: Any, *, api_key: str | None = API_KEY, variant: str | None = None
) -> MoonrakerClient:
    transport = httpx.MockTransport(handler)
    return MoonrakerClient(
        MoonrakerConfig(BASE_URL, api_key, variant=variant),
        http_client_factory=lambda: httpx.AsyncClient(transport=transport),
    )


_CFS_WITH_IDENTITY = {
    "T1": {
        "state": "connect",
        "sn": "SYNTHETIC-SERIAL",
        "uuid": [19, 103],
        "vender": ["SYNTHETIC-TAG", "none", "none", "none"],
        "color_value": ["0FF5500"] * 4,
        "material_type": ["101001"] * 4,
    }
}


@pytest.fixture(autouse=True)
def _no_printer_on_the_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """A client built without its own HTTP client reaches a printer that knows nothing."""
    monkeypatch.setattr(
        moonraker,
        "http_client",
        lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(404))
        ),
    )


def _printer_facts(status: dict[str, Any]) -> dict[str, Any]:
    """A frame without its station report, which TestMaterialStation covers."""
    return {key: value for key, value in status.items() if key != STATION_STATUS_KEY}


class TestBedMeshMeasurement:
    @pytest.mark.asyncio
    async def test_measurement_holds_controller_lock_until_grid_is_read(self) -> None:
        reading_grid = asyncio.Event()
        release_grid = asyncio.Event()
        scripts: list[str] = []

        async def handle(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                scripts.append(request.url.params["script"])
                return httpx.Response(200, json={"result": "ok"})
            if list(request.url.params) == ["bed_mesh"]:
                reading_grid.set()
                await release_grid.wait()
                return httpx.Response(
                    200, json={"result": {"status": {"bed_mesh": {}}}}
                )
            return httpx.Response(
                200,
                json={
                    "result": {
                        "status": {
                            "print_stats": {"state": "standby"},
                            "webhooks": {"state": "ready"},
                            "idle_timeout": {"state": "Ready"},
                            "toolhead": {"homed_axes": "xyz"},
                            "bed_mesh": {"probed_matrix": [[]]},
                            "probe": {"last_query": False, "last_z_result": 0},
                            "configfile": {"settings": {"bed_mesh": {}, "bltouch": {}}},
                            "gcode": {"commands": {"BED_MESH_CALIBRATE": {}}},
                        }
                    }
                },
            )

        first, second = _client(handle), _client(handle)
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(first.measure_bed())
            try:
                async with asyncio.timeout(1):
                    await reading_grid.wait()
                with pytest.raises(MachineControlError, match="printer_not_idle"):
                    await second.measure_bed()
            finally:
                release_grid.set()
        assert scripts == ["BED_MESH_CALIBRATE"]
        await first.aclose()
        await second.aclose()


@pytest.fixture
def bed_status():
    return {
        "print_stats": {"state": "standby"},
        "webhooks": {"state": "ready"},
        "idle_timeout": {"state": "Ready"},
        "toolhead": {"homed_axes": "xyz"},
        "bed_mesh": {"probed_matrix": [[0.01, 0.02], [0.02, 0.03]]},
        "probe": {"last_query": False},
        "configfile": {"settings": {"bed_mesh": {}}},
        "gcode": {"commands": {"BED_MESH_CALIBRATE": {}}},
    }


class TestBedMeasurementSupported:
    @pytest.mark.parametrize(
        ("object_name", "value", "supported"),
        [
            ("manual_probe", {"is_active": False}, True),
            ("bed_mesh", {}, False),
            ("probe", None, False),
            ("probe", {}, False),
            ("configfile", None, False),
            ("configfile", {"settings": {}}, False),
            (
                "configfile",
                {"settings": {"bed_mesh": {}, "gcode_macro BED_MESH_CALIBRATE": {}}},
                False,
            ),
            ("gcode", None, False),
            ("gcode", {"commands": {}}, False),
        ],
    )
    @pytest.mark.asyncio
    async def test_requires_automatic_probe_capability(
        self, bed_status, object_name, value, supported
    ):
        bed_status[object_name] = value
        client = _client(
            lambda _: httpx.Response(200, json={"result": {"status": bed_status}})
        )
        try:
            result = await client.bed_measurement_supported()
        finally:
            await client.aclose()
        assert result is supported

    @pytest.mark.asyncio
    async def test_rejects_a_malformed_capability_response(self):
        client = _client(lambda _: httpx.Response(200, json={"result": []}))
        try:
            with pytest.raises(MoonrakerError, match="invalid bed measurement status"):
                await client.bed_measurement_supported()
        finally:
            await client.aclose()


class TestMeasureBed:
    @pytest.mark.parametrize(
        ("object_name", "value", "reason"),
        [
            (
                "toolhead",
                {"homed_axes": "xy"},
                MachineControlConflict.BED_AXES_NOT_HOMED,
            ),
            ("toolhead", {}, MachineControlConflict.BED_AXES_NOT_HOMED),
            ("probe", {}, MachineControlConflict.BED_MEASUREMENT_UNSUPPORTED),
            ("manual_probe", {"is_active": True}, MachineControlConflict.BUSY),
        ],
    )
    @pytest.mark.asyncio
    async def test_refuses_a_probe_without_safe_preconditions(
        self, bed_status, object_name, value, reason
    ):
        bed_status[object_name] = value

        def handle(request):
            assert request.method == "GET"
            return httpx.Response(200, json={"result": {"status": bed_status}})

        client = _client(handle)
        try:
            with pytest.raises(MachineControlError) as error:
                await client.measure_bed()
        finally:
            await client.aclose()
        assert error.value.reason is reason

    @pytest.mark.parametrize(
        ("receipts", "reason"),
        [
            ([httpx.Response(503)], "printer_offline"),
            ([httpx.Response(502)], "bed_measurement_unknown"),
            ([httpx.Response(200, text="OK")], "bed_measurement_unknown"),
            (
                [httpx.Response(200, json={"result": "ok"}), httpx.Response(503)],
                "bed_measurement_mesh_unavailable",
            ),
        ],
        ids=["initial-status", "command-failure", "ambiguous-receipt", "grid-read"],
    )
    @pytest.mark.asyncio
    async def test_distinguishes_the_stage_that_failed(
        self, bed_status, receipts, reason
    ):
        def handle(request):
            if "toolhead" in request.url.params and reason != "printer_offline":
                return httpx.Response(200, json={"result": {"status": bed_status}})
            return next(responses)

        responses = iter(receipts)
        client = _client(handle)
        try:
            with pytest.raises(ProviderError) as error:
                await client.measure_bed()
        finally:
            await client.aclose()
        assert error.value.code == reason

    @pytest.mark.asyncio
    async def test_returns_the_completed_grid(self, bed_status):
        bed_status["manual_probe"] = {"is_active": False}
        grid = {"result": {"status": {"bed_mesh": bed_status["bed_mesh"]}}}

        def handle(request):
            if request.method == "POST":
                assert request.url.params["script"] == "BED_MESH_CALIBRATE"
                return httpx.Response(200, json={"result": "ok"})
            if "toolhead" in request.url.params:
                return httpx.Response(200, json={"result": {"status": bed_status}})
            return httpx.Response(200, json=grid)

        client = _client(handle)
        try:
            response = await client.measure_bed()
        finally:
            await client.aclose()
        assert response == grid


class _FakeWebSocket:
    """A Moonraker websocket that replays a scripted list of server messages."""

    def __init__(self, messages: list[object]) -> None:
        self.sent: list[dict[str, Any]] = []
        self.pings = 0
        self._messages = list(messages)

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def recv(self) -> str:
        if not self._messages:
            raise asyncio.TimeoutError
        message = self._messages.pop(0)
        if isinstance(message, BaseException):
            raise message
        if isinstance(message, str):
            return message
        return json.dumps(message)

    async def ping(self) -> None:
        self.pings += 1


def _connector(websocket: _FakeWebSocket):
    class Context:
        async def __aenter__(self) -> _FakeWebSocket:
            return websocket

        async def __aexit__(self, *_args: object) -> None:
            return None

    return lambda *_args, **_kwargs: Context()


def _identify_ok(request_id: int = 1) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": {"connection_id": 7}}


def _subscribe_result(request_id: int, status: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": {"status": status}}


class TestHeaders:
    @pytest.mark.asyncio
    async def test_sends_the_api_key_when_one_is_configured(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"result": {}})

        client = _client(handler)
        try:
            await client.info()
        finally:
            await client.aclose()

        assert seen[0].headers["X-Api-Key"] == API_KEY

    @pytest.mark.asyncio
    async def test_sends_no_key_header_when_none_is_configured(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"result": {}})

        client = _client(handler, api_key=None)
        try:
            await client.info()
        finally:
            await client.aclose()

        # An unauthenticated Moonraker rejects a request carrying an empty key.
        assert "X-Api-Key" not in seen[0].headers


class TestRequest:
    @pytest.mark.parametrize(
        ("call", "path"),
        [
            pytest.param("info", "/printer/info", id="printer-info"),
            pytest.param("server_info", "/server/info", id="server-info"),
            pytest.param("server_config", "/server/config", id="server-config"),
            pytest.param(
                "query_configfile", "/printer/objects/query", id="query-configfile"
            ),
            pytest.param(
                "printer_config", "/printer/objects/query", id="printer-config-alias"
            ),
            pytest.param(
                "list_gcode_files", "/server/files/list", id="list-gcode-files"
            ),
            pytest.param("emergency_stop", "/printer/emergency_stop", id="estop"),
        ],
    )
    @pytest.mark.asyncio
    async def test_calls_the_documented_path(self, call: str, path: str) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            return httpx.Response(200, json={"result": {}})

        client = _client(handler)
        try:
            await getattr(client, call)()
        finally:
            await client.aclose()

        assert seen == [path]

    @pytest.mark.asyncio
    async def test_reports_a_malformed_address_as_a_provider_error(self) -> None:
        client = MoonrakerClient(MoonrakerConfig("http://printer.local:71z5", None))
        try:
            with pytest.raises(MoonrakerError):
                await client.info()
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    async def test_reports_a_malformed_upload_address_as_a_provider_error(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "cube.gcode"
        source.write_text("G28\n")
        client = MoonrakerClient(MoonrakerConfig("http://printer.local:71z5", None))
        try:
            with pytest.raises(MoonrakerError):
                await client.upload(source, "cube.gcode")
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    async def test_reports_a_malformed_subscription_address_as_a_provider_error(
        self,
    ) -> None:
        async def on_status(_status: dict[str, Any]) -> None:
            raise AssertionError("no status can arrive")

        client = MoonrakerClient(MoonrakerConfig("http://printer.local:71z5", None))
        try:
            with pytest.raises(MoonrakerError):
                await client.subscribe(on_status, reconnect=False)
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    async def test_a_start_to_a_malformed_address_was_not_delivered(self) -> None:
        client = MoonrakerClient(MoonrakerConfig("http://printer.local:71z5", None))
        try:
            with pytest.raises(MoonrakerError) as failure:
                await client.start("cube.gcode")
        finally:
            await client.aclose()

        assert getattr(failure.value, "code", None) != "dispatch_outcome_unknown"

    @pytest.mark.asyncio
    async def test_reports_a_transport_failure_as_a_provider_error(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no route to host")

        client = _client(handler)
        try:
            # The printer being unplugged must reach the job record as a provider
            # error, not as an httpx exception nobody upstream catches.
            with pytest.raises(MoonrakerError, match="transport error: no route"):
                await client.info()
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    async def test_carries_a_refusals_status_with_its_body(self) -> None:
        client = _client(lambda _request: httpx.Response(503, text="offline"))
        try:
            with pytest.raises(MoonrakerError, match="moonraker 503: offline"):
                await client.info()
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    async def test_keeps_a_non_json_success_body_as_raw_text(self) -> None:
        client = _client(lambda _request: httpx.Response(200, text="OK"))
        try:
            # Some Moonraker builds answer an action with a bare `ok`. That is a
            # success, so it must not be turned into an error.
            assert await client.info() == {"raw": "OK"}
        finally:
            await client.aclose()


class TestQueryStatus:
    @pytest.mark.parametrize("body", [b"null", b"[]", b'"ok"'])
    @pytest.mark.asyncio
    async def test_rejects_non_object_json_before_reading_status(
        self, body: bytes
    ) -> None:
        client = _client(lambda _request: httpx.Response(200, content=body))
        try:
            with pytest.raises(MoonrakerError, match="expected a JSON object"):
                await client.query_status()
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    async def test_asks_for_every_subscribed_object(self) -> None:
        seen: list[httpx.URL] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url)
            if request.url.path == "/server/spoolman/spool_id":
                return httpx.Response(200, json={"result": {"spool_id": 42}})
            return httpx.Response(200, json={"result": {"status": {}}})

        client = _client(handler)
        try:
            await client.query_status()
        finally:
            await client.aclose()

        assert [url.path for url in seen] == [
            "/printer/objects/query",
            "/server/spoolman/spool_id",
        ]
        assert set(seen[0].params) == set(SUBSCRIPTIONS)
        assert seen[0].params["temperature_sensor chamber"] == "temperature"
        assert seen[0].params["heater_generic chamber"] == "temperature"
        assert seen[0].params["fan"] == "speed"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "status",
        [
            pytest.param({}, id="absent"),
            pytest.param({"temperature_sensor MCU": {"temperature": 42}}, id="other"),
            pytest.param({"temperature_sensor chamber": {}}, id="missing-field"),
            pytest.param(
                {"temperature_sensor chamber": {"temperature": None}}, id="null"
            ),
            pytest.param(
                {"temperature_sensor chamber": {"temperature": False}}, id="bool"
            ),
            pytest.param(
                {"temperature_sensor chamber": {"temperature": "bad"}}, id="text"
            ),
        ],
    )
    async def test_reports_no_chamber_reading_without_sensor_data(
        self, status: dict[str, Any]
    ) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/server/spoolman/spool_id":
                return httpx.Response(404)
            return httpx.Response(200, json={"result": {"status": status}})

        client = _client(handler)
        try:
            snapshot = await client.query_snapshot()
        finally:
            await client.aclose()

        assert snapshot.chamber is None or snapshot.chamber.temperature is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "fan", [{}, {"fan": {"speed": None}}, {"fan": {"speed": 0}}]
    )
    async def test_query_accepts_optional_fan(self, fan: dict[str, Any]) -> None:
        snapshot = {"print_stats": {"state": "standby"}, **fan}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/server/spoolman/spool_id":
                return httpx.Response(404)
            return httpx.Response(200, json={"result": {"status": snapshot}})

        client = _client(handler)
        try:
            result = await client.query_status()
        finally:
            await client.aclose()

        assert {key: result["result"]["status"][key] for key in snapshot} == snapshot

    @pytest.mark.asyncio
    async def test_a_poll_asks_for_no_material_station(self) -> None:
        """Their raw objects hold serial numbers and tag records."""
        asked: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            asked.extend(request.url.params)
            return httpx.Response(404)

        client = _client(handler)
        with pytest.raises(MoonrakerError):
            await client.query_status()
        await client.aclose()

        assert "print_stats" in asked
        assert not {"box", "mmu", "print_task_config", "save_variables"} & set(asked)

    @pytest.mark.asyncio
    async def test_a_poll_says_that_it_read_no_station(self) -> None:
        client = _client(
            lambda _request: httpx.Response(200, json={"result": {"status": {}}})
        )
        report = await client.query_status()
        snapshot = await client.query_snapshot()
        await client.aclose()

        assert report["result"]["status"][STATION_STATUS_KEY] == StationUnread()
        assert STATION_STATUS_KEY not in repr(snapshot.to_legacy_payload())

    @pytest.mark.asyncio
    async def test_reports_the_active_spool_as_a_loaded_material_slot(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/server/spoolman/spool_id":
                return httpx.Response(200, json={"result": {"spool_id": 42}})
            return httpx.Response(
                200,
                json={"result": {"status": {"print_stats": {"state": "printing"}}}},
            )

        client = _client(handler)
        try:
            snapshot = await client.query_snapshot()
        finally:
            await client.aclose()

        assert (
            snapshot.material_slots[0].external_spool_id,
            snapshot.material_slots[0].state,
        ) == (42, "loaded")

    @pytest.mark.asyncio
    async def test_reports_an_unknown_slot_when_spoolman_is_not_configured(
        self,
    ) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/server/spoolman/spool_id":
                return httpx.Response(404, json={"error": "not configured"})
            return httpx.Response(
                200, json={"result": {"status": {"print_stats": {"state": "standby"}}}}
            )

        client = _client(handler)
        try:
            snapshot = await client.query_snapshot()
        finally:
            await client.aclose()

        # Spoolman is optional; not having it is not a printer fault.
        assert (
            snapshot.material_slots[0].state,
            snapshot.material_slots[0].external_spool_id,
        ) == ("unknown", None)

    @pytest.mark.asyncio
    async def test_accepts_a_bare_spool_id_instead_of_an_object(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/server/spoolman/spool_id":
                return httpx.Response(200, json={"result": 7})
            return httpx.Response(200, json={"result": {"status": {}}})

        client = _client(handler)
        try:
            status = await client.query_status()
        finally:
            await client.aclose()

        slots = status["result"]["status"]["material_slots"]
        assert slots[0]["external_spool_id"] == 7

    @pytest.mark.asyncio
    async def test_leaves_a_response_without_a_status_object_untouched(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/server/spoolman/spool_id":
                return httpx.Response(200, json={"result": {"spool_id": 1}})
            return httpx.Response(200, json={"result": "unexpected"})

        client = _client(handler)
        try:
            # Nowhere to attach the slots, and inventing a shape would hide the
            # fact that the printer answered with something unusable.
            assert await client.query_status() == {"result": "unexpected"}
        finally:
            await client.aclose()


class TestSpoolmanMaterialSlots:
    @pytest.mark.parametrize(
        "spool_id",
        [
            pytest.param(None, id="absent"),
            pytest.param(True, id="boolean"),
            pytest.param("not-a-number", id="unparseable-string"),
            pytest.param(7.5, id="fraction"),
            pytest.param(0, id="zero"),
            pytest.param("-7", id="negative"),
            pytest.param(float("inf"), id="infinite"),
            pytest.param({"spool_id": 1}, id="object"),
        ],
    )
    def test_reports_unknown_for_anything_that_is_not_a_spool_id(
        self, spool_id: object
    ) -> None:
        slot = MoonrakerClient.spoolman_material_slots(spool_id)[0]

        # `True` is the one worth naming: in Python it is an int, so a
        # `spool_id: true` from a misbehaving Spoolman would become spool 1.
        assert (slot["state"], slot["external_spool_id"]) == ("unknown", None)

    @pytest.mark.parametrize(
        ("spool_id", "expected"),
        [
            pytest.param(42, 42, id="int"),
            pytest.param("42", 42, id="numeric-string"),
            pytest.param(42.0, 42, id="float"),
        ],
    )
    def test_normalizes_a_spool_id_to_an_int(
        self, spool_id: object, expected: int
    ) -> None:
        slot = MoonrakerClient.spoolman_material_slots(spool_id)[0]

        assert (slot["state"], slot["external_spool_id"]) == ("loaded", expected)


class TestListFiles:
    @pytest.mark.parametrize("status", [202, 206])
    @pytest.mark.parametrize(
        "files", [[], [{"path": "private.gcode"}]], ids=["empty", "populated"]
    )
    @pytest.mark.asyncio
    async def test_rejects_an_unconfirmed_inventory(
        self, status: int, files: list[dict[str, str]]
    ) -> None:
        client = _client(
            lambda _request: httpx.Response(status, json={"result": files})
        )
        try:
            with pytest.raises(MoonrakerError) as error:
                await client.list_files()
            assert error.value.invalid_response
            assert getattr(error.value, "code", None) == "provider_invalid_response"
            assert "private.gcode" not in str(error.value)
        finally:
            await client.aclose()

    @pytest.mark.parametrize("status", [401, 403])
    @pytest.mark.asyncio
    async def test_preserves_authentication_failure_status(self, status: int) -> None:
        client = _client(lambda _request: httpx.Response(status, json={"result": []}))
        try:
            with pytest.raises(MoonrakerError) as error:
                await client.list_files()
            assert error.value.status_code == status
            assert not error.value.invalid_response
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    async def test_preserves_transport_failure(self) -> None:
        def offline(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("offline", request=request)

        client = _client(offline)
        try:
            with pytest.raises(MoonrakerError) as error:
                await client.list_files()
            assert error.value.status_code is None
            assert not error.value.invalid_response
            assert isinstance(error.value.__cause__, httpx.ConnectError)
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    async def test_returns_the_reported_files(self) -> None:
        client = _client(
            lambda _request: httpx.Response(
                200, json={"result": [{"path": "cube.gcode"}]}
            )
        )
        try:
            assert await client.list_files() == [{"path": "cube.gcode"}]
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    async def test_accepts_a_confirmed_empty_inventory(self) -> None:
        client = _client(lambda _request: httpx.Response(200, json={"result": []}))
        try:
            assert await client.list_files() == []
        finally:
            await client.aclose()

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param({}, id="missing"),
            pytest.param({"result": None}, id="null"),
            pytest.param({"result": {}}, id="object"),
            pytest.param({"result": [], "error": {}}, id="error"),
            pytest.param({"result": ["file.gcode"]}, id="string"),
            pytest.param({"result": [{"path": "ok.gcode"}, {}]}, id="incomplete"),
            pytest.param({"result": [{"path": 3}]}, id="number"),
            pytest.param({"result": [{"path": " / "}]}, id="blank"),
        ],
    )
    @pytest.mark.asyncio
    async def test_rejects_an_incomplete_inventory(self, body: object) -> None:
        client = _client(lambda _request: httpx.Response(200, json=body))
        try:
            with pytest.raises(MoonrakerError) as error:
                await client.list_files()
            assert error.value.invalid_response
        finally:
            await client.aclose()


class TestDeleteFile:
    @pytest.mark.asyncio
    async def test_encodes_each_path_segment_separately(self) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.raw_path.decode())
            return httpx.Response(200, json={"result": "ok"})

        client = _client(handler)
        try:
            await client.delete_file("folder/my part.gcode")
        finally:
            await client.aclose()

        # Per-segment: the slash stays a separator and the space does not turn
        # the filename into two directories.
        assert seen == ["/server/files/gcodes/folder/my%20part.gcode"]


class TestUploadGcode:
    @pytest.mark.asyncio
    async def test_posts_the_file_to_the_gcodes_root(self, tmp_path: Path) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"result": "ok"})

        source = tmp_path / "cube.gcode"
        source.write_text("G28\n")
        client = _client(handler)
        try:
            assert await client.upload(source, "cube.gcode") == {"result": "ok"}
        finally:
            await client.aclose()

        assert seen[0].url.path == "/server/files/upload"
        assert b'name="print"\r\n\r\nfalse' in seen[0].content

    @pytest.mark.asyncio
    async def test_asks_the_printer_to_start_when_told_to(self, tmp_path: Path) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"result": "ok"})

        source = tmp_path / "cube.gcode"
        source.write_text("G28\n")
        client = _client(handler)
        try:
            await client.upload_gcode(source, "cube.gcode", start_print=True)
        finally:
            await client.aclose()

        assert b'name="print"\r\n\r\ntrue' in seen[0].content

    @pytest.mark.asyncio
    async def test_reports_a_transport_failure_during_upload(
        self, tmp_path: Path
    ) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            raise httpx.WriteError("connection reset")

        source = tmp_path / "cube.gcode"
        source.write_text("G28\n")
        client = _client(handler)
        try:
            # A reset mid-upload is the common failure on a busy printer, and it
            # must be distinguishable from a rejection.
            with pytest.raises(MoonrakerError, match="upload transport error"):
                await client.upload(source, "cube.gcode")
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    async def test_reports_a_rejected_upload_with_its_status(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "cube.gcode"
        source.write_text("G28\n")
        client = _client(lambda _request: httpx.Response(507, text="disk full"))
        try:
            with pytest.raises(MoonrakerError, match="upload failed 507: disk full"):
                await client.upload(source, "cube.gcode")
        finally:
            await client.aclose()


class TestPrintActions:
    @pytest.mark.parametrize(
        ("call", "method", "path"),
        [
            pytest.param("start", "POST", "/printer/print/start", id="start"),
            pytest.param("pause", "POST", "/printer/print/pause", id="pause"),
            pytest.param("resume", "POST", "/printer/print/resume", id="resume"),
            pytest.param("cancel", "POST", "/printer/print/cancel", id="cancel"),
        ],
    )
    @pytest.mark.asyncio
    async def test_uses_the_documented_endpoint(
        self, call: str, method: str, path: str
    ) -> None:
        seen: list[tuple[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((request.method, request.url.path))
            return httpx.Response(200, json={"result": "ok"})

        client = _client(handler)
        target = getattr(client, call)
        try:
            await (target("folder/cube.gcode") if call == "start" else target())
        finally:
            await client.aclose()

        assert seen == [(method, path)]

    @pytest.mark.asyncio
    async def test_names_the_file_to_print_as_a_query_parameter(self) -> None:
        seen: list[httpx.URL] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url)
            return httpx.Response(200, json={"result": "ok"})

        client = _client(handler)
        try:
            await client.start_print("folder/cube.gcode")
        finally:
            await client.aclose()

        assert seen[0].params["filename"] == "folder/cube.gcode"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "reply",
        [
            pytest.param(
                httpx.Response(200, text="<html>Proxy reply</html>"), id="html"
            ),
            pytest.param(httpx.Response(500), id="server-error"),
            pytest.param(httpx.Response(503), id="unavailable"),
            pytest.param(httpx.Response(502), id="bad-gateway"),
            pytest.param(httpx.Response(504), id="gateway-timeout"),
            pytest.param(httpx.Response(204), id="empty"),
            pytest.param(httpx.Response(200, text="ok"), id="plain-ok"),
            pytest.param(httpx.Response(200, json="ok"), id="json-scalar"),
            pytest.param(httpx.Response(200, json=["ok"]), id="json-list"),
            pytest.param(httpx.Response(200, json={}), id="missing-result"),
            pytest.param(httpx.Response(200, json={"result": True}), id="boolean"),
            pytest.param(
                httpx.Response(200, json={"result": {"status": "ok"}}),
                id="object-result",
            ),
            pytest.param(httpx.Response(200, json={"result": "OK"}), id="wrong-result"),
            pytest.param(
                httpx.Response(200, json={"error": {"message": "printer failed"}}),
                id="error",
            ),
            pytest.param(
                httpx.Response(200, json={"result": "ok", "error": None}),
                id="conflicting",
            ),
        ],
    )
    async def test_requires_an_unambiguous_json_start_receipt(
        self, reply: httpx.Response
    ) -> None:
        client = _client(lambda _request: reply)
        try:
            with pytest.raises(MoonrakerError) as failure:
                await client.start_print("cube.gcode")
        finally:
            await client.aclose()

        assert getattr(failure.value, "code", None) == "dispatch_outcome_unknown"
        assert str(failure.value) == "dispatch_outcome_unknown"

    @pytest.mark.asyncio
    async def test_returns_the_documented_start_receipt(self) -> None:
        receipt = {"result": "ok"}
        client = _client(lambda _request: httpx.Response(200, json=receipt))
        try:
            assert await client.start_print("cube.gcode") == receipt
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "fault",
        [
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.PoolTimeout,
            httpx.ProxyError,
            httpx.UnsupportedProtocol,
            httpx.LocalProtocolError,
        ],
        ids=lambda fault: fault.__name__,
    )
    async def test_preserves_failures_before_start_delivery(
        self, fault: type[httpx.RequestError]
    ) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            raise fault("not sent")

        client = _client(handler)
        try:
            with pytest.raises(
                MoonrakerError, match="transport error: not sent"
            ) as failure:
                await client.start("cube.gcode")
        finally:
            await client.aclose()

        assert getattr(failure.value, "code", None) != "dispatch_outcome_unknown"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "fault",
        [
            httpx.ReadTimeout,
            httpx.WriteTimeout,
            httpx.ReadError,
            httpx.WriteError,
            httpx.CloseError,
            httpx.RemoteProtocolError,
            httpx.DecodingError,
        ],
        ids=lambda fault: fault.__name__,
    )
    async def test_lost_start_receipt_is_uncertain(
        self, fault: type[httpx.RequestError]
    ) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            raise fault("private upstream detail")

        client = _client(handler)
        try:
            with pytest.raises(MoonrakerError) as failure:
                await client.start("cube.gcode")
        finally:
            await client.aclose()

        assert getattr(failure.value, "code", None) == "dispatch_outcome_unknown"
        assert str(failure.value) == "dispatch_outcome_unknown"

    @pytest.mark.asyncio
    async def test_preserves_an_explicit_start_refusal(self) -> None:
        client = _client(lambda _request: httpx.Response(409, text="already printing"))
        try:
            with pytest.raises(
                MoonrakerError, match="moonraker 409: already printing"
            ) as failure:
                await client.start_print("cube.gcode")
        finally:
            await client.aclose()

        assert failure.value.status_code == 409
        assert getattr(failure.value, "code", None) != "dispatch_outcome_unknown"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("shown", "code"),
        [
            pytest.param(
                {"state": "printing", "filename": "other.gcode"},
                "printer_busy",
                id="another-file",
            ),
            pytest.param(
                {"state": "printing", "filename": "cube.gcode"},
                "dispatch_outcome_unknown",
                id="our-file",
            ),
            pytest.param(
                {"state": "printing", "filename": "/Cube.gcode"},
                "dispatch_outcome_unknown",
                id="our-file-spelled-otherwise",
            ),
            pytest.param(
                {"state": "standby", "filename": "other.gcode"},
                "dispatch_outcome_unknown",
                id="nothing-prints",
            ),
            pytest.param(
                {"state": "printing", "filename": ""},
                "dispatch_outcome_unknown",
                id="no-filename",
            ),
            pytest.param(
                None, "dispatch_outcome_unknown", id="the-printer-does-not-say"
            ),
        ],
    )
    @pytest.mark.parametrize(
        "message",
        [
            pytest.param("SD busy", id="moonraker-0.9"),
            pytest.param(
                "{'error': 'WebRequestError', 'message': 'SD busy'}",
                id="moonraker-0.8",
            ),
        ],
    )
    async def test_sd_busy_proves_no_start_only_while_another_file_prints(
        self, message: str, shown: dict[str, str] | None, code: str
    ) -> None:
        """A macro can start our file and have its own resume refused."""
        busy = {"error": {"code": 400, "message": message, "traceback": ""}}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/printer/print/start":
                return httpx.Response(400, json=busy)
            if shown is None:
                return httpx.Response(503)
            return httpx.Response(
                200, json={"result": {"status": {"print_stats": shown}}}
            )

        client = _client(handler)
        try:
            with pytest.raises(MoonrakerError) as failure:
                await client.start_print("cube.gcode")
        finally:
            await client.aclose()

        assert getattr(failure.value, "code", None) == code

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "message", ["Invented late start text", "SD busy"], ids=["timeout", "sd-busy"]
    )
    async def test_a_rinkhals_400_leaves_the_start_uncertain(
        self, message: str
    ) -> None:
        """Rinkhals gives up waiting after it has passed the start on."""
        asked: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            asked.append(request.url.path)
            return httpx.Response(
                400, json={"error": {"code": 400, "message": message}}
            )

        client = _client(handler, variant="anycubic_rinkhals")
        try:
            with pytest.raises(MoonrakerError) as failure:
                await client.start_print("cube.gcode")
        finally:
            await client.aclose()

        assert getattr(failure.value, "code", None) == "dispatch_outcome_unknown"
        assert asked == ["/printer/print/start"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [401, 403, 404])
    async def test_rinkhals_can_still_refuse_a_start(self, status: int) -> None:
        client = _client(
            lambda _request: httpx.Response(status, text="refused"),
            variant="anycubic_rinkhals",
        )
        try:
            with pytest.raises(MoonrakerError, match="refused") as failure:
                await client.start_print("cube.gcode")
        finally:
            await client.aclose()

        assert failure.value.status_code == status
        assert getattr(failure.value, "code", None) is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("variant", [None, "qidi", "creality_k2"])
    async def test_leaves_another_refusal_as_klipper_words_it(
        self, variant: str | None
    ) -> None:
        body = {"error": {"code": 400, "message": "Unable to open file"}}
        client = _client(
            lambda _request: httpx.Response(400, json=body), variant=variant
        )
        try:
            with pytest.raises(MoonrakerError, match="Unable to open file") as failure:
                await client.start_print("cube.gcode")
        finally:
            await client.aclose()

        assert getattr(failure.value, "code", None) is None

    @pytest.mark.asyncio
    async def test_sends_a_gcode_script_verbatim(self) -> None:
        seen: list[httpx.URL] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url)
            return httpx.Response(200, json={"result": "ok"})

        client = _client(handler)
        try:
            await client.run_gcode("SET_HEATER_TEMPERATURE HEATER=extruder TARGET=0")
        finally:
            await client.aclose()

        assert (
            seen[0].params["script"]
            == "SET_HEATER_TEMPERATURE HEATER=extruder TARGET=0"
        )

    @pytest.mark.parametrize(
        "body",
        [
            b"[]",
            b"<html>Bad gateway</html>",
            b'{"error": "failed"}',
            b'{"result": null}',
        ],
    )
    @pytest.mark.asyncio
    async def test_rejects_malformed_gcode_receipt(self, body: bytes) -> None:
        client = _client(lambda _request: httpx.Response(200, content=body))
        try:
            with pytest.raises(
                MoonrakerError, match="expected a JSON object|no G-code receipt"
            ):
                await client.run_gcode("G28")
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    async def test_accepts_bare_ok_gcode_receipt(self) -> None:
        client = _client(lambda _request: httpx.Response(200, text="OK"))
        try:
            assert await client.run_gcode("G28") == {"raw": "OK"}
        finally:
            await client.aclose()


_PRINT_COMMANDS = ("pause", "resume", "cancel")


def _slow_macro(seconds: float, sent: list[str]) -> Any:
    """Answer when the macro ends, or let the caller's own deadline pass first."""

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.path)
        if request.extensions["timeout"]["read"] < seconds:
            raise httpx.ReadTimeout("no answer yet")
        return httpx.Response(200, json={"result": "ok"})

    return handler


class _HeldMacro:
    """A printer whose print commands answer only when the test lets them."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.received = asyncio.Event()
        self.finish = asyncio.Event()

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(request.url.path)
        if request.url.path.startswith("/printer/print/"):
            self.received.set()
            await self.finish.wait()
        return httpx.Response(200, json={"result": "ok"})


class TestPrintCommands:
    """Pausing, resuming and cancelling answer when the printer's macro ends."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("command", _PRINT_COMMANDS)
    async def test_waits_for_a_macro_that_purges_before_it_answers(
        self, command: str
    ) -> None:
        sent: list[str] = []
        client = _client(_slow_macro(70, sent))
        try:
            assert await getattr(client, command)() == {"result": "ok"}
        finally:
            await client.aclose()

        assert sent == [f"/printer/print/{command}"]

    @pytest.mark.asyncio
    async def test_gives_up_soon_on_a_printer_that_does_not_connect(self) -> None:
        deadlines: list[dict[str, float]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            deadlines.append(request.extensions["timeout"])
            return httpx.Response(200, json={"result": "ok"})

        client = _client(handler)
        try:
            await client.resume()
        finally:
            await client.aclose()

        assert deadlines[0]["connect"] == client.timeout

    @pytest.mark.asyncio
    @pytest.mark.parametrize("command", _PRINT_COMMANDS)
    async def test_a_macro_past_the_deadline_is_unconfirmed(self, command: str) -> None:
        sent: list[str] = []
        client = _client(_slow_macro(10_000, sent))
        try:
            with pytest.raises(MoonrakerError) as failure:
                await getattr(client, command)()
        finally:
            await client.aclose()

        assert getattr(failure.value, "code", None) == "printer_command_unconfirmed"
        assert str(failure.value) == "printer_command_unconfirmed"
        assert sent == [f"/printer/print/{command}"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "reply",
        [
            pytest.param(httpx.Response(502), id="bad-gateway"),
            pytest.param(httpx.Response(503), id="klipper-went-away"),
            pytest.param(httpx.Response(504), id="gateway-timeout"),
            pytest.param(httpx.Response(200, json=["ok"]), id="not-an-object"),
        ],
    )
    async def test_an_answer_that_settles_nothing_is_unconfirmed(
        self, reply: httpx.Response
    ) -> None:
        client = _client(lambda _request: reply)
        try:
            with pytest.raises(MoonrakerError) as failure:
                await client.resume()
        finally:
            await client.aclose()

        assert getattr(failure.value, "code", None) == "printer_command_unconfirmed"

    @pytest.mark.asyncio
    async def test_a_command_that_never_left_can_be_sent_again(self) -> None:
        replies = iter(
            [httpx.ConnectError("not sent"), httpx.Response(200, json={"result": "ok"})]
        )

        def handler(_request: httpx.Request) -> httpx.Response:
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply

        client = _client(handler)
        try:
            with pytest.raises(MoonrakerError, match="not sent") as failure:
                await client.resume()
            assert getattr(failure.value, "code", None) is None
            assert await client.resume() == {"result": "ok"}
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    async def test_keeps_the_words_of_a_refusal(self) -> None:
        body = {"error": {"code": 400, "message": "No print to resume"}}
        client = _client(lambda _request: httpx.Response(400, json=body))
        try:
            with pytest.raises(MoonrakerError, match="No print to resume") as failure:
                await client.resume()
        finally:
            await client.aclose()

        assert getattr(failure.value, "code", None) is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("first", _PRINT_COMMANDS)
    @pytest.mark.parametrize("second", _PRINT_COMMANDS)
    async def test_refuses_another_print_command_until_the_first_ends(
        self, first: str, second: str
    ) -> None:
        macro = _HeldMacro()
        client, another_page = _client(macro), _client(macro)
        try:
            running = asyncio.create_task(getattr(client, first)())
            await macro.received.wait()
            with pytest.raises(MoonrakerError) as refusal:
                await getattr(another_page, second)()
            sent_meanwhile = list(macro.sent)
            macro.finish.set()
            await running
            await getattr(another_page, second)()
        finally:
            await client.aclose()
            await another_page.aclose()

        assert getattr(refusal.value, "code", None) == "printer_command_in_progress"
        assert sent_meanwhile == [f"/printer/print/{first}"]
        assert macro.sent == [f"/printer/print/{first}", f"/printer/print/{second}"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "command",
        [
            pytest.param(lambda client: client.run_gcode("M104 S0"), id="gcode"),
            pytest.param(lambda client: client.home((MotionAxis.X,)), id="home"),
            pytest.param(
                lambda client: client.tune(TuningControl.SPEED, 100), id="tune"
            ),
        ],
    )
    async def test_refuses_other_controls_while_a_print_command_runs(
        self, command: Any
    ) -> None:
        macro = _HeldMacro()
        client = _client(macro)
        try:
            running = asyncio.create_task(client.resume())
            await macro.received.wait()
            with pytest.raises(MoonrakerError) as refusal:
                await command(client)
            macro.finish.set()
            await running
        finally:
            await client.aclose()

        assert getattr(refusal.value, "code", None) == "printer_command_in_progress"
        assert macro.sent == ["/printer/print/resume"]

    @pytest.mark.asyncio
    async def test_a_start_meanwhile_is_refused_as_busy(self) -> None:
        macro = _HeldMacro()
        client = _client(macro)
        try:
            running = asyncio.create_task(client.cancel())
            await macro.received.wait()
            with pytest.raises(MoonrakerError) as refusal:
                await client.start("next.gcode")
            macro.finish.set()
            await running
        finally:
            await client.aclose()

        assert getattr(refusal.value, "code", None) == "printer_busy"
        assert macro.sent == ["/printer/print/cancel"]

    @pytest.mark.asyncio
    async def test_a_caller_that_gives_up_leaves_the_macro_running(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = SimpleNamespace(monotonic=lambda: 1000.0)
        monkeypatch.setattr(moonraker, "time", clock)
        monkeypatch.setattr(moonraker, "_PRINT_COMMANDS_RUNNING", {})
        macro = _HeldMacro()
        client = _client(macro)
        try:
            caller = asyncio.create_task(client.cancel())
            await macro.received.wait()
            caller.cancel()
            with pytest.raises(asyncio.CancelledError):
                await caller
            with pytest.raises(MoonrakerError) as refusal:
                await client.home((MotionAxis.X,))
            with pytest.raises(MoonrakerError) as start:
                await client.start("next.gcode")
            with pytest.raises(MachineControlError) as measurement:
                await client.measure_bed()
            clock.monotonic = lambda: 1120.0
            assert await client.run_gcode("M105") == {"result": "ok"}
        finally:
            await client.aclose()

        assert getattr(refusal.value, "code", None) == "printer_command_in_progress"
        assert getattr(start.value, "code", None) == "printer_busy"
        assert measurement.value.reason is MachineControlConflict.BUSY
        assert macro.sent == ["/printer/print/cancel", "/printer/gcode/script"]

    @pytest.mark.asyncio
    async def test_a_caller_that_gives_up_before_its_turn_holds_nothing(self) -> None:
        macro = _HeldMacro()
        client = _client(macro)
        try:
            async with client._command_lock():
                with pytest.raises(TimeoutError):
                    async with asyncio.timeout(0.05):
                        await client.cancel()
            assert await client.run_gcode("M105") == {"result": "ok"}
        finally:
            await client.aclose()

        assert macro.sent == ["/printer/gcode/script"]

    @pytest.mark.asyncio
    async def test_a_command_in_flight_holds_no_other_printer(self) -> None:
        macro = _HeldMacro()
        client = _client(macro)
        neighbour = MoonrakerClient(
            MoonrakerConfig("http://neighbour.local:7125", API_KEY),
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _request: httpx.Response(200, json={"result": "ok"})
                )
            ),
        )
        try:
            running = asyncio.create_task(client.resume())
            await macro.received.wait()
            assert await neighbour.pause() == {"result": "ok"}
            macro.finish.set()
            await running
        finally:
            await client.aclose()
            await neighbour.aclose()

    @pytest.mark.asyncio
    async def test_emergency_stop_does_not_wait(self) -> None:
        macro = _HeldMacro()
        client = _client(macro)
        try:
            running = asyncio.create_task(client.resume())
            await macro.received.wait()
            assert await client.emergency_stop() == {"result": "ok"}
            macro.finish.set()
            await running
        finally:
            await client.aclose()

        assert macro.sent == ["/printer/print/resume", "/printer/emergency_stop"]


def _controller(variant: str | None = None):
    """Expose the controller's wire status and capture commands it receives."""
    status = {
        "print_stats": {"state": "standby"},
        "webhooks": {"state": "ready"},
        "idle_timeout": {"state": "Ready"},
        "toolhead": {
            "homed_axes": "xyz",
            "position": [20, 30, 40],
            "axis_minimum": [0, 0, 0],
            "axis_maximum": [200, 200, 200],
            "extruder": "extruder",
        },
        "gcode_move": {
            "gcode_position": [10, 20, 30, 40],
            "absolute_coordinates": True,
            "absolute_extrude": True,
            "extrude_factor": 0.5,
            "speed_factor": 1,
        },
        "extruder": {"can_extrude": True},
        "fan": {"speed": 0.5},
    }
    commands: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"result": {"status": status}})
        commands.append(request.url.params["script"])
        return httpx.Response(200, json={"result": "ok"})

    return _client(handle, variant=variant), status, commands


@pytest.fixture
def controller():
    return _controller()


class TestHome:
    @pytest.mark.asyncio
    async def test_homes_selected_axes(self, controller):
        client, _, commands = controller
        try:
            await client.home((MotionAxis.X, MotionAxis.Z))
        finally:
            await client.aclose()
        assert commands == ["G28 X Z"]

    @pytest.mark.parametrize(
        ("object_name", "status", "reason"),
        [
            ("webhooks", {"state": "shutdown"}, MachineControlConflict.NOT_READY),
            ("print_stats", {"state": "error"}, MachineControlConflict.UNAVAILABLE),
            ("print_stats", {"state": "printing"}, MachineControlConflict.BUSY),
            ("idle_timeout", {"state": "Printing"}, MachineControlConflict.BUSY),
            ("idle_timeout", None, MachineControlConflict.UNAVAILABLE),
        ],
    )
    @pytest.mark.asyncio
    async def test_refuses_when_idle_motion_is_unavailable(
        self, controller, object_name, status, reason
    ):
        client, report, commands = controller
        report[object_name] = status
        try:
            with pytest.raises(MachineControlError) as error:
                await client.home((MotionAxis.X,))
        finally:
            await client.aclose()
        assert error.value.reason is reason
        assert commands == []

    @pytest.mark.asyncio
    async def test_refuses_a_malformed_state_envelope(self):
        client = _client(lambda _: httpx.Response(200, json={"result": {"status": []}}))
        try:
            with pytest.raises(
                MachineControlError, match="machine_control_unavailable"
            ):
                await client.home((MotionAxis.X,))
        finally:
            await client.aclose()


class TestJog:
    @pytest.mark.parametrize(
        ("absolute", "script"), [(True, "G1 X12"), (False, "G1 X2")]
    )
    @pytest.mark.asyncio
    async def test_moves_in_the_current_coordinate_mode(
        self, controller, absolute, script
    ):
        client, status, commands = controller
        status["gcode_move"]["absolute_coordinates"] = absolute
        try:
            await client.jog(MotionAxis.X, 2)
        finally:
            await client.aclose()
        assert commands == [script]

    @pytest.mark.asyncio
    async def test_defers_bounds_to_the_controller_when_neither_limit_is_reported(
        self, controller
    ):
        client, status, commands = controller
        del status["toolhead"]["axis_minimum"]
        del status["toolhead"]["axis_maximum"]
        try:
            await client.jog(MotionAxis.X, -2)
        finally:
            await client.aclose()
        assert commands == ["G1 X8"]

    @pytest.mark.parametrize(
        ("object_name", "field", "value", "reason"),
        [
            ("toolhead", "homed_axes", None, MachineControlConflict.UNAVAILABLE),
            ("toolhead", "homed_axes", "yz", MachineControlConflict.AXIS_NOT_HOMED),
            ("toolhead", "axis_minimum", [], MachineControlConflict.UNAVAILABLE),
            (
                "toolhead",
                "position",
                [199, 30, 40],
                MachineControlConflict.OUT_OF_BOUNDS,
            ),
            (
                "gcode_move",
                "absolute_coordinates",
                None,
                MachineControlConflict.UNAVAILABLE,
            ),
            ("gcode_move", "gcode_position", None, MachineControlConflict.UNAVAILABLE),
        ],
    )
    @pytest.mark.asyncio
    async def test_rejects_an_unsafe_move(
        self, controller, object_name, field, value, reason
    ):
        client, status, commands = controller
        status[object_name][field] = value
        try:
            with pytest.raises(MachineControlError) as error:
                await client.jog(MotionAxis.X, 2)
        finally:
            await client.aclose()
        assert error.value.reason is reason
        assert commands == []

    @pytest.mark.parametrize("distance", [0, 11])
    @pytest.mark.asyncio
    async def test_rejects_distance_outside_the_jog_limit(self, controller, distance):
        client, _, commands = controller
        try:
            with pytest.raises(ValueError, match="Jog distance"):
                await client.jog(MotionAxis.X, distance)
        finally:
            await client.aclose()
        assert commands == []


class TestExtrude:
    @pytest.mark.parametrize(
        ("absolute_coordinates", "absolute_extrude", "script"),
        [(True, True, "G1 E44"), (True, False, "G1 E4"), (False, True, "G1 E4")],
    )
    @pytest.mark.asyncio
    async def test_compensates_for_the_current_flow_multiplier(
        self, controller, absolute_coordinates, absolute_extrude, script
    ):
        client, status, commands = controller
        status["gcode_move"].update(
            absolute_coordinates=absolute_coordinates,
            absolute_extrude=absolute_extrude,
        )
        try:
            await client.extrude(2)
        finally:
            await client.aclose()
        assert commands == [script]

    @pytest.mark.parametrize(
        ("object_name", "field", "value", "reason"),
        [
            ("toolhead", "extruder", "extruder1", MachineControlConflict.UNAVAILABLE),
            ("extruder", "can_extrude", None, MachineControlConflict.UNAVAILABLE),
            ("extruder", "can_extrude", False, MachineControlConflict.COLD_EXTRUDER),
            (
                "gcode_move",
                "absolute_coordinates",
                None,
                MachineControlConflict.UNAVAILABLE,
            ),
            (
                "gcode_move",
                "absolute_extrude",
                None,
                MachineControlConflict.UNAVAILABLE,
            ),
            ("gcode_move", "extrude_factor", None, MachineControlConflict.UNAVAILABLE),
            ("gcode_move", "extrude_factor", 0, MachineControlConflict.UNAVAILABLE),
            (
                "gcode_move",
                "extrude_factor",
                1e-310,
                MachineControlConflict.UNAVAILABLE,
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_refuses_when_extrusion_is_unsafe(
        self, controller, object_name, field, value, reason
    ):
        client, status, commands = controller
        status[object_name][field] = value
        try:
            with pytest.raises(MachineControlError) as error:
                await client.extrude(2)
        finally:
            await client.aclose()
        assert error.value.reason is reason
        assert commands == []

    @pytest.mark.asyncio
    async def test_enforces_the_extrusion_limit(self, controller):
        client, _, commands = controller
        try:
            with pytest.raises(ValueError, match="Extrusion distance"):
                await client.extrude(51)
        finally:
            await client.aclose()
        assert commands == []


class TestTune:
    @pytest.mark.parametrize(
        ("control", "percent", "script"),
        [
            (TuningControl.FAN, 50, "M106 S127.5"),
            (TuningControl.SPEED, 110, "M220 S110"),
            (TuningControl.FLOW, 90, "M221 S90"),
        ],
    )
    @pytest.mark.asyncio
    async def test_applies_an_override_during_a_print(
        self, controller, control, percent, script
    ):
        client, status, commands = controller
        status["print_stats"]["state"] = "printing"
        try:
            await client.tune(control, percent)
        finally:
            await client.aclose()
        assert commands == [script]

    @pytest.mark.parametrize(
        ("variant", "fan"),
        [
            ("creality_k2", {"output_pin fan0": {"value": 0.5}}),
            ("sovol_sv08", {"fan_generic fan0": {"speed": 0.5}}),
        ],
        ids=["k2", "sv08"],
    )
    @pytest.mark.asyncio
    async def test_sets_the_part_fan_a_preset_reads_under_another_name(
        self, variant, fan
    ):
        client, status, commands = _controller(variant)
        del status["fan"]
        status.update(fan)
        try:
            await client.tune(TuningControl.FAN, 50)
        finally:
            await client.aclose()
        assert commands == ["M106 S127.5"]

    @pytest.mark.parametrize(
        ("control", "object_name", "field", "value", "reason"),
        [
            (
                TuningControl.FAN,
                "fan",
                "speed",
                None,
                MachineControlConflict.FAN_UNAVAILABLE,
            ),
            (
                TuningControl.FAN,
                "fan",
                "speed",
                2,
                MachineControlConflict.FAN_UNAVAILABLE,
            ),
            (
                TuningControl.SPEED,
                "gcode_move",
                "speed_factor",
                None,
                MachineControlConflict.UNAVAILABLE,
            ),
            (
                TuningControl.FLOW,
                "gcode_move",
                "extrude_factor",
                0,
                MachineControlConflict.UNAVAILABLE,
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_requires_telemetry_for_the_requested_override(
        self, controller, control, object_name, field, value, reason
    ):
        client, status, commands = controller
        status[object_name][field] = value
        try:
            with pytest.raises(MachineControlError) as error:
                await client.tune(control, 80)
        finally:
            await client.aclose()
        assert error.value.reason is reason
        assert commands == []

    @pytest.mark.parametrize(
        ("control", "percent"), [(TuningControl.FAN, 101), (TuningControl.SPEED, 49)]
    )
    @pytest.mark.asyncio
    async def test_rejects_an_override_outside_its_range(
        self, controller, control, percent
    ):
        client, _, commands = controller
        try:
            with pytest.raises(ValueError, match="percentage"):
                await client.tune(control, percent)
        finally:
            await client.aclose()
        assert commands == []


class TestMaintenanceReads:
    @pytest.mark.parametrize(
        ("method", "endpoint"),
        [
            ("console_history", "/server/gcode_store?count=100"),
            ("printer_objects", "/printer/objects/list"),
            ("temperature_store", "/server/temperature_store"),
        ],
    )
    @pytest.mark.asyncio
    async def test_requests_the_provider_read(self, method, endpoint):
        seen = []

        def handle(request):
            seen.append((request.method, request.url.raw_path.decode()))
            return httpx.Response(200, json={"result": []})

        client = _client(handle)
        try:
            await getattr(client, method)()
        finally:
            await client.aclose()
        assert seen == [("GET", endpoint)]


def _history_job(
    job_id: str = "000001",
    *,
    filename: str = "cube.gcode",
    status: str = "completed",
    start: float = 1_700_000_000.0,
    end: float | None = 1_700_000_600.0,
) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "filename": filename,
        "status": status,
        "start_time": start,
        "end_time": end,
        "print_duration": 540.0,
        "total_duration": 600.0,
        "filament_used": 1234.5,
        "auxiliary_data": [],
    }


def _history_client(
    jobs: list[dict[str, Any]],
    *,
    total: object = 7,
    seen: list[httpx.URL] | None = None,
) -> MoonrakerClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request.url)
        if request.url.path == "/server/history/totals":
            if total is None:
                return httpx.Response(404, text="history disabled")
            payload = {"result": {"job_totals": {"total_jobs": total}}}
            return httpx.Response(200, content=json.dumps(payload))
        return httpx.Response(200, json={"result": {"count": len(jobs), "jobs": jobs}})

    return _client(handler)


class TestLastRun:
    """What the printer had printed last, asked just before a start."""

    @staticmethod
    def _printer(history: httpx.Response, **shown: Any) -> MoonrakerClient:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/server/history/list":
                return history
            return httpx.Response(
                200, json={"result": {"status": {"print_stats": shown}}}
            )

        return _client(handler)

    @pytest.mark.asyncio
    async def test_the_history_names_a_run_the_status_no_longer_shows(self) -> None:
        """A Klipper restart empties ``print_stats``."""
        history = httpx.Response(200, json={"result": {"jobs": [_history_job()]}})
        client = self._printer(history, state="standby", filename="")

        assert await client.last_run() == LastRun(
            "standby", None, "000001", 1_700_000_000.0
        )

    @pytest.mark.asyncio
    async def test_a_new_printer_says_that_its_history_is_empty(self) -> None:
        history = httpx.Response(200, json={"result": {"jobs": []}})
        client = self._printer(history, state="standby", filename="")

        assert await client.last_run() == LastRun("standby", None, history_empty=True)

    @pytest.mark.parametrize(
        "history",
        [
            pytest.param(httpx.Response(404, text="disabled"), id="disabled"),
            pytest.param(httpx.Response(200, json={"result": None}), id="malformed"),
        ],
    )
    @pytest.mark.asyncio
    async def test_an_unreadable_history_leaves_what_the_status_shows(
        self, history: httpx.Response
    ) -> None:
        client = self._printer(history, state="Complete", filename="cube.gcode")

        assert await client.last_run() == LastRun("complete", "cube.gcode")

    @pytest.mark.asyncio
    async def test_a_slow_history_does_not_hide_a_paused_print(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/server/history/list":
                await asyncio.Event().wait()
            stats = {"state": "paused", "filename": "cube.gcode"}
            return httpx.Response(
                200, json={"result": {"status": {"print_stats": stats}}}
            )

        monkeypatch.setattr(moonraker, "_LAST_RUN_HISTORY_TIMEOUT", 0.01)

        assert await _client(handler).last_run() == LastRun("paused", "cube.gcode")

    @pytest.mark.parametrize("klipper", ["startup", "shutdown", "error"])
    @pytest.mark.parametrize("state", ["standby", "complete", "error", "paused"])
    @pytest.mark.asyncio
    async def test_a_klipper_that_is_not_ready_shows_no_print_state(
        self, klipper: str, state: str
    ) -> None:
        """``print_stats`` alone would let a start through."""

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/server/history/list":
                return httpx.Response(200, json={"result": {"jobs": []}})
            shown = {
                "print_stats": {"state": state, "filename": "cube.gcode"},
                "webhooks": {"state": klipper},
            }
            asked = {name: shown[name] for name in request.url.params}
            return httpx.Response(200, json={"result": {"status": asked}})

        assert (await _client(handler).last_run()).state == "not_ready"

    @pytest.mark.parametrize("state", ["printing", "paused"])
    @pytest.mark.asyncio
    async def test_an_unfinished_print_is_answered_without_its_history(
        self, state: str
    ) -> None:
        asked: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            asked.append(request.url.path)
            stats = {"state": state, "filename": "cube.gcode"}
            return httpx.Response(
                200, json={"result": {"status": {"print_stats": stats}}}
            )

        assert await _client(handler).last_run() == LastRun(state, "cube.gcode")
        assert asked == ["/printer/objects/query"]


class TestPrintHistory:
    @pytest.mark.asyncio
    async def test_reads_finished_runs_oldest_first_after_the_cursor(self) -> None:
        seen: list[httpx.URL] = []
        since = datetime(2023, 11, 14, tzinfo=UTC)
        client = _history_client(
            [
                _history_job("000002", start=1_700_001_000.0, end=1_700_001_500.0),
                _history_job("000001"),
            ],
            seen=seen,
        )
        try:
            page = await client.print_history(since=since, limit=50)
        finally:
            await client.aclose()

        listing = next(url for url in seen if url.path == "/server/history/list")
        assert listing.params["order"] == "asc"
        assert listing.params["limit"] == "50"
        assert float(listing.params["since"]) == since.timestamp()
        # Sorted even when the server answers out of order.
        assert [run.run_id for run in page.runs] == ["000001", "000002"]
        first = page.runs[0]
        assert first.outcome is RunOutcome.COMPLETED
        assert first.started_at == datetime.fromtimestamp(1_700_000_000, tz=UTC)
        assert first.print_duration_s == 540.0
        assert first.filament_used_mm == 1234.5
        assert page.complete is True
        assert page.total_runs == 7

    @pytest.mark.parametrize(
        ("total", "expected"),
        [
            pytest.param(7.0, 7, id="sv06-ace"),
            pytest.param(1.0, 1, id="sv06-plus-ace"),
            pytest.param(0.0, 0, id="real-zero"),
            pytest.param(0, 0, id="integer-zero"),
            pytest.param(2**31 - 1, 2**31 - 1, id="largest-persistable-total"),
        ],
    )
    @pytest.mark.asyncio
    async def test_reads_integral_job_totals(self, total: float, expected: int) -> None:
        client = _history_client([_history_job()], total=total)
        try:
            page = await client.print_history(since=None, limit=10)
        finally:
            await client.aclose()

        assert type(page.total_runs) is int
        assert page.total_runs == expected

    @pytest.mark.asyncio
    async def test_orders_jobs_by_submicrosecond_start(self) -> None:
        client = _history_client(
            [
                _history_job("00000B", start=1729927669.6087024, end=None),
                _history_job("000009", start=1729927669.6087022, end=None),
                _history_job("00000A", start=1729927669.6087022, end=None),
            ]
        )
        try:
            page = await client.print_history(since=None, limit=3)
        finally:
            await client.aclose()

        assert [run.run_id for run in page.runs] == ["000009", "00000A", "00000B"]
        assert page.runs[0].started_at.timestamp() == 1729927669.608702

    @pytest.mark.asyncio
    async def test_a_full_page_is_reported_incomplete(self) -> None:
        client = _history_client(
            [
                _history_job("000001"),
                _history_job("000002", start=1_700_001_000.0, end=None),
            ]
        )
        try:
            page = await client.print_history(since=None, limit=2)
        finally:
            await client.aclose()

        assert page.complete is False

    @pytest.mark.asyncio
    async def test_a_run_still_in_progress_is_not_reported(self) -> None:
        client = _history_client(
            [
                _history_job("000001"),
                _history_job(
                    "000002", status="in_progress", start=1_700_001_000.0, end=None
                ),
            ]
        )
        try:
            page = await client.print_history(since=None, limit=10)
        finally:
            await client.aclose()

        assert [run.run_id for run in page.runs] == ["000001"]

    @pytest.mark.asyncio
    async def test_missing_totals_do_not_fail_the_read(self) -> None:
        client = _history_client([_history_job()], total=None)
        try:
            page = await client.print_history(since=None, limit=10)
        finally:
            await client.aclose()

        assert page.total_runs is None
        assert len(page.runs) == 1

    @pytest.mark.parametrize(
        "total",
        [
            pytest.param(-1, id="negative-integer"),
            pytest.param(-1.0, id="negative-real"),
            pytest.param(2**31, id="integer-overflow"),
            pytest.param(1e30, id="real-overflow"),
            pytest.param(1.5, id="fraction"),
            pytest.param(True, id="true"),
            pytest.param(False, id="false"),
            pytest.param("7", id="numeric-string"),
            pytest.param(float("nan"), id="nan"),
            pytest.param(float("inf"), id="infinite"),
            pytest.param(float("-inf"), id="negative-infinite"),
        ],
    )
    @pytest.mark.asyncio
    async def test_ignores_invalid_job_totals(self, total: object) -> None:
        client = _history_client([_history_job()], total=total)
        try:
            page = await client.print_history(since=None, limit=10)
        finally:
            await client.aclose()

        assert page.total_runs is None
        assert [run.run_id for run in page.runs] == ["000001"]

    @pytest.mark.asyncio
    async def test_a_finished_run_without_a_start_is_refused(self) -> None:
        job = _history_job()
        job["start_time"] = None
        client = _history_client([job])
        try:
            with pytest.raises(MoonrakerError, match="no start_time"):
                await client.print_history(since=None, limit=10)
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    async def test_rejects_a_non_positive_limit(self) -> None:
        client = _history_client([])
        try:
            with pytest.raises(ValueError):
                await client.print_history(since=None, limit=0)
        finally:
            await client.aclose()


class TestHistoryOfARunningPrint:
    """Moonraker ends its history job when it stops, and Klipper prints on."""

    @staticmethod
    async def _read(
        jobs: list[dict[str, Any]], shown: dict[str, Any] | None
    ) -> list[str | None]:
        def handler(request: httpx.Request) -> httpx.Response:
            match request.url.path:
                case "/printer/objects/query" if shown is None:
                    return httpx.Response(503, text="Klippy Host not connected")
                case "/printer/objects/query":
                    return httpx.Response(200, json={"result": {"status": shown}})
                case "/server/history/totals":
                    return httpx.Response(404)
                case _:
                    return httpx.Response(200, json={"result": {"jobs": jobs}})

        client = _client(handler)
        try:
            page = await client.print_history(since=None, limit=10)
        finally:
            await client.aclose()
        return [run.run_id for run in page.runs]

    @pytest.mark.parametrize("status", ["interrupted", "server_exit"])
    @pytest.mark.parametrize("state", ["printing", "paused"])
    @pytest.mark.asyncio
    async def test_leaves_out_the_print_that_klipper_still_shows(
        self, status: str, state: str
    ) -> None:
        jobs = [
            _history_job("000001"),
            _history_job("000002", status=status, start=1_700_001_000.0, end=None),
        ]
        shown = {"print_stats": {"state": state, "filename": "cube.gcode"}}

        assert await self._read(jobs, shown) == ["000001"]

    @pytest.mark.asyncio
    async def test_leaves_it_out_while_klipper_does_not_answer(self) -> None:
        jobs = [_history_job("000002", status="interrupted", end=None)]

        assert await self._read(jobs, None) == []

    @pytest.mark.parametrize(
        "shown",
        [
            pytest.param(
                {"print_stats": {"state": "standby", "filename": ""}}, id="power-cut"
            ),
            pytest.param(
                {"print_stats": {"state": "printing", "filename": "other.gcode"}},
                id="another-file",
            ),
            pytest.param(
                {
                    "print_stats": {"state": "paused", "filename": "cube.gcode"},
                    "webhooks": {"state": "shutdown"},
                },
                id="shut-down",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_reports_a_print_that_stopped(self, shown: dict[str, Any]) -> None:
        jobs = [_history_job("000002", status="interrupted", end=None)]

        assert await self._read(jobs, shown) == ["000002"]

    @pytest.mark.asyncio
    async def test_a_reprint_does_not_hide_the_run_before_it(self) -> None:
        jobs = [
            _history_job("000002", status="interrupted", end=None),
            _history_job("000003", status="in_progress", start=1_700_001_000.0),
        ]
        shown = {"print_stats": {"state": "printing", "filename": "cube.gcode"}}

        assert await self._read(jobs, shown) == ["000002"]

    @pytest.mark.asyncio
    async def test_any_other_ending_is_final(self) -> None:
        jobs = [_history_job("000002", status="klippy_shutdown")]
        shown = {"print_stats": {"state": "printing", "filename": "cube.gcode"}}

        assert await self._read(jobs, shown) == ["000002"]


class TestOpenHistoryJob:
    """Moonraker 0.8 never closes the job of a print it lost."""

    @pytest.fixture(autouse=True)
    def _no_wait(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(moonraker, "_OPEN_JOB_RECHECK_S", 0.0)

    async def _read(
        self,
        listed: list[dict[str, Any]],
        latest: list[dict[str, Any] | None],
        *,
        state: str = "standby",
        limit: int = 10,
    ) -> list[tuple[str | None, str]]:
        answers = iter(latest)

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/server/history/totals":
                return httpx.Response(404)
            if request.url.path == "/printer/objects/query":
                shown = {"print_stats": {"state": state, "filename": ""}}
                return httpx.Response(200, json={"result": {"status": shown}})
            if request.url.params["order"] == "asc":
                return httpx.Response(200, json={"result": {"jobs": listed}})
            newest = next(answers)
            if newest is None:
                return httpx.Response(503)
            return httpx.Response(200, json={"result": {"jobs": [newest]}})

        client = _client(handler)
        try:
            page = await client.print_history(since=None, limit=limit)
        finally:
            await client.aclose()
        return [(run.run_id, run.status) for run in page.runs]

    LOST = _history_job("000002", status="in_progress", end=None)
    CLOSED = _history_job("000002")
    LATER = _history_job("000003", status="in_progress", end=None)

    @pytest.mark.asyncio
    async def test_is_over_once_klipper_rests(self) -> None:
        runs = await self._read([self.LOST], [self.LOST, self.LOST])

        assert runs == [("000002", "interrupted")]

    @pytest.mark.asyncio
    async def test_is_over_behind_a_later_job(self) -> None:
        """The later one began earlier by a clock that was set back."""
        later = {**self.LATER, "start_time": self.LOST["start_time"] - 3600}

        runs = await self._read([self.LOST, later], [later], state="printing")

        assert runs == [("000002", "interrupted")]

    @pytest.mark.asyncio
    async def test_is_over_at_the_end_of_a_page_before_a_later_job(self) -> None:
        runs = await self._read([self.LOST], [self.LATER], state="printing", limit=1)

        assert runs == [("000002", "interrupted")]

    @pytest.mark.parametrize("state", ["printing", "paused", "complete", "error"])
    @pytest.mark.asyncio
    async def test_waits_while_klipper_shows_a_print(self, state: str) -> None:
        assert await self._read([self.LOST], [self.LOST], state=state) == []

    @pytest.mark.parametrize(
        "latest",
        [
            pytest.param([LOST, CLOSED], id="closed-a-moment-later"),
            pytest.param([LATER], id="a-print-began-meanwhile"),
            pytest.param([None, None], id="history-unreadable"),
            pytest.param([LOST, None], id="history-lost"),
        ],
    )
    @pytest.mark.asyncio
    async def test_waits_for_the_next_reading(
        self, latest: list[dict[str, Any] | None]
    ) -> None:
        assert await self._read([self.LOST], latest) == []


class TestInvalidHistory:
    @pytest.mark.parametrize(
        ("result", "message"),
        [
            ({"jobs": "none"}, "expected a job list"),
            ({"jobs": ["junk"]}, "expected job objects"),
            ({"jobs": [{"status": "completed", "filename": "a.gcode"}]}, "start_time"),
        ],
    )
    @pytest.mark.asyncio
    async def test_refuses_history_it_cannot_read(
        self, result: dict[str, Any], message: str
    ) -> None:
        client = _client(lambda _r: httpx.Response(200, json={"result": result}))
        try:
            with pytest.raises(MoonrakerError, match=message):
                await client.print_history(since=None, limit=10)
        finally:
            await client.aclose()


class TestQueryStatusRunIdentity:
    @staticmethod
    def _client(
        state: str, filename: str, latest: dict[str, Any] | None
    ) -> MoonrakerClient:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/server/history/list":
                if latest is None:
                    return httpx.Response(404, text="no history component")
                return httpx.Response(200, json={"result": {"jobs": [latest]}})
            if request.url.path == "/server/spoolman/spool_id":
                return httpx.Response(200, json={"result": {"spool_id": None}})
            return httpx.Response(
                200,
                json={
                    "result": {
                        "status": {
                            "print_stats": {"state": state, "filename": filename}
                        }
                    }
                },
            )

        return _client(handler)

    @pytest.mark.asyncio
    async def test_reports_the_running_job_id(self) -> None:
        client = self._client(
            "printing",
            "cube.gcode",
            _history_job("00000A", status="in_progress", end=None),
        )
        try:
            status = await client.query_status()
        finally:
            await client.aclose()

        print_stats = status["result"]["status"]["print_stats"]
        assert print_stats["run_id"] == "00000A"
        assert print_stats["run_started_at"] == 1_700_000_000.0

    @pytest.mark.asyncio
    async def test_a_finished_job_never_names_a_new_print(self) -> None:
        # The printer reprints cube.gcode; history still names the last run.
        client = self._client("printing", "cube.gcode", _history_job("00000A"))
        try:
            status = await client.query_status()
        finally:
            await client.aclose()

        assert "run_id" not in status["result"]["status"]["print_stats"]

    @pytest.mark.asyncio
    async def test_live_status_survives_a_missing_history_component(self) -> None:
        client = self._client("printing", "cube.gcode", None)
        try:
            status = await client.query_status()
        finally:
            await client.aclose()

        assert status["result"]["status"]["print_stats"]["state"] == "printing"

    @pytest.mark.asyncio
    async def test_an_idle_printer_does_not_read_history(self) -> None:
        paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            if request.url.path == "/server/spoolman/spool_id":
                return httpx.Response(200, json={"result": {"spool_id": None}})
            status = {"print_stats": {"state": "standby", "filename": ""}}
            return httpx.Response(200, json={"result": {"status": status}})

        client = _client(handler)
        try:
            status = await client.query_status()
        finally:
            await client.aclose()

        # No file is loaded, so there is no run to name.
        assert "/server/history/list" not in paths
        assert "run_id" not in status["result"]["status"]["print_stats"]

    @pytest.mark.asyncio
    async def test_an_empty_history_names_no_run(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/server/history/list":
                return httpx.Response(200, json={"result": {"jobs": []}})
            if request.url.path == "/server/spoolman/spool_id":
                return httpx.Response(200, json={"result": {"spool_id": None}})
            status = {"print_stats": {"state": "printing", "filename": "cube.gcode"}}
            return httpx.Response(200, json={"result": {"status": status}})

        client = _client(handler)
        try:
            status = await client.query_status()
        finally:
            await client.aclose()

        assert "run_id" not in status["result"]["status"]["print_stats"]


class TestWsUrl:
    @pytest.mark.parametrize(
        ("base_url", "expected"),
        [
            pytest.param(
                "http://printer.local:7125",
                "ws://printer.local:7125/websocket",
                id="http-becomes-ws",
            ),
            pytest.param(
                "https://printer.local",
                "wss://printer.local/websocket",
                id="https-becomes-wss",
            ),
            pytest.param(
                "ws://printer.local", "ws://printer.local/websocket", id="already-ws"
            ),
        ],
    )
    def test_derives_the_websocket_url_from_the_base_url(
        self, base_url: str, expected: str
    ) -> None:
        client = MoonrakerClient(MoonrakerConfig(base_url, None))

        assert client._ws_url() == expected


class TestSubscribe:
    @pytest.mark.asyncio
    async def test_names_the_run_once_history_announces_it(self) -> None:
        stop = asyncio.Event()
        new_job = _history_job("00000B", status="in_progress", end=None)
        websocket = _FakeWebSocket(
            [
                _subscribe_result(
                    1, {"print_stats": {"state": "printing", "filename": "cube.gcode"}}
                ),
                {
                    "jsonrpc": "2.0",
                    "method": "notify_history_changed",
                    "params": [{"action": "added", "job": new_job}],
                },
            ]
        )
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None),
            websocket_connector=_connector(websocket),
            # History is unavailable at connect, so the first status names no run.
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r: httpx.Response(404))
            ),
        )
        received: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            received.append(status)
            if len(received) == 2:
                stop.set()

        await client.subscribe(on_status, stop_event=stop)
        await client.aclose()

        assert "run_id" not in received[0]["print_stats"]
        assert received[1] == {
            "print_stats": {
                "run_id": "00000B",
                "run_started_at": 1_700_000_000.0,
                "file_seconds": None,
                "file_filament_mm": None,
            }
        }

    @pytest.mark.asyncio
    async def test_names_the_run_history_already_holds_at_connect(self) -> None:
        stop = asyncio.Event()
        running = _history_job("00000C", status="in_progress", end=None)
        websocket = _FakeWebSocket(
            [
                _subscribe_result(
                    1, {"print_stats": {"state": "printing", "filename": "cube.gcode"}}
                ),
                # Malformed or repeated notifications change nothing.
                {"jsonrpc": "2.0", "method": "notify_status_update", "params": []},
                {"jsonrpc": "2.0", "method": "notify_status_update", "params": ["x"]},
                {"jsonrpc": "2.0", "method": "notify_proc_stat_update", "params": []},
                {"jsonrpc": "2.0", "method": "notify_history_changed", "params": "x"},
                {
                    "jsonrpc": "2.0",
                    "method": "notify_history_changed",
                    "params": [{"action": "added", "job": running}],
                },
                {
                    "jsonrpc": "2.0",
                    "method": "notify_status_update",
                    "params": [{"print_stats": {"state": "complete"}}],
                },
            ]
        )
        history = {"result": {"jobs": [running]}}
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None),
            websocket_connector=_connector(websocket),
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(200, json=history)
                )
            ),
        )
        received: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            received.append(status)
            if len(received) == 2:
                stop.set()

        await client.subscribe(on_status, stop_event=stop)
        await client.aclose()

        assert received[0]["print_stats"]["run_id"] == "00000C"
        assert received[1]["print_stats"]["state"] == "complete"

    @pytest.mark.asyncio
    async def test_counts_the_objects_across_the_changes_it_receives(self) -> None:
        stop = asyncio.Event()
        parts = [{"name": "A", "polygon": [[0, 0]]}, {"name": "B"}]
        websocket = _FakeWebSocket(
            [
                _subscribe_result(1, {"exclude_object": {"objects": parts}}),
                json.dumps(
                    {
                        "method": "notify_status_update",
                        "params": [{"exclude_object": {"excluded_objects": ["A"]}}, 1],
                    }
                ),
            ]
        )
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None), websocket_connector=_connector(websocket)
        )
        received: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            received.append(status)
            if len(received) == 2:
                stop.set()

        await client.subscribe(on_status, stop_event=stop)
        await client.aclose()

        assert [status["print_objects"] for status in received] == [
            {"count": 2, "skipped": 0},
            {"count": 2, "skipped": 1},
        ]

    @pytest.mark.asyncio
    async def test_subscribes_to_every_object_it_polls(self) -> None:
        stop = asyncio.Event()
        websocket = _FakeWebSocket([_subscribe_result(1, {"print_stats": {}})])
        listed = httpx.MockTransport(
            lambda _r: httpx.Response(200, json={"result": {"objects": []}})
        )
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None),
            websocket_connector=_connector(websocket),
            http_client_factory=lambda: httpx.AsyncClient(transport=listed),
        )

        async def on_status(_status: dict[str, Any]) -> None:
            stop.set()

        await client.subscribe(on_status, stop_event=stop)
        await client.aclose()

        assert websocket.sent[0]["method"] == "printer.objects.subscribe"
        assert websocket.sent[0]["params"] == {"objects": SUBSCRIPTIONS}
        objects = websocket.sent[0]["params"]["objects"]
        assert objects["temperature_sensor chamber"] == ["temperature"]
        assert objects["heater_generic chamber"] == ["temperature"]
        assert objects["fan"] == ["speed"]
        assert objects["idle_timeout"] == ["state"]

    @pytest.mark.asyncio
    async def test_identifies_itself_before_subscribing_when_a_key_is_set(self) -> None:
        stop = asyncio.Event()
        websocket = _FakeWebSocket(
            [_identify_ok(), _subscribe_result(2, {"print_stats": {}})]
        )
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, API_KEY),
            websocket_connector=_connector(websocket),
        )

        async def on_status(_status: dict[str, Any]) -> None:
            stop.set()

        await client.subscribe(on_status, stop_event=stop)
        await client.aclose()

        # A Moonraker with `api_key` set refuses a subscription from an
        # unidentified connection, and the key travels in the identify frame.
        assert websocket.sent[0]["method"] == "server.connection.identify"
        assert websocket.sent[0]["params"]["api_key"] == API_KEY
        assert websocket.sent[1]["method"] == "printer.objects.subscribe"

    @pytest.mark.asyncio
    async def test_refuses_to_subscribe_when_identify_reports_an_error(self) -> None:
        websocket = _FakeWebSocket(
            [{"jsonrpc": "2.0", "id": 1, "error": {"message": "invalid api key"}}]
        )
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, API_KEY),
            websocket_connector=_connector(websocket),
        )

        async def on_status(_status: dict[str, Any]) -> None:
            raise AssertionError("must not deliver status after a failed identify")

        # A wrong key is a configuration problem, not a transient drop: it is
        # raised rather than retried forever with a growing backoff.
        with pytest.raises(MoonrakerError, match="authentication failed: invalid"):
            await client.subscribe(on_status)
        await client.aclose()

    @pytest.mark.asyncio
    async def test_a_notice_ahead_of_the_identify_reply_is_no_refusal(self) -> None:
        """A trusted client hears notifications before it has identified itself."""
        websocket = _FakeWebSocket(
            [
                _notice("notify_proc_stat_update", {"cpu_temp": 41.5}),
                _identify_ok(1),
                _subscribe_result(2, {"print_stats": {"state": "standby"}}),
            ]
        )
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, "secret"),
            websocket_connector=_connector(websocket),
        )
        stop = asyncio.Event()

        async def on_status(_status: dict[str, Any]) -> None:
            stop.set()

        async with asyncio.timeout(5):
            await client.subscribe(on_status, stop_event=stop, reconnect=False)
        await client.aclose()

        assert [one["method"] for one in websocket.sent] == [
            "server.connection.identify",
            "printer.objects.subscribe",
        ]

    @pytest.mark.asyncio
    async def test_refuses_to_subscribe_when_identify_answers_another_request(
        self,
    ) -> None:
        websocket = _FakeWebSocket([{"jsonrpc": "2.0", "id": 99, "result": {}}])
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, API_KEY),
            websocket_connector=_connector(websocket),
        )

        async def on_status(_status: dict[str, Any]) -> None:
            raise AssertionError("must not deliver status after a failed identify")

        # An id that does not match means the frames are out of step; trusting
        # the next one would subscribe on an unidentified connection.
        with pytest.raises(MoonrakerError, match="authentication failed"):
            await client.subscribe(on_status)
        await client.aclose()

    @pytest.mark.asyncio
    async def test_delivers_a_pushed_status_update(self) -> None:
        stop = asyncio.Event()
        websocket = _FakeWebSocket(
            [
                {
                    "jsonrpc": "2.0",
                    "method": "notify_status_update",
                    "params": [{"print_stats": {"state": "printing"}}, 1.0],
                }
            ]
        )
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None), websocket_connector=_connector(websocket)
        )
        seen: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            seen.append(_printer_facts(status))
            stop.set()

        await client.subscribe(on_status, stop_event=stop)
        await client.aclose()

        # This is the steady-state message: everything after the first snapshot
        # arrives this way.
        assert seen == [{"print_stats": {"state": "printing"}}]

    @pytest.mark.asyncio
    async def test_reports_a_spool_change_as_a_material_slot_update(self) -> None:
        stop = asyncio.Event()
        websocket = _FakeWebSocket(
            [{"jsonrpc": "2.0", "method": "notify_active_spool_set", "params": [42]}]
        )
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None), websocket_connector=_connector(websocket)
        )
        seen: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            seen.append(_printer_facts(status))
            stop.set()

        await client.subscribe(on_status, stop_event=stop)
        await client.aclose()

        # The same slot shape the polling path produces, so a subscriber never
        # has to know which path delivered it.
        assert seen[0]["material_slots"][0]["external_spool_id"] == 42

    @pytest.mark.asyncio
    async def test_ignores_a_status_update_with_no_payload(self) -> None:
        stop = asyncio.Event()
        websocket = _FakeWebSocket(
            [
                {"jsonrpc": "2.0", "method": "notify_status_update", "params": []},
                {
                    "jsonrpc": "2.0",
                    "method": "notify_status_update",
                    "params": [{"print_stats": {}}],
                },
            ]
        )
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None), websocket_connector=_connector(websocket)
        )
        seen: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            seen.append(_printer_facts(status))
            stop.set()

        await client.subscribe(on_status, stop_event=stop)
        await client.aclose()

        assert seen == [{"print_stats": {}}]

    @pytest.mark.asyncio
    async def test_ignores_a_frame_that_is_not_json(self) -> None:
        stop = asyncio.Event()
        websocket = _FakeWebSocket(
            ["<html>proxy error</html>", _subscribe_result(1, {"print_stats": {}})]
        )
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None), websocket_connector=_connector(websocket)
        )
        seen: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            seen.append(_printer_facts(status))
            stop.set()

        await client.subscribe(on_status, stop_event=stop)
        await client.aclose()

        # A reverse proxy in front of the printer answers with HTML when it is
        # unhappy; one bad frame must not end the subscription.
        assert seen == [{"print_stats": {}}]

    @pytest.mark.asyncio
    async def test_ignores_a_subscribe_result_with_an_empty_status(self) -> None:
        stop = asyncio.Event()
        websocket = _FakeWebSocket(
            [
                _subscribe_result(1, {}),
                {
                    "jsonrpc": "2.0",
                    "method": "notify_status_update",
                    "params": [{"print_stats": {}}],
                },
            ]
        )
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None), websocket_connector=_connector(websocket)
        )
        seen: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            seen.append(_printer_facts(status))
            stop.set()

        await client.subscribe(on_status, stop_event=stop)
        await client.aclose()

        assert seen == [{"print_stats": {}}]

    @pytest.mark.asyncio
    async def test_pings_an_idle_connection_instead_of_dropping_it(self) -> None:
        stop = asyncio.Event()
        websocket = _FakeWebSocket([])

        async def on_status(_status: dict[str, Any]) -> None:
            raise AssertionError("no status was delivered")

        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None), websocket_connector=_connector(websocket)
        )
        task = asyncio.get_running_loop().create_task(
            client.subscribe(on_status, stop_event=stop)
        )
        async with asyncio.timeout(5):
            while websocket.pings < 1:
                await asyncio.sleep(0)
        stop.set()
        await task
        await client.aclose()

        # A printer sitting idle sends nothing for minutes; a receive timeout is
        # normal and is answered with a ping, not a reconnect.
        assert websocket.pings >= 1

    @pytest.mark.asyncio
    async def test_yields_between_pings_on_an_idle_connection(self) -> None:
        stop = asyncio.Event()
        websocket = _FakeWebSocket([])
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None), websocket_connector=_connector(websocket)
        )

        async def on_status(_status: dict[str, Any]) -> None:
            raise AssertionError("no status was delivered")

        task = asyncio.get_running_loop().create_task(
            client.subscribe(on_status, stop_event=stop)
        )
        # Several scheduler hops with the loop idle. If the receive/ping loop
        # does not yield, nothing else on this event loop ever runs again — on
        # Python 3.12+, `asyncio.wait_for` awaits the coroutine directly rather
        # than wrapping it in a task, so a `recv()` that finishes without
        # suspending stopped providing the hop this loop used to rely on. The
        # symptom was the whole suite hanging on 3.13; in production it would be
        # the API process spinning at 100% and ignoring shutdown.
        async with asyncio.timeout(5):
            while websocket.pings < 2:
                await asyncio.sleep(0)
        stop.set()
        await asyncio.wait_for(task, timeout=5.0)
        await client.aclose()

        assert websocket.pings >= 2

    @pytest.mark.asyncio
    async def test_returns_immediately_when_asked_to_stop_before_connecting(
        self,
    ) -> None:
        stop = asyncio.Event()
        stop.set()
        websocket = _FakeWebSocket([_subscribe_result(1, {"print_stats": {}})])
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None), websocket_connector=_connector(websocket)
        )

        async def on_status(_status: dict[str, Any]) -> None:
            raise AssertionError("must not connect after being asked to stop")

        await client.subscribe(on_status, stop_event=stop)
        await client.aclose()

        assert websocket.sent == []

    @pytest.mark.asyncio
    async def test_stops_backing_off_as_soon_as_it_is_asked_to_stop(self) -> None:
        stop = asyncio.Event()
        attempts: list[int] = []

        def failing_connector(*_args: object, **_kwargs: object):
            attempts.append(1)
            stop.set()
            raise OSError("connection refused")

        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None),
            websocket_connector=failing_connector,
            logger=logging.getLogger("test.moonraker"),
        )

        async def on_status(_status: dict[str, Any]) -> None:
            raise AssertionError("no connection was ever made")

        await client.subscribe(on_status, stop_event=stop)
        await client.aclose()

        # Shutdown must not have to wait out a 30-second backoff.
        assert attempts == [1]

    @pytest.mark.asyncio
    async def test_reconnects_after_a_dropped_connection(self) -> None:
        stop = asyncio.Event()
        websocket = _FakeWebSocket([_subscribe_result(1, {"print_stats": {}})])
        attempts: list[int] = []

        def flaky_connector(*args: object, **kwargs: object):
            attempts.append(1)
            if len(attempts) == 1:
                raise OSError("connection reset by peer")
            return _connector(websocket)(*args, **kwargs)

        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None), websocket_connector=flaky_connector
        )
        seen: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            seen.append(_printer_facts(status))
            stop.set()

        # Real time, not a fake clock: the one-second first backoff *is* the
        # behaviour. A websocket to a printer on a home network drops routinely,
        # and a subscription that gives up after the first drop is
        # indistinguishable from an offline printer.
        await client.subscribe(on_status, stop_event=stop)
        await client.aclose()

        assert (len(attempts), seen) == (2, [{"print_stats": {}}])


def _notice(method: str, *params: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "method": method, "params": list(params)}


_KLIPPER_LEFT = _notice("notify_klippy_disconnected")
_KLIPPER_READY = _notice("notify_klippy_ready")
_REFUSED = {
    "jsonrpc": "2.0",
    "id": 1,
    "error": {"code": 503, "message": "Klippy Host not connected"},
}


class TestKlipperRestart:
    """Moonraker keeps the WebSocket open but forgets who subscribed."""

    @staticmethod
    async def _collect(websocket: _FakeWebSocket, count: int) -> list[dict[str, Any]]:
        stop = asyncio.Event()
        known = {"result": {"objects": [], "jobs": [_history_job("00000A")]}}
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None),
            websocket_connector=_connector(websocket),
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(200, json=known)
                )
            ),
        )
        seen: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            seen.append(_printer_facts(status))
            if len(seen) == count:
                stop.set()

        async with asyncio.timeout(5):
            await client.subscribe(on_status, stop_event=stop, reconnect=False)
        await client.aclose()
        return seen

    @pytest.mark.asyncio
    async def test_subscribes_again_once_klipper_is_ready(self) -> None:
        websocket = _FakeWebSocket(
            [
                _subscribe_result(1, {"heater_bed": {"temperature": 60.0}}),
                _KLIPPER_LEFT,
                _KLIPPER_READY,
                _subscribe_result(2, {"heater_bed": {"temperature": 25.0}}),
            ]
        )

        seen = await self._collect(websocket, 2)

        assert [(one["method"], one["params"]) for one in websocket.sent] == [
            ("printer.objects.subscribe", {"objects": SUBSCRIPTIONS})
        ] * 2
        assert seen[1] == {"heater_bed": {"temperature": 25.0}}

    @pytest.mark.asyncio
    async def test_retracts_the_run_klipper_forgot(self) -> None:
        websocket = _FakeWebSocket(
            [
                _subscribe_result(
                    1, {"print_stats": {"state": "complete", "filename": "cube.gcode"}}
                ),
                _KLIPPER_LEFT,
                _KLIPPER_READY,
                _subscribe_result(
                    2, {"print_stats": {"state": "standby", "filename": ""}}
                ),
            ]
        )

        before, after = await self._collect(websocket, 2)

        assert before["print_stats"]["run_id"] == "00000A"
        assert after["print_stats"] == {
            "state": "standby",
            "filename": "",
            "run_id": None,
            "run_started_at": None,
            "file_seconds": None,
            "file_filament_mm": None,
        }

    @pytest.mark.asyncio
    async def test_drops_a_reply_from_before_the_restart(self) -> None:
        websocket = _FakeWebSocket(
            [
                _KLIPPER_LEFT,
                _KLIPPER_READY,
                _subscribe_result(1, {"heater_bed": {"temperature": 60.0}}),
                _subscribe_result(2, {"heater_bed": {"temperature": 25.0}}),
            ]
        )

        assert await self._collect(websocket, 1) == [
            {"heater_bed": {"temperature": 25.0}}
        ]

    @pytest.mark.asyncio
    async def test_a_refused_subscription_waits_for_klipper(self) -> None:
        websocket = _FakeWebSocket(
            [_REFUSED, _KLIPPER_READY, _subscribe_result(2, {"print_stats": {}})]
        )

        assert await self._collect(websocket, 1) == [{"print_stats": {}}]

    @pytest.mark.parametrize(
        ("message", "reason"),
        [
            pytest.param(_KLIPPER_LEFT, "disconnected", id="left"),
            pytest.param(_REFUSED, "Klippy Host not connected", id="refused"),
            pytest.param(
                {"jsonrpc": "2.0", "id": 1, "error": "malformed"},
                "subscription refused",
                id="refused-without-detail",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_ends_the_subscription_when_klipper_stays_away(
        self, message: dict[str, Any], reason: str
    ) -> None:
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None),
            websocket_connector=_connector(_FakeWebSocket([message])),
            klipper_restart_grace=0.0,
        )

        async def on_status(_status: dict[str, Any]) -> None:
            raise AssertionError("no status was delivered")

        with pytest.raises(MoonrakerError, match=f"klipper unavailable: {reason}"):
            async with asyncio.timeout(5):
                await client.subscribe_status(on_status)
        await client.aclose()

    @pytest.mark.asyncio
    async def test_reconnects_when_klipper_stays_away_from_a_lasting_subscriber(
        self,
    ) -> None:
        stop = asyncio.Event()
        connections = [
            _FakeWebSocket([_KLIPPER_LEFT]),
            _FakeWebSocket([_subscribe_result(2, {"print_stats": {}})]),
        ]
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None),
            websocket_connector=lambda *_args, **_kwargs: _connector(
                connections.pop(0)
            )(),
            klipper_restart_grace=0.0,
        )

        async def on_status(_status: dict[str, Any]) -> None:
            stop.set()

        async with asyncio.timeout(5):
            await client.subscribe(on_status, stop_event=stop)
        await client.aclose()

        assert connections == []


_SHUTDOWN = {"state": "shutdown", "state_message": "Shutdown due to M112 command"}
_HALTED = {"state": "error", "message": "Shutdown due to M112 command"}


class TestKlipperShutdown:
    """Klipper halts without ending its print: only ``webhooks`` tells."""

    @staticmethod
    async def _reported(
        first: dict[str, Any], *deltas: dict[str, Any]
    ) -> list[dict[str, Any]]:
        messages: list[object] = [
            _subscribe_result(1, first),
            *(_notice("notify_status_update", delta, 5.0) for delta in deltas),
        ]
        seen = await TestKlipperRestart._collect(
            _FakeWebSocket(messages), len(messages)
        )
        return [status.get("print_stats", {}) for status in seen]

    @pytest.mark.parametrize("state", ["printing", "paused"])
    @pytest.mark.asyncio
    async def test_ends_the_print_it_leaves_unfinished(self, state: str) -> None:
        _running, halted = await self._reported(
            {
                "print_stats": {"state": state, "filename": ""},
                "webhooks": {"state": "ready", "state_message": "Printer is ready"},
            },
            {"webhooks": _SHUTDOWN},
        )

        assert halted == _HALTED

    @pytest.mark.asyncio
    async def test_a_pause_reported_after_it_is_no_pause(self) -> None:
        reports = await self._reported(
            {"print_stats": {"state": "printing", "filename": ""}},
            {"webhooks": _SHUTDOWN},
            {"print_stats": {"state": "paused", "filament_used": 7.5}},
        )

        assert reports[1:] == [_HALTED, {**_HALTED, "filament_used": 7.5}]

    @pytest.mark.asyncio
    async def test_an_unrelated_change_does_not_repeat_the_end(self) -> None:
        reports = await self._reported(
            {
                "print_stats": {"state": "paused", "filename": ""},
                "webhooks": _SHUTDOWN,
            },
            {"print_stats": {"total_duration": 90.0}},
        )

        assert reports[1] == {"total_duration": 90.0}

    @pytest.mark.parametrize("state", ["standby", "complete", "cancelled"])
    @pytest.mark.asyncio
    async def test_leaves_a_finished_print_as_it_ended(self, state: str) -> None:
        _before, after = await self._reported(
            {"print_stats": {"state": state, "filename": ""}},
            {"webhooks": _SHUTDOWN},
        )

        assert after == {}

    @pytest.mark.asyncio
    async def test_a_restart_forgets_it(self) -> None:
        printing = {"print_stats": {"state": "printing", "filename": ""}}
        websocket = _FakeWebSocket(
            [
                _subscribe_result(1, {**printing, "webhooks": _SHUTDOWN}),
                _KLIPPER_LEFT,
                _KLIPPER_READY,
                _subscribe_result(2, {**printing, "webhooks": {"state": "ready"}}),
            ]
        )

        _halted, after = await TestKlipperRestart._collect(websocket, 2)

        assert after["print_stats"]["state"] == "printing"

    @pytest.mark.asyncio
    async def test_a_query_answers_the_same(self) -> None:
        shown = {
            "print_stats": {"state": "paused", "filename": "", "message": ""},
            "webhooks": _SHUTDOWN,
        }
        client = _client(
            lambda _r: httpx.Response(200, json={"result": {"status": shown}})
        )
        try:
            status = await client.query_status()
        finally:
            await client.aclose()

        assert status["result"]["status"]["print_stats"] == {**_HALTED, "filename": ""}


class TestUnseenEnd:
    """A macro that clears the file hides how the print ended from ``print_stats``."""

    RUNNING = _history_job("00000A", status="in_progress", end=None)
    CLEARED = {"print_stats": {"state": "standby", "filename": ""}}

    @classmethod
    async def _reported(
        cls,
        history: list[dict[str, Any]],
        monkeypatch: pytest.MonkeyPatch,
        state: str = "printing",
    ) -> list[dict[str, Any]]:
        """What a subscriber hears while the history gives these answers in turn."""
        monkeypatch.setattr(moonraker, "_UNSEEN_END_RETRY_S", 0.0)
        answers = list(history)

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path != "/server/history/list":
                return httpx.Response(404)
            job = answers.pop(0) if len(answers) > 1 else answers[0]
            return httpx.Response(200, json={"result": {"jobs": [job]}})

        stop = asyncio.Event()
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None),
            websocket_connector=_connector(
                _FakeWebSocket(
                    [
                        _subscribe_result(
                            1,
                            {"print_stats": {"state": state, "filename": "cube.gcode"}},
                        ),
                        _notice("notify_status_update", cls.CLEARED, 5.0),
                    ]
                )
            ),
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ),
        )
        seen: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            seen.append(status["print_stats"])
            if status["print_stats"].get("state") == "standby":
                stop.set()

        async with asyncio.timeout(5):
            await client.subscribe(on_status, stop_event=stop, reconnect=False)
        await client.aclose()
        return seen[1:]

    @pytest.mark.parametrize("state", ["printing", "paused"])
    @pytest.mark.parametrize(
        ("status", "shown"),
        [("cancelled", "cancelled"), ("completed", "complete"), ("error", "error")],
    )
    @pytest.mark.asyncio
    async def test_is_taken_from_the_history(
        self, monkeypatch, state: str, status: str, shown: str
    ) -> None:
        ended = _history_job("00000A", status=status)

        reports = await self._reported([self.RUNNING, ended], monkeypatch, state)

        assert [report["state"] for report in reports] == [shown, "standby"]

    @pytest.mark.asyncio
    async def test_waits_for_the_history_to_close_the_job(self, monkeypatch) -> None:
        ended = _history_job("00000A", status="cancelled")

        reports = await self._reported(
            [self.RUNNING, self.RUNNING, self.RUNNING, ended], monkeypatch
        )

        assert [report["state"] for report in reports] == ["cancelled", "standby"]

    @pytest.mark.parametrize(
        "last",
        [
            pytest.param(RUNNING, id="never-closed"),
            pytest.param(
                _history_job("00000B", status="cancelled", start=1_700_009_000.0),
                id="another-run",
            ),
            pytest.param(
                _history_job("00000A", status="klippy_disconnect"), id="lost-klipper"
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_stays_unknown_when_the_history_does_not_say(
        self, monkeypatch, last: dict[str, Any]
    ) -> None:
        reports = await self._reported([self.RUNNING, last], monkeypatch)

        assert [report["state"] for report in reports] == ["standby"]

    @pytest.mark.asyncio
    async def test_a_history_that_does_not_answer_holds_nothing_back(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(moonraker, "_UNSEEN_END_TIMEOUT", 0.05)
        asked = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal asked
            if request.url.path != "/server/history/list":
                return httpx.Response(404)
            asked += 1
            if asked > 1:
                await asyncio.Event().wait()
            return httpx.Response(200, json={"result": {"jobs": [self.RUNNING]}})

        stop = asyncio.Event()
        shown = {"print_stats": {"state": "printing", "filename": "cube.gcode"}}
        messages: list[object] = [
            _subscribe_result(1, shown),
            _notice("notify_status_update", self.CLEARED, 5.0),
        ]
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None),
            websocket_connector=_connector(_FakeWebSocket(messages)),
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ),
        )
        states: list[str] = []

        async def on_status(status: dict[str, Any]) -> None:
            states.append(status["print_stats"]["state"])
            if states[-1] == "standby":
                stop.set()

        async with asyncio.timeout(3):
            await client.subscribe(on_status, stop_event=stop, reconnect=False)
        await client.aclose()

        assert states == ["printing", "standby"]


class TestUnchangedIdle:
    """Klipper never repeats a state, so its other reports say that it still holds."""

    WARM = {"heater_bed": {"temperature": 24.1}}

    @classmethod
    async def _after(
        cls, monkeypatch: pytest.MonkeyPatch, interval: float, *told: dict[str, Any]
    ) -> dict[str, Any]:
        """What a temperature report carries after these ones."""
        monkeypatch.setattr(moonraker, "_IDLE_CONFIRMATION_S", interval)
        first, *deltas = [*told, cls.WARM]
        messages: list[object] = [
            _subscribe_result(1, first),
            *(_notice("notify_status_update", delta, 5.0) for delta in deltas),
        ]
        seen = await TestKlipperRestart._collect(
            _FakeWebSocket(messages), len(messages)
        )
        return seen[-1]

    IDLE = {
        "print_stats": {"state": "standby", "filename": ""},
        "webhooks": {"state": "ready"},
        "idle_timeout": {"state": "Idle"},
    }

    @pytest.mark.asyncio
    async def test_is_confirmed_by_another_report(self, monkeypatch) -> None:
        assert await self._after(monkeypatch, 0.0, self.IDLE) == {
            **self.WARM,
            "print_stats": {"state": "standby"},
            "webhooks": {"state": "ready"},
            "idle_timeout": {"state": "Idle"},
        }

    @pytest.mark.asyncio
    async def test_is_not_repeated_with_every_report(self, monkeypatch) -> None:
        assert await self._after(monkeypatch, 60.0, self.IDLE) == self.WARM

    @pytest.mark.parametrize(
        ("change", "name"),
        [
            ({"webhooks": {"state": "shutdown"}}, "webhooks"),
            ({"idle_timeout": {"state": "Printing"}}, "idle_timeout"),
        ],
        ids=["shut down", "moving"],
    )
    @pytest.mark.asyncio
    async def test_repeats_what_contradicts_an_idle_printer(
        self, monkeypatch, change: dict[str, Any], name: str
    ) -> None:
        report = await self._after(monkeypatch, 0.0, self.IDLE, change)

        assert report[name] == change[name]

    @pytest.mark.parametrize("state", ["printing", "paused", "complete", "error"])
    @pytest.mark.asyncio
    async def test_no_other_state_is_repeated(self, monkeypatch, state: str) -> None:
        told = {**self.IDLE, "print_stats": {"state": state, "filename": ""}}

        assert await self._after(monkeypatch, 0.0, told) == self.WARM


_STATION_OBJECTS = [
    "webhooks",
    "box",
    "mmu",
    "multi_color_controller",
    "save_variables",
]


class TestMaterialStation:
    """The subscription asks only for a station the printer lists."""

    @staticmethod
    async def _collect(
        messages: list[Any],
        *,
        listed: list[str] | None,
        filaments: str | None = None,
        count: int = 1,
    ) -> tuple[list[dict[str, Any]], _FakeWebSocket]:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/printer/objects/list" and listed is not None:
                return httpx.Response(200, json={"result": {"objects": listed}})
            if request.url.path == QIDI_FILAMENTS_PATH and filaments is not None:
                return httpx.Response(200, text=filaments)
            return httpx.Response(404)

        stop = asyncio.Event()
        websocket = _FakeWebSocket(messages)
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None),
            websocket_connector=_connector(websocket),
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ),
        )
        seen: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            seen.append(status)
            if len(seen) == count:
                stop.set()

        async with asyncio.timeout(5):
            await client.subscribe(on_status, stop_event=stop, reconnect=False)
        await client.aclose()
        return seen, websocket

    @pytest.mark.asyncio
    async def test_subscribes_to_the_station_objects_the_printer_lists(self) -> None:
        _, websocket = await self._collect(
            [_subscribe_result(1, {"webhooks": {"state": "ready"}})],
            listed=["webhooks", "mmu", "save_variables"],
        )

        objects = websocket.sent[0]["params"]["objects"]
        assert "num_gates" in objects.pop("mmu")
        assert objects == SUBSCRIPTIONS

    @pytest.mark.asyncio
    async def test_a_failed_object_list_leaves_the_station_readable(self) -> None:
        mmu = {"num_gates": 1, "gate_status": [1]}
        seen, websocket = await self._collect(
            [_subscribe_result(1, {"webhooks": {"state": "ready"}, "mmu": mmu})],
            listed=None,
        )

        assert "mmu" in websocket.sent[0]["params"]["objects"]
        report = seen[0][STATION_STATUS_KEY]
        assert isinstance(report, StationSlots)
        assert report.station is MaterialStation.HAPPY_HARE

    @pytest.mark.parametrize("pushed", [False, True], ids=["first", "pushed"])
    @pytest.mark.asyncio
    async def test_live_status_omits_cfs_hardware_identity(self, pushed: bool) -> None:
        box = {"box": _CFS_WITH_IDENTITY}
        frame = (
            {"method": "notify_status_update", "params": [box, 1.0]}
            if pushed
            else _subscribe_result(1, box)
        )

        seen, _ = await self._collect([frame], listed=["box"])

        report = seen[0][STATION_STATUS_KEY]
        assert isinstance(report, StationSlots)
        assert [slot["state"] for slot in report.slots] == [
            "loaded",
            "unknown",
            "unknown",
            "unknown",
        ]
        assert "SYNTHETIC" not in repr(seen)
        assert "box" not in seen[0]

    @pytest.mark.parametrize(
        ("listed", "state", "expected"),
        [
            pytest.param(["webhooks"], "ready", NoStation(), id="none"),
            pytest.param(["webhooks"], "startup", StationUnread(), id="starting"),
            pytest.param(None, "ready", StationUnread(), id="list-unavailable"),
        ],
    )
    @pytest.mark.asyncio
    async def test_says_whether_a_missing_station_is_certain(
        self, listed: list[str] | None, state: str, expected: StationReport
    ) -> None:
        seen, _ = await self._collect(
            [_subscribe_result(1, {"webhooks": {"state": state}})], listed=listed
        )

        assert seen[0][STATION_STATUS_KEY] == expected

    @pytest.mark.asyncio
    async def test_asks_what_the_printer_has_again_after_klipper_restarts(self) -> None:
        ready = {"webhooks": {"state": "ready"}, "mmu": {"num_gates": 0}}
        seen, websocket = await self._collect(
            [
                _subscribe_result(1, ready),
                _KLIPPER_LEFT,
                _KLIPPER_READY,
                _subscribe_result(
                    2, {"mmu": {"num_gates": 1, "gate_status": [1]}, "webhooks": {}}
                ),
            ],
            listed=["webhooks", "mmu"],
            count=2,
        )

        assert len(websocket.sent) == 2
        assert seen[0][STATION_STATUS_KEY] == NoStation()
        report = seen[1][STATION_STATUS_KEY]
        assert isinstance(report, StationSlots)
        assert report.station is MaterialStation.HAPPY_HARE

    @pytest.mark.parametrize(
        ("filaments", "material"),
        [
            pytest.param("[fila9]\ntype = PETG\n", "PETG", id="listed"),
            pytest.param(None, None, id="list-missing"),
            pytest.param("not a list", None, id="list-malformed"),
        ],
    )
    @pytest.mark.asyncio
    async def test_names_a_qidi_material_from_the_printers_own_list(
        self, filaments: str | None, material: str | None
    ) -> None:
        box = {"box0_is_online": 1, "box0_box_inserted_0": 1}
        seen, _ = await self._collect(
            [
                _subscribe_result(
                    1,
                    {
                        "multi_color_controller": {"box_count": 1, "box": box},
                        "save_variables": {"variables": {"filament_slot0": 9}},
                    },
                )
            ],
            listed=_STATION_OBJECTS,
            filaments=filaments,
        )

        report = seen[0][STATION_STATUS_KEY]
        assert isinstance(report, StationSlots)
        assert report.slots[0]["material_type"] == material
        assert "save_variables" not in seen[0]


class TestLaneData:
    """The subscription reads written lanes seldom, and only without a station."""

    @staticmethod
    async def _collect(
        messages: list[Any],
        answers: list[httpx.Response],
        *,
        listed: list[str] | None = None,
        count: int = 1,
    ) -> tuple[list[dict[str, Any]], int]:
        reads = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal reads
            if request.url.path == "/printer/objects/list":
                return httpx.Response(200, json={"result": {"objects": listed or []}})
            if request.url.path == "/server/database/item":
                assert dict(request.url.params) == {"namespace": "lane_data"}
                reads += 1
                return answers[min(reads, len(answers)) - 1]
            return httpx.Response(404)

        stop = asyncio.Event()
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None),
            websocket_connector=_connector(_FakeWebSocket(messages)),
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ),
        )
        seen: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            seen.append(status)
            if len(seen) == count:
                stop.set()

        async with asyncio.timeout(5):
            await client.subscribe(on_status, stop_event=stop, reconnect=False)
        await client.aclose()
        return seen, reads

    @pytest.mark.asyncio
    async def test_reports_the_lanes_written_before_the_connection(self) -> None:
        lanes = {"T0": {"lane": "0", "material": "PLA"}}
        seen, reads = await self._collect(
            [_subscribe_result(1, {"webhooks": {"state": "ready"}})],
            [httpx.Response(200, json={"result": {"value": lanes}})],
        )

        report = seen[0][STATION_STATUS_KEY]
        assert isinstance(report, StationSlots)
        assert (report.station, len(report.slots), reads) == (
            MaterialStation.MOONRAKER_LANES,
            1,
            1,
        )

    @pytest.mark.parametrize(
        ("answer", "expected"),
        [
            pytest.param(httpx.Response(404), NoStation(), id="never-written"),
            pytest.param(httpx.Response(500), StationUnread(), id="failed"),
            pytest.param(
                httpx.Response(200, json={"result": {}}), StationUnread(), id="odd"
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_tells_unwritten_lanes_from_a_failed_reading(
        self, answer: httpx.Response, expected: StationReport
    ) -> None:
        seen, _ = await self._collect(
            [_subscribe_result(1, {"webhooks": {"state": "ready"}})], [answer]
        )

        assert seen[0][STATION_STATUS_KEY] == expected

    @pytest.mark.asyncio
    async def test_ordinary_frames_cost_no_reading(self) -> None:
        frame = {"method": "notify_status_update", "params": [{"fan": {}}, 1.0]}
        _, reads = await self._collect(
            [_subscribe_result(1, {"webhooks": {"state": "ready"}}), *[frame] * 20],
            [httpx.Response(404)],
            count=21,
        )

        assert reads == 1

    @pytest.mark.asyncio
    async def test_a_printer_with_a_station_object_is_not_asked(self) -> None:
        _, reads = await self._collect(
            [_subscribe_result(1, {"webhooks": {"state": "ready"}})],
            [httpx.Response(404)],
            listed=["webhooks", "mmu"],
        )

        assert reads == 0

    @pytest.mark.asyncio
    async def test_a_settled_change_is_read_once(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(moonraker_lanes, "_SETTLE_S", 0.0)

        def lane(material: str) -> dict[str, Any]:
            return {"AFC_lane one": {"material": material}}

        frames = [lane("PETG"), {"fan": {}}, {"fan": {}}]
        seen, reads = await self._collect(
            [
                _subscribe_result(1, {"webhooks": {"state": "ready"}, **lane("PLA")}),
                *(
                    {"method": "notify_status_update", "params": [frame, 1.0]}
                    for frame in frames
                ),
            ],
            [
                httpx.Response(
                    200,
                    json={"result": {"value": {"T0": {"lane": 0, "material": name}}}},
                )
                for name in ("PLA", "PETG")
            ],
            listed=["webhooks", "AFC_lane one"],
            count=4,
        )

        reported = [
            [slot["material_type"] for slot in report.slots]
            for frame in seen
            if isinstance(report := frame.get(STATION_STATUS_KEY), StationSlots)
        ]
        assert (reads, reported) == (2, [["PLA"], ["PETG"]])


class TestSubscribeSnapshots:
    @pytest.mark.asyncio
    async def test_keeps_chamber_sources_distinct_in_partial_updates(self) -> None:
        initial = {
            "temperature_sensor chamber": {"temperature": 0},
            "heater_generic chamber": {"temperature": 35},
        }
        updates = [
            {"heater_generic chamber": {"temperature": 36}},
            {"fan": {"speed": 0.5}},
            {"temperature_sensor chamber": {"temperature": 28.5}},
        ]
        websocket = _FakeWebSocket(
            [
                _subscribe_result(1, initial),
                *[
                    {"method": "notify_status_update", "params": [patch, 100.0]}
                    for patch in updates
                ],
            ]
        )
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None), websocket_connector=_connector(websocket)
        )
        stop = asyncio.Event()
        received: list[PrinterSnapshot] = []

        async def on_snapshot(snapshot: PrinterSnapshot) -> None:
            received.append(snapshot)
            if len(received) == 1 + len(updates):
                stop.set()

        try:
            async with asyncio.timeout(2):
                await client.subscribe_snapshots(on_snapshot, stop_event=stop)
        finally:
            await client.aclose()

        assert [frame.to_legacy_payload() for frame in received] == [initial, *updates]
        assert received[0].chamber == TemperatureSnapshot(0)
        assert received[1].chamber == TemperatureSnapshot(36)
        assert received[2].chamber is None
        assert received[3].chamber == TemperatureSnapshot(28.5)

    @pytest.mark.asyncio
    async def test_delivers_the_same_payload_as_the_legacy_callback(self) -> None:
        status = {
            "print_stats": {"state": "paused", "filename": "cube.gcode"},
            "virtual_sdcard": {"progress": 0.5},
        }
        stop = asyncio.Event()
        websocket = _FakeWebSocket([_subscribe_result(1, status)])
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None), websocket_connector=_connector(websocket)
        )
        received: list[PrinterSnapshot] = []

        async def on_snapshot(snapshot: PrinterSnapshot) -> None:
            received.append(snapshot)
            stop.set()

        await client.subscribe_snapshots(on_snapshot, stop_event=stop)
        await client.aclose()

        assert received[0].to_legacy_payload() == status

    @pytest.mark.asyncio
    async def test_subscribe_status_is_the_legacy_alias(self) -> None:
        stop = asyncio.Event()
        websocket = _FakeWebSocket([_subscribe_result(1, {"print_stats": {}})])
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None), websocket_connector=_connector(websocket)
        )
        seen: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            seen.append(_printer_facts(status))
            stop.set()

        await client.subscribe_status(on_status, stop_event=stop)
        await client.aclose()

        assert seen == [{"print_stats": {}}]

    @pytest.mark.asyncio
    async def test_status_subscription_surfaces_disconnect_to_its_owner(self) -> None:
        status = {"extruder": {"temperature": 72}}
        websocket = _FakeWebSocket(
            [_subscribe_result(1, status), OSError("connection reset by peer")]
        )
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, None), websocket_connector=_connector(websocket)
        )
        seen: list[dict[str, Any]] = []

        async def on_status(patch: dict[str, Any]) -> None:
            seen.append(_printer_facts(patch))

        try:
            async with asyncio.timeout(2):
                with pytest.raises(MoonrakerError, match="websocket disconnected"):
                    await client.subscribe_status(on_status, stop_event=asyncio.Event())
        finally:
            await client.aclose()
        assert seen == [status]


class TestMoonrakerFactory:
    def test_builds_a_client_that_satisfies_the_provider_protocol(self) -> None:
        client = MoonrakerFactory().build(MoonrakerConfig("http://printer.local", None))

        assert isinstance(client, PrinterClient)

    def test_refuses_another_provider_s_configuration(self) -> None:
        # Every factory takes the same `PrinterConfig`, so this is the only thing
        # stopping an OctoPrint row from producing a Moonraker client that speaks
        # the wrong protocol at the printer.
        with pytest.raises(ProviderError, match="provider_config_mismatch"):
            MoonrakerFactory().build(OctoPrintConfig("http://printer.local", API_KEY))


INSTANCE = "0123456789abcdef0123456789abcdef"


def _spoolman_host(
    *,
    components: list[str] | None = None,
    failed: list[str] | None = None,
    status: httpx.Response | None = None,
    identity: httpx.Response | None = None,
) -> Any:
    """A Moonraker answering the three reads that establish Spoolman evidence."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/server/info":
            return httpx.Response(
                200,
                json={
                    "result": {
                        "components": components or ["database", "spoolman"],
                        "failed_components": failed or [],
                    }
                },
            )
        if request.url.path == "/server/spoolman/status":
            return status or httpx.Response(
                200,
                json={
                    "result": {
                        "spoolman_connected": True,
                        "spool_id": 4,
                        "pending_reports": [],
                    }
                },
            )
        assert request.url.path == "/server/database/item"
        assert dict(request.url.params) == {
            "namespace": "moonraker",
            "key": "instance_id",
        }
        return identity or httpx.Response(
            200,
            json={
                "result": {
                    "namespace": "moonraker",
                    "key": "instance_id",
                    "value": INSTANCE,
                }
            },
        )

    return handler


class TestInspectSpoolman:
    """Each answer becomes evidence or one stable reason, never an exception."""

    @pytest.mark.asyncio
    async def test_reads_native_tracking_from_a_loaded_component(self) -> None:
        observation = await _client(_spoolman_host()).inspect_spoolman()

        assert isinstance(observation, SpoolmanNativeStatus)
        assert (observation.connected, observation.active_spool_id) == (True, 4)

    @pytest.mark.asyncio
    async def test_identifies_the_controller_when_spoolman_is_absent(self) -> None:
        host = _spoolman_host(components=["database"], status=httpx.Response(404))

        observation = await _client(host).inspect_spoolman()

        assert isinstance(observation, SpoolmanComponentAbsent)
        assert observation.instance_id.hex == INSTANCE

    @pytest.mark.parametrize(
        ("host", "reason"),
        [
            pytest.param(
                _spoolman_host(failed=["spoolman"], components=["database"]),
                SpoolmanUnavailableReason.COMPONENT_FAILED,
                id="component-failed",
            ),
            pytest.param(
                _spoolman_host(components=["database", "SPOOLMAN"]),
                SpoolmanUnavailableReason.INCONSISTENT_COMPONENT,
                id="case-variant-component",
            ),
            pytest.param(
                _spoolman_host(status=httpx.Response(404)),
                SpoolmanUnavailableReason.INCONSISTENT_COMPONENT,
                id="loaded-without-route",
            ),
            pytest.param(
                _spoolman_host(components=["database"]),
                SpoolmanUnavailableReason.INCONSISTENT_COMPONENT,
                id="route-without-component",
            ),
            pytest.param(
                _spoolman_host(
                    components=["database"],
                    status=httpx.Response(404),
                    identity=httpx.Response(404),
                ),
                SpoolmanUnavailableReason.INSTANCE_IDENTITY_UNAVAILABLE,
                id="no-instance-identity",
            ),
            pytest.param(
                _spoolman_host(
                    components=["database"],
                    status=httpx.Response(404),
                    identity=httpx.Response(500),
                ),
                SpoolmanUnavailableReason.HTTP_ERROR,
                id="identity-error",
            ),
            pytest.param(
                _spoolman_host(status=httpx.Response(401)),
                SpoolmanUnavailableReason.ACCESS_DENIED,
                id="unauthorized",
            ),
            pytest.param(
                _spoolman_host(status=httpx.Response(403)),
                SpoolmanUnavailableReason.ACCESS_DENIED,
                id="forbidden",
            ),
            pytest.param(
                _spoolman_host(status=httpx.Response(302, headers={"location": "/"})),
                SpoolmanUnavailableReason.HTTP_ERROR,
                id="redirect-not-followed",
            ),
            pytest.param(
                _spoolman_host(status=httpx.Response(200, json=[])),
                SpoolmanUnavailableReason.INVALID_RESPONSE,
                id="non-object",
            ),
            pytest.param(
                _spoolman_host(status=httpx.Response(200, json={"result": {}})),
                SpoolmanUnavailableReason.INVALID_RESPONSE,
                id="malformed-status",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_reports_why_evidence_is_unavailable(
        self, host: Any, reason: SpoolmanUnavailableReason
    ) -> None:
        observation = await _client(host).inspect_spoolman()

        assert observation == SpoolmanUnavailable(observation.observed_at, reason)

    @pytest.mark.parametrize(
        ("error", "reason"),
        [
            pytest.param(
                httpx.ReadTimeout("slow"),
                SpoolmanUnavailableReason.TIMEOUT,
                id="transport-timeout",
            ),
            pytest.param(
                httpx.ConnectError("refused"),
                SpoolmanUnavailableReason.TRANSPORT_ERROR,
                id="connect-error",
            ),
            pytest.param(
                httpx.InvalidURL("bad host"),
                SpoolmanUnavailableReason.TRANSPORT_ERROR,
                id="invalid-url",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_reports_a_transport_failure(
        self, error: Exception, reason: SpoolmanUnavailableReason
    ) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise error

        observation = await _client(handler).inspect_spoolman()

        assert isinstance(observation, SpoolmanUnavailable)
        assert observation.reason is reason

    @pytest.mark.asyncio
    async def test_bounds_the_whole_inspection_by_one_deadline(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(5)
            return httpx.Response(200, json={})

        transport = httpx.MockTransport(handler)
        client = MoonrakerClient(
            MoonrakerConfig(BASE_URL, API_KEY),
            timeout=0.05,
            http_client_factory=lambda: httpx.AsyncClient(transport=transport),
        )

        observation = await client.inspect_spoolman()

        assert isinstance(observation, SpoolmanUnavailable)
        assert observation.reason is SpoolmanUnavailableReason.TIMEOUT


class TestDefaultWebSocketConnector:
    def test_opens_nothing_until_entered(self) -> None:
        connect = _default_websocket_connector("ws://printer.local:7125/websocket")

        assert hasattr(connect, "__aenter__")
