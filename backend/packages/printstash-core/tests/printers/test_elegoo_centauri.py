"""The Elegoo Centauri client, across two generations and two pycentauri versions.

Elegoo ships two printers under one name and they do not speak the same protocol:
the Centauri Carbon uses unauthenticated local SDCP, and the Carbon 2 uses
authenticated MQTT with an access code. One client covers both, so which
transport is opened is decided from stored configuration — and getting that wrong
means either a printer that never connects or an access code sent to a device
that does not expect one.

The second axis is `pycentauri` itself. Its `connect` and `start_print`
signatures have gained keyword arguments across releases, and a self-hoster's
environment may hold any of them. `_call_supported_kwargs` inspects the callable
and passes only what it accepts, which is why this file tests old *and* current
signatures rather than pinning one — an unexpected keyword would otherwise crash
every print start on an older install.

The third concern is connection hygiene. The printer grants very few concurrent
connections, and a leaked one leaves it unreachable until it is power-cycled —
which a user experiences as broken hardware, not as a PrintStash bug. So every
path through `_with_connection` closes, including the ones where the action
failed and the one where the *close* itself failed.

A start is the one command whose failure must say how far it got. The printer acts
on it before replying, so a lost reply has to stay `dispatch_outcome_unknown`: a
plain transport error invites a retry onto an occupied plate. Those tests run the
real pycentauri request code over a stubbed socket or MQTT publisher, because the
distinction depends on which exceptions that library raises, and when.

Status codes are the last piece: Elegoo's numbers are firmware-specific and
undocumented, so the mapping is pinned code by code, with anything unrecognised
becoming `unknown` rather than a guess.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pycentauri.cc2 as cc2_transport
import pycentauri.client as carbon_transport
import pytest
from pycentauri import sdcp
from pycentauri.cc2 import _cc2_status_to_cc1
from pycentauri.client import Printer, PrinterError
from pycentauri.models import Status
from websockets.exceptions import ConnectionClosedError

import printstash_core.printers.elegoo_centauri as elegoo_module
from printstash_core.printers.contracts import PrinterClient
from printstash_core.printers.elegoo_centauri import (
    ELEGOO_CENTAURI_CAPABILITIES,
    ElegooCentauriClient,
    ElegooCentauriError,
    ElegooCentauriFactory,
    _call_supported_kwargs,
)
from printstash_core.printers.history import RunOutcome
from printstash_core.printers.models import (
    ElegooCentauriConfig,
    FileRefusal,
    OctoPrintConfig,
    PrinterSnapshot,
    ProviderError,
    StartRefusal,
)

HOST = "192.168.1.50"
# Obviously fake. A Carbon 2 access code is printed on the printer's screen.
ACCESS_CODE = "ABC123"
MAINBOARD_ID = "mainboard-id"
# 13 is one of the two "printing" codes in Elegoo's undocumented vocabulary.
PRINTING_CODE = 13

PRINTING_ENVELOPE = {
    "result": {
        "status": {
            "print_stats": {
                "state": "printing",
                "stage": None,
                "filename": "cube.gcode",
                "message": "Printing",
                "print_duration": 120.0,
                "remaining_minutes": None,
                "external_current_layer": None,
                "external_total_layers": None,
                # Always present, so a run ID from an earlier reading never
                # lingers in a merged snapshot.
                "run_id": None,
            },
            "virtual_sdcard": {"progress": 0.25},
            "heater_bed": {"temperature": 59.5, "target": 60.0},
            "extruder": {"temperature": 214.5, "target": 215.0},
            "fan": {"speed": None},
            "gcode_move": {"speed_factor": None},
            "temperature_sensor chamber": {"temperature": 31.0},
            "faults": {"active": [], "maintenance": []},
        }
    }
}


PREPARING_CODES = (1, 10, 11, 15, 16, 17, 19, 20, 21, 22)


def _status(code: int = PRINTING_CODE, **overrides: Any) -> Status:
    payload: dict[str, Any] = {
        "TempOfNozzle": 214.5,
        "TempTargetNozzle": 215,
        "TempOfHotbed": 59.5,
        "TempTargetHotbed": 60,
        "TempOfBox": 31,
        "Message": "Printing",
        "PrintInfo": {
            "Status": code,
            "Filename": "cube.gcode",
            "Progress": 25,
            "CurrentTicks": 120,
        },
    }
    payload.update(overrides)
    return Status.from_payload(payload)


def _start_reply(data: object) -> sdcp.ParsedMessage:
    return sdcp.parse_message({"Topic": "sdcp/response/mb", "Data": {"Data": data}})


class FakeConnection:
    """A pycentauri connection that refuses control unless it was enabled.

    The refusal is the interesting part: the real printer rejects a control
    action on a connection opened read-only, and PrintStash opens read-only for
    every status poll. A double that accepted everything would hide a client
    that forgot to ask for control.
    """

    def __init__(
        self, status: Status | None = None, *, enable_control: bool = True
    ) -> None:
        self.current_status = status or _status()
        self.enable_control = enable_control
        self.closed = False
        self.calls: list[tuple[str, Any]] = []

    def _require_control(self, action: str) -> None:
        if not self.enable_control:
            raise PrinterError(f"{action} requires enable_control=True")

    async def wait_for_mainboard(self) -> str:
        return MAINBOARD_ID

    async def status(self) -> Status:
        return self.current_status

    async def watch(self):
        yield self.current_status

    async def upload_file(
        self, local_path: str | Path, *, remote_name: str | None = None
    ) -> str:
        self._require_control("upload_file")
        self.calls.append(("upload", (local_path, remote_name)))
        return remote_name or str(local_path)

    async def start_print(self, filename: str) -> sdcp.ParsedMessage:
        """Old pycentauri releases accepted no start options."""

        self._require_control("start_print")
        self.calls.append(("start", filename))
        return _start_reply({"Ack": 0})

    async def pause(self) -> dict[str, Any]:
        self._require_control("pause")
        self.calls.append(("pause", None))
        return {}

    async def resume(self) -> dict[str, Any]:
        self._require_control("resume")
        self.calls.append(("resume", None))
        return {}

    async def stop(self) -> dict[str, Any]:
        self._require_control("stop")
        self.calls.append(("stop", None))
        return {}

    async def close(self) -> None:
        self.closed = True


class ModernConnection(FakeConnection):
    """A pycentauri release whose `start_print` takes the newer options."""

    async def start_print(self, filename: str, **kwargs: Any) -> sdcp.ParsedMessage:
        self._require_control("start_print")
        self.calls.append(("start", (filename, kwargs)))
        return _start_reply({"Ack": 0})


def make_client(
    connection: FakeConnection | None = None,
    *,
    model: str = "elegoo_centauri_carbon",
    access_code: str | None = None,
    logger: logging.Logger | None = None,
) -> ElegooCentauriClient:
    """A client whose connector hands back one prepared connection."""

    prepared = connection if connection is not None else FakeConnection()

    async def connector(enable_control: bool) -> FakeConnection:
        prepared.enable_control = prepared.enable_control and enable_control
        return prepared

    return ElegooCentauriClient(
        ElegooCentauriConfig(HOST, model, access_code),
        connector=connector,
        logger=logger,
    )


def recording_client(
    connections: list[FakeConnection], *, modern: bool = False
) -> ElegooCentauriClient:
    """A client that records each connection it opens and how it opened it."""

    async def connector(enable_control: bool) -> FakeConnection:
        factory = ModernConnection if modern else FakeConnection
        connection = factory(enable_control=enable_control)
        connections.append(connection)
        return connection

    return ElegooCentauriClient(
        ElegooCentauriConfig(HOST, "elegoo_centauri_carbon_2", ACCESS_CODE),
        connector=connector,
    )


class CarbonSocket:
    """The WebSocket under a real pycentauri Carbon client."""

    def __init__(
        self,
        respond: Callable[[Printer, dict[str, Any]], None],
        *,
        mainboard_id: str | None = MAINBOARD_ID,
    ) -> None:
        self.commands: list[int] = []
        self._respond = respond
        self.printer = carbon_transport.Printer(
            HOST, enable_control=True, mainboard_id=mainboard_id
        )
        self.printer._ws = self

    async def send(self, text: str) -> None:
        request = json.loads(text)["Data"]
        self.commands.append(request["Cmd"])
        self._respond(self.printer, request)

    async def close(self) -> None:
        return None

    def client(self) -> ElegooCentauriClient:
        async def connector(_enable_control: bool) -> Printer:
            return self.printer

        return ElegooCentauriClient(
            ElegooCentauriConfig(HOST, "elegoo_centauri_carbon"), connector=connector
        )


class Carbon2Publisher:
    """The MQTT client under a real pycentauri Carbon 2 client."""

    def __init__(self, *results: object) -> None:
        self.methods: list[int] = []
        self._results = list(results)
        self._printer = elegoo_module._Carbon2Printer(
            HOST,
            enable_control=True,
            access_code=ACCESS_CODE,
            serial_number=MAINBOARD_ID,
        )
        self._printer._mqtt = self

    def publish(self, _topic: str, body: str, qos: int) -> None:
        request = json.loads(body)
        self.methods.append(request["method"])
        for result in self._results:
            self._printer._resolve_request(request["id"], result)

    def disconnect(self) -> None:
        return None

    def loop_stop(self) -> None:
        return None

    def client(self) -> ElegooCentauriClient:
        async def connector(_enable_control: bool) -> cc2_transport.CC2Printer:
            self._printer._loop = asyncio.get_running_loop()
            return self._printer

        return ElegooCentauriClient(
            ElegooCentauriConfig(HOST, "elegoo_centauri_carbon_2", ACCESS_CODE),
            connector=connector,
        )


def _answers(data: object) -> Callable[[Printer, dict[str, Any]], None]:
    def respond(printer: Printer, request: dict[str, Any]) -> None:
        printer._handle_frame(
            json.dumps(
                {
                    "Topic": f"sdcp/response/{MAINBOARD_ID}",
                    "Data": {"RequestID": request["RequestID"], "Data": data},
                }
            )
        )

    return respond


def _stays_silent(_printer: Printer, _request: dict[str, Any]) -> None:
    return None


def _loses_the_connection(printer: Printer, _request: dict[str, Any]) -> None:
    for pending in printer._pending.values():
        pending.set_exception(PrinterError("connection closed"))


def _raises(error: Exception) -> Callable[[Printer, dict[str, Any]], None]:
    def respond(_printer: Printer, _request: dict[str, Any]) -> None:
        raise error

    return respond


@pytest.fixture
def short_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shorten pycentauri's reply and mainboard waits; the code path is unchanged."""
    monkeypatch.setitem(Printer._request.__kwdefaults__, "timeout", 0.01)
    monkeypatch.setattr(Printer.wait_for_mainboard, "__defaults__", (0.01,))
    monkeypatch.setattr(cc2_transport, "CONTROL_TIMEOUT_S", 0.01)


class TestCallSupportedKwargs:
    @pytest.mark.asyncio
    async def test_passes_a_keyword_the_callable_accepts(self) -> None:
        async def action(host: str, *, enable_control: bool = False) -> object:
            return (host, enable_control)

        assert await _call_supported_kwargs(action, HOST, enable_control=True) == (
            HOST,
            True,
        )

    @pytest.mark.asyncio
    async def test_drops_a_keyword_the_callable_does_not_accept(self) -> None:
        async def old_signature(host: str) -> str:
            return host

        # This is the whole point: a keyword added in a later pycentauri would
        # otherwise raise TypeError on every install that predates it.
        assert (
            await _call_supported_kwargs(old_signature, HOST, mainboard_id=MAINBOARD_ID)
            == HOST
        )

    @pytest.mark.asyncio
    async def test_passes_everything_to_a_callable_taking_arbitrary_keywords(
        self,
    ) -> None:
        async def flexible(host: str, **kwargs: Any) -> dict[str, Any]:
            return kwargs

        assert await _call_supported_kwargs(
            flexible, HOST, storage="local", timelapse=False
        ) == {"storage": "local", "timelapse": False}

    @pytest.mark.asyncio
    async def test_calls_a_callable_it_cannot_introspect(self) -> None:
        # Some C-implemented or wrapped callables have no retrievable signature;
        # refusing to call them would break the client for no benefit.
        assert await _call_supported_kwargs(_uninspectable(), HOST) == HOST


class TestFirstGenerationTransport:
    @pytest.mark.asyncio
    async def test_waits_less_for_a_push_to_answer_than_to_follow(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """pycentauri asks for the status only after waiting for a push."""
        periods: list[int] = []

        async def connect(_host: str, **kwargs: Any) -> FakeConnection:
            periods.append(kwargs["push_period_ms"])
            return FakeConnection()

        monkeypatch.setattr(Printer, "connect", connect)
        client = ElegooCentauriClient(
            ElegooCentauriConfig(HOST, "elegoo_centauri_carbon")
        )

        await client.query_status()
        await client.subscribe_status(_ignore, stop_event=asyncio.Event())

        assert periods == [1000, 5000]


class TestSecondGenerationTransport:
    @pytest.mark.asyncio
    async def test_opens_the_authenticated_transport_with_the_access_code(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: dict[str, Any] = {}

        async def connect(host: str, **kwargs: Any) -> FakeConnection:
            seen["host"] = host
            seen.update(kwargs)
            return FakeConnection()

        monkeypatch.setattr(elegoo_module.CC2Printer, "connect", connect)
        client = ElegooCentauriClient(
            ElegooCentauriConfig(
                HOST, "elegoo_centauri_carbon_2", ACCESS_CODE, mainboard_id=MAINBOARD_ID
            )
        )

        await client.query_status()

        # The Carbon 2 speaks authenticated MQTT, not the first generation's
        # unauthenticated SDCP — connecting to the wrong one never succeeds.
        assert seen == {
            "host": HOST,
            "enable_control": False,
            "access_code": ACCESS_CODE,
            "mainboard_id": MAINBOARD_ID,
        }

    @pytest.mark.asyncio
    async def test_refuses_to_connect_when_the_stored_access_code_is_gone(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def connect(*_args: Any, **_kwargs: Any) -> FakeConnection:
            raise AssertionError("must not connect without an access code")

        monkeypatch.setattr(elegoo_module.CC2Printer, "connect", connect)
        client = ElegooCentauriClient(
            ElegooCentauriConfig(HOST, "elegoo_centauri_carbon_2", ACCESS_CODE)
        )
        # A row written before the config-time check existed, or one whose
        # secret failed to decrypt, arrives here with nothing to authenticate
        # with. Connecting anonymously would look like a printer fault.
        client.access_code = None

        with pytest.raises(ElegooCentauriError) as error:
            await client.query_status()

        assert error.value.code == "provider_credentials_missing"


class TestInfo:
    @pytest.mark.asyncio
    async def test_identifies_the_printer_without_opening_a_connection(self) -> None:
        connection = FakeConnection()

        info = await make_client(connection).info()

        # Connections are scarce; an identity read must not spend one.
        assert info == {
            "result": {
                "provider": "elegoo_centauri",
                "model": "elegoo_centauri_carbon",
                "host": HOST,
            }
        }
        assert connection.closed is False


class TestServerInfo:
    @pytest.mark.asyncio
    async def test_answers_with_the_same_payload_as_info(self) -> None:
        client = make_client()

        # The capability is declared supported, so it must answer rather than
        # refuse — there is no separate server endpoint on this printer.
        assert await client.server_info() == await client.info()


class TestQueryStatus:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("fans", "expected"),
        [
            ({}, None),
            ({"aux_fan": {"speed": 37}}, None),
            ({"fan": {"speed": 0}}, 0.0),
            ({"fan": {"speed": 25.5}}, 0.1),
            ({"fan": {"speed": 100}}, 100 / 255),
            ({"fan": {"speed": 255}}, 1.0),
            ({"fan": {"speed": -1}}, None),
            ({"fan": {"speed": 256}}, None),
            ({"fan": {"speed": True}}, None),
            ({"fan": {"speed": "100"}}, None),
        ],
    )
    async def test_uses_carbon_2_fan_pwm(
        self, fans: dict, expected: float | None
    ) -> None:
        publisher = Carbon2Publisher(
            {
                "machine_status": {"status": 2},
                "gcode_move": {"speed_mode": 1},
                "ztemperature_sensor": {"temperature": 22.0},
                "fans": fans,
            }
        )
        snapshot = await publisher.client().query_snapshot()
        assert snapshot.fan_speed == expected
        assert snapshot.gcode_move.speed_factor is None
        assert snapshot.chamber and snapshot.chamber.temperature == 22.0
        assert publisher.methods == [1002]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("fields", "expected"),
        [
            pytest.param({}, None, id="omitted"),
            pytest.param({"remaining_time_sec": None}, None, id="null"),
            pytest.param({"remaining_time_sec": False}, None, id="boolean"),
            pytest.param({"remaining_time_sec": 0}, 0, id="explicit-zero"),
            pytest.param({"remaining_time_sec": 0.1}, 1, id="final-second"),
            pytest.param({"remaining_time_sec": -1}, None, id="negative"),
            pytest.param({"remaining_time_sec": 2**32 - 1}, None, id="unsigned-max"),
        ],
    )
    async def test_reads_carbon_2_remaining_seconds_only_when_reported(
        self, fields: dict[str, object], expected: int | None
    ) -> None:
        publisher = Carbon2Publisher(
            {
                "machine_status": {"status": 2, "sub_status": 2502},
                "print_status": {"print_duration": 30, **fields},
            }
        )

        response = await publisher.client().query_status()

        assert (
            response["result"]["status"]["print_stats"]["remaining_minutes"] == expected
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("fields", "expected"),
        [
            ({}, None),
            ({"progress": 0}, 0.0),
            ({"progress": True}, None),
            ({"progress": 25}, 0.25),
        ],
    )
    async def test_carbon_2_reads_only_reported_progress(
        self, fields: dict[str, object], expected: float | None
    ) -> None:
        publisher = Carbon2Publisher({"machine_status": {"status": 2, **fields}})

        snapshot = await publisher.client().query_snapshot()

        assert snapshot.progress == expected
        assert publisher.methods == [1002]

    @pytest.mark.asyncio
    async def test_rejects_malformed_carbon_2_status(self) -> None:
        publisher = Carbon2Publisher(
            {"machine_status": {"status": 2, "progress": "bad"}}
        )

        with pytest.raises(ElegooCentauriError) as error:
            await publisher.client().query_snapshot()

        assert error.value.code == "provider_invalid_response"
        assert "bad" not in str(error.value)

    @pytest.mark.asyncio
    async def test_ignores_boolean_progress_from_the_sdk(self) -> None:
        status = Status.from_payload({"PrintInfo": {"Progress": True}})

        snapshot = await make_client(FakeConnection(status)).query_snapshot()

        assert snapshot.progress is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "machine,latest,expected",
        [
            ({}, True, None),
            (None, True, None),
            ({"progress": 0}, False, None),
            ({"progress": 0}, True, 0.0),
            ({"progress": None}, True, None),
        ],
    )
    async def test_requires_matching_native_progress_for_a_carbon_2_zero(
        self, machine: object, latest: bool, expected: float | None
    ) -> None:
        reading = _status(PrintInfo={"Status": PRINTING_CODE, "Progress": 0}, _cc2={})

        class CachedConnection(FakeConnection):
            _last_full_result = {"machine_status": machine}
            _latest_status = reading if latest else _status()

        snapshot = await make_client(CachedConnection(reading)).query_snapshot()

        assert snapshot.progress == expected

    @pytest.mark.asyncio
    async def test_omits_a_malformed_carbon_2_estimate(self) -> None:
        snapshot = await make_client(FakeConnection(_status(_cc2=[]))).query_snapshot()

        assert snapshot.print.remaining_minutes is None
        assert snapshot.print.external_total_layers is None

    @pytest.mark.asyncio
    async def test_normalizes_a_status_into_the_shared_envelope(self) -> None:
        assert await make_client().query_status() == PRINTING_ENVELOPE

    @pytest.mark.asyncio
    async def test_opens_the_connection_read_only(self) -> None:
        connections: list[FakeConnection] = []
        client = recording_client(connections)

        await client.query_status()

        # A status poll that asked for control would take the control channel
        # away from a queued print.
        assert [connection.enable_control for connection in connections] == [False]

    @pytest.mark.asyncio
    async def test_closes_the_connection(self) -> None:
        connection = FakeConnection()

        await make_client(connection).query_status()

        assert connection.closed is True


class TestQuerySnapshot:
    @pytest.mark.asyncio
    async def test_reads_carbon_2_live_statistics_from_status_only(self) -> None:
        publisher = Carbon2Publisher(
            {
                "machine_status": {"status": 2, "sub_status": 2075, "progress": 19},
                "print_status": {
                    "filename": "duck.gcode",
                    "uuid": "abc-123",
                    "current_layer": 43,
                    "print_duration": 10427,
                    "remaining_time_sec": 40683,
                    "total_duration": 10599,
                },
            }
        )

        snapshot = await publisher.client().query_snapshot()

        assert snapshot.print.run_id == "abc-123"
        assert snapshot.print.remaining_minutes == 679
        assert snapshot.print.external_current_layer == 43
        assert snapshot.print.external_total_layers is None
        assert publisher.methods == [1002]

    @pytest.mark.asyncio
    async def test_returns_the_same_reading_as_the_legacy_envelope(self) -> None:
        client = make_client()

        legacy = await client.query_status()
        snapshot = await client.query_snapshot()

        assert snapshot == PrinterSnapshot.from_legacy_payload(legacy)


class TestNormalizeStatus:
    @pytest.mark.parametrize(
        ("fans", "expected"),
        [
            ({"ModelFan": 58, "AuxiliaryFan": 0, "BoxFan": 68}, 0.58),
            ({"ModeFan": 50}, 0.5),
            ({"ModelFan": 0}, 0),
            ({"ModelFan": 100}, 1),
            ({"ModelFan": None, "ModeFan": 100}, None),
            ({"PrintFan": 52, "BoxFan": 42}, None),
            ({"ModelFan": True}, None),
            ({"ModelFan": -1}, None),
            ({"ModelFan": 101}, None),
            ({"ModelFan": "50"}, None),
        ],
    )
    def test_reads_only_the_model_fan(self, fans: dict, expected: float | None) -> None:
        status = ElegooCentauriClient.normalize_status(_status(CurrentFanSpeed=fans))
        assert status["fan"]["speed"] == expected

    @pytest.mark.parametrize(
        ("speed", "expected"),
        [
            (50, 0.5),
            (100, 1.0),
            (130, 1.3),
            (160, 1.6),
            (0, None),
            (90, None),
            (None, None),
            (True, None),
            ("100", None),
        ],
    )
    def test_reads_carbon_speed_presets(
        self, speed: object, expected: float | None
    ) -> None:
        source = _status(PrintInfo={"Status": PRINTING_CODE, "PrintSpeedPct": speed})
        status = ElegooCentauriClient.normalize_status(source)
        assert status["gcode_move"]["speed_factor"] == expected

    @pytest.mark.parametrize(
        ("code", "elapsed", "total", "expected"),
        [
            pytest.param(13, 364.98, 4504, 69, id="carbon-status"),
            pytest.param(6, 60, 120, 1, id="paused"),
            pytest.param(13, 0, 61, 2, id="start"),
            pytest.param(13, 119.9, 120, 1, id="final-second"),
            pytest.param(13, 120, 120, 0, id="elapsed"),
        ],
    )
    def test_converts_carbon_ticks_to_remaining_minutes(
        self, code: int, elapsed: float, total: float, expected: int
    ) -> None:
        status = _status(
            PrintInfo={"Status": code, "CurrentTicks": elapsed, "TotalTicks": total}
        )

        stats = ElegooCentauriClient.normalize_status(status)["print_stats"]

        assert stats["remaining_minutes"] == expected

    @pytest.mark.parametrize(
        ("fields", "extras", "expected"),
        [
            pytest.param(
                {"CurrentLayer": 34, "TotalLayer": 438}, {}, (34, 438), id="sample"
            ),
            pytest.param({"TotalLayer": 50}, {}, (None, 50), id="total-only"),
            pytest.param(
                {"CurrentLayer": 0, "TotalLayer": 429},
                {},
                (None, 429),
                id="unset-current",
            ),
            pytest.param({"CurrentLayer": 8}, {}, (8, None), id="current-only"),
            pytest.param(
                {"CurrentLayer": 0, "TotalLayer": 0}, {}, (None, None), id="unset"
            ),
            pytest.param(
                {"CurrentLayer": True, "TotalLayer": 50}, {}, (None, 50), id="bool"
            ),
            pytest.param(
                {"CurrentLayer": 8, "TotalLayer": -1}, {}, (8, None), id="negative"
            ),
            pytest.param({"CurrentLayer": 2**31}, {}, (None, None), id="overflow"),
            pytest.param(
                {"CurrentLayer": 8, "TotalLayer": 7}, {}, (None, None), id="conflict"
            ),
            pytest.param(
                {"CurrentLayer": 8, "TotalLayer": 50},
                {"_cc2": {}},
                (8, None),
                id="cached-file-total",
            ),
        ],
    )
    def test_keeps_only_supported_layer_counters(
        self,
        fields: dict[str, object],
        extras: dict[str, object],
        expected: tuple[int | None, int | None],
    ) -> None:
        status = Status.from_payload(
            {"PrintInfo": {"Status": PRINTING_CODE, **fields}, **extras}
        )

        stats = ElegooCentauriClient.normalize_status(status)["print_stats"]

        assert (
            stats["external_current_layer"],
            stats["external_total_layers"],
        ) == expected

    @pytest.mark.parametrize(
        ("code", "ticks", "duration"),
        [
            pytest.param(PRINTING_CODE, 0, 0, id="printing-just-begun"),
            pytest.param(PRINTING_CODE, 120, 120, id="printing"),
            pytest.param(9, 0, None, id="complete-reset"),
            pytest.param(9, 120, 120, id="complete-kept"),
            pytest.param(8, 0, None, id="stopped-reset"),
            pytest.param(0, 0, None, id="idle"),
        ],
    )
    def test_elapsed_time_reset_at_rest_is_not_a_measurement(
        self, code: int, ticks: int, duration: int | None
    ) -> None:
        status = _status(PrintInfo={"Status": code, "CurrentTicks": ticks})

        stats = ElegooCentauriClient.normalize_status(status)["print_stats"]

        assert stats["print_duration"] == duration

    @pytest.mark.parametrize(
        ("code", "machine"),
        [
            pytest.param(0, 0, id="idle"),
            pytest.param(8, 0, id="stopped"),
            pytest.param(9, 0, id="complete"),
            pytest.param(14, 0, id="error"),
            pytest.param(15, 5, id="busy"),
        ],
    )
    def test_clears_inactive_print_statistics(self, code: int, machine: int) -> None:
        status = _status(
            CurrentStatus=[machine],
            PrintInfo={
                "Status": code,
                "CurrentTicks": 0,
                "TotalTicks": 9749,
                "CurrentLayer": 12,
                "TotalLayer": 165,
            },
        )

        stats = ElegooCentauriClient.normalize_status(status)["print_stats"]

        assert stats["remaining_minutes"] is None
        assert stats["external_current_layer"] is None
        assert stats["external_total_layers"] is None

    @pytest.mark.parametrize(
        "fields",
        [
            pytest.param({"TotalTicks": 61}, id="missing-elapsed"),
            pytest.param({"CurrentTicks": 60}, id="missing-total"),
            pytest.param({"CurrentTicks": True, "TotalTicks": 61}, id="bool-elapsed"),
            pytest.param({"CurrentTicks": 0, "TotalTicks": True}, id="bool-total"),
            pytest.param({"CurrentTicks": 0, "TotalTicks": 0}, id="unset"),
            pytest.param({"CurrentTicks": -1, "TotalTicks": 61}, id="negative"),
            pytest.param({"CurrentTicks": 61, "TotalTicks": 60}, id="overrun"),
            pytest.param({"CurrentTicks": 1, "TotalTicks": 2**31}, id="overflow"),
            pytest.param(
                {"CurrentTicks": 0, "TotalTicks": float("inf")}, id="infinite"
            ),
        ],
    )
    def test_rejects_unusable_carbon_tick_pairs(
        self, fields: dict[str, object]
    ) -> None:
        status = _status(PrintInfo={"Status": PRINTING_CODE, **fields})

        stats = ElegooCentauriClient.normalize_status(status)["print_stats"]

        assert stats["remaining_minutes"] is None

    @pytest.mark.parametrize(
        ("code", "state"),
        [
            (0, "standby"),
            (1, "printing"),
            (5, "paused"),
            (6, "paused"),
            (7, "cancelled"),
            (8, "cancelled"),
            (9, "complete"),
            (10, "printing"),
            (11, "printing"),
            (12, "printing"),
            (13, "printing"),
            (14, "error"),
            (15, "printing"),
            (16, "printing"),
            (17, "printing"),
            (18, "printing"),
            (19, "printing"),
            (20, "printing"),
            (21, "printing"),
            (22, "printing"),
        ],
    )
    def test_translates_every_known_status_code(self, code: int, state: str) -> None:
        """Codes as Elegoo's own SDK (`elegoo-link`) names them."""
        normalized = ElegooCentauriClient.normalize_status(_status(code))

        assert normalized["print_stats"]["state"] == state

    @pytest.mark.parametrize("code", PREPARING_CODES)
    @pytest.mark.parametrize(
        ("machine", "state"),
        [
            pytest.param([1], "printing", id="printing"),
            pytest.param([2, 1], "printing", id="printing-during-a-transfer"),
            pytest.param([], "printing", id="not-reported"),
            pytest.param([0], "standby", id="idle"),
            pytest.param([2], "standby", id="receiving-a-file"),
            pytest.param([5], "busy", id="levelling"),
            pytest.param([9], "busy", id="homing"),
            pytest.param([99], "busy", id="undocumented"),
        ],
    )
    def test_reads_a_preparation_code_with_the_machine_state(
        self, code: int, machine: list[int], state: str
    ) -> None:
        """SDCP keeps the last sub-status, so an idle Carbon can still show one."""
        normalized = ElegooCentauriClient.normalize_status(
            _status(code, CurrentStatus=machine)
        )

        assert normalized["print_stats"]["state"] == state

    def test_reports_a_print_that_has_no_step_yet(self) -> None:
        normalized = ElegooCentauriClient.normalize_status(
            _status(0, CurrentStatus=[1])
        )

        assert normalized["print_stats"]["state"] == "printing"

    @pytest.mark.parametrize(
        ("machine", "step", "state"),
        [
            pytest.param(2, 2801, "printing", id="homing-for-a-print"),
            pytest.param(2, 2901, "printing", id="levelling-for-a-print"),
            pytest.param(2, 1405, "printing", id="heating-for-a-print"),
            pytest.param(1, 0, "standby", id="idle"),
            pytest.param(5, 0, "busy", id="levelling"),
            pytest.param(6, 0, "busy", id="calibrating-pid"),
        ],
    )
    def test_reads_a_carbon_2_preparation_with_its_own_machine_state(
        self, machine: int, step: int, state: str
    ) -> None:
        """The Carbon 2 numbers its machine states differently: 1 is idle."""
        payload = _cc2_status_to_cc1(
            {"machine_status": {"status": machine, "sub_status": step}}
        )

        normalized = ElegooCentauriClient.normalize_status(Status.from_payload(payload))

        assert normalized["print_stats"]["state"] == state

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("machine", "job", "state"),
        [
            pytest.param((2, 2075, 264.0), "printing", "printing", id="canvas-swap"),
            pytest.param((3, 1133, 100.0), "printing", "printing", id="loads-in-print"),
            pytest.param((4, 1144, 100.0), "paused", "paused", id="unloads-in-pause"),
            pytest.param(
                (2, 2502, 264.0), "paused", "paused", id="paused-at-the-chute"
            ),
            pytest.param((3, 1133, 100.0), "", "busy", id="loads-from-the-menu"),
            pytest.param((3, 1136, 100.0), "", "busy", id="load-ends-from-the-menu"),
            pytest.param((4, 1145, 100.0), "", "busy", id="unloads-from-the-menu"),
            pytest.param((3, 1405, 100.0), None, "busy", id="job-not-reported"),
        ],
    )
    async def test_a_carbon_2_filament_operation_is_not_a_pause(
        self, machine: tuple[int, int, float], job: str | None, state: str
    ) -> None:
        """A Canvas swaps filament many times in one print without anybody's help."""
        status, step, head_y = machine
        publisher = Carbon2Publisher(
            {
                "machine_status": {
                    "status": status,
                    "sub_status": step,
                    "progress": 40,
                },
                "gcode_move": {"x": 202.0, "y": head_y, "z": 5.0},
                "print_status": {"filename": "cube.gcode"}
                | ({} if job is None else {"state": job}),
            }
        )

        assert (await publisher.client().query_snapshot()).state == state

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("machine", "job", "state"),
        [
            pytest.param((2, 2504), "error", "error", id="failed"),
            pytest.param((1, 2504), "error", "error", id="failed-now-idle"),
            pytest.param((2, 2504), "cancelled", "cancelled", id="cancelled"),
            pytest.param((2, 2504), "", "cancelled", id="stopped-without-a-result"),
            pytest.param((1, 2504), "", "standby", id="idle-after-the-end"),
            pytest.param((2, 1045), "error", "printing", id="next-print-heating"),
            pytest.param((2, 2075), "error", "printing", id="next-print"),
        ],
    )
    async def test_tells_a_failed_carbon_2_print_from_a_cancelled_one(
        self, machine: tuple[int, int], job: str, state: str
    ) -> None:
        """The firmware ends both with the same step, 2504."""
        status, step = machine
        publisher = Carbon2Publisher(
            {
                "machine_status": {"status": status, "sub_status": step},
                "print_status": {"filename": "cube.gcode", "state": job},
            }
        )

        assert (await publisher.client().query_snapshot()).state == state

    @pytest.mark.parametrize("code", [2, 3, 4, 23, 24, 25, 26, 999])
    def test_reports_an_unrecognised_code_as_unknown(self, code: int) -> None:
        normalized = ElegooCentauriClient.normalize_status(_status(code))

        # A firmware update adding a code must not be silently mapped to a
        # state PrintStash would act on.
        assert normalized["print_stats"]["state"] == "unknown"

    def test_reports_standby_when_the_printer_sends_no_status_at_all(self) -> None:
        normalized = ElegooCentauriClient.normalize_status(object())

        assert normalized["print_stats"]["state"] == "standby"

    def test_surfaces_an_error_string_when_there_is_no_message(self) -> None:
        normalized = ElegooCentauriClient.normalize_status(
            _status(14, Message="", Error="Thermal runaway")
        )

        # The error text is the only thing telling the operator what happened.
        assert normalized["print_stats"]["message"] == "Thermal runaway"

    def test_reports_an_empty_message_when_the_printer_sends_neither(self) -> None:
        normalized = ElegooCentauriClient.normalize_status(_status(13, Message=""))

        # Rendered directly in the UI, so `None` would print as "None".
        assert normalized["print_stats"]["message"] == ""

    @pytest.mark.parametrize(
        ("reported", "progress"), [(0, 0.0), (100, 1.0), (-10, 0.0), (140, 1.0)]
    )
    def test_clamps_progress_into_the_unit_range(
        self, reported: float, progress: float
    ) -> None:
        normalized = ElegooCentauriClient.normalize_status(
            _status(13, PrintInfo={"Status": 13, "Progress": reported})
        )

        assert normalized["virtual_sdcard"] == {"progress": progress}

    @pytest.mark.parametrize(
        "value", [None, "n/a", "NaN", "-inf", float("inf"), True, 10**400]
    )
    def test_reports_no_progress_when_the_printer_sends_something_unusable(
        self, value: object
    ) -> None:
        class Unusable:
            progress = value

        normalized = ElegooCentauriClient.normalize_status(Unusable())

        # A progress bar is not worth a crashed poll loop.
        assert normalized["virtual_sdcard"] == {"progress": None}

    def test_reports_no_duration_when_the_printer_sends_no_print_info(self) -> None:
        normalized = ElegooCentauriClient.normalize_status(object())

        assert normalized["print_stats"]["print_duration"] is None

    def test_reports_no_temperatures_rather_than_raising_when_none_are_sent(
        self,
    ) -> None:
        normalized = ElegooCentauriClient.normalize_status(object())

        assert normalized["heater_bed"] == {"temperature": None, "target": None}


class TestUpload:
    @pytest.mark.asyncio
    async def test_returns_the_remote_name_the_printer_stored(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "cube.gcode"
        source.write_text("G28\n")

        result = await recording_client([]).upload(source, "cube.gcode")

        assert result == {"result": "cube.gcode"}

    @pytest.mark.asyncio
    async def test_opens_the_connection_with_control_enabled(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "cube.gcode"
        source.write_text("G28\n")
        connections: list[FakeConnection] = []

        await recording_client(connections).upload(source, "cube.gcode")

        # The printer rejects an upload on a read-only connection.
        assert [connection.calls[0][0] for connection in connections] == ["upload"]
        assert all(connection.enable_control for connection in connections)


class TestStart:
    @pytest.mark.asyncio
    async def test_starts_a_print_on_a_pycentauri_release_with_no_options(
        self,
    ) -> None:
        connections: list[FakeConnection] = []

        assert await recording_client(connections).start("cube.gcode") == {"ok": True}
        # The old signature takes only the filename; passing the newer options
        # would raise TypeError on this install.
        assert connections[0].calls == [("start", "cube.gcode")]

    @pytest.mark.asyncio
    async def test_sends_the_print_options_a_newer_release_accepts(self) -> None:
        connections: list[FakeConnection] = []

        await recording_client(connections, modern=True).start("cube.gcode")

        # `auto_leveling` and `timelapse` are the defaults PrintStash wants, and
        # `storage="local"` names the file it just uploaded rather than a USB
        # stick that may hold a different file of the same name.
        assert connections[0].calls == [
            (
                "start",
                (
                    "cube.gcode",
                    {"storage": "local", "auto_leveling": True, "timelapse": False},
                ),
            )
        ]

    @pytest.mark.asyncio
    async def test_confirms_a_start_the_carbon_acknowledged(self) -> None:
        socket = CarbonSocket(_answers({"Ack": 0}))

        assert await socket.client().start("cube.gcode") == {"ok": True}
        assert socket.commands == [int(sdcp.Cmd.START_PRINT)]

    @pytest.mark.asyncio
    async def test_confirms_a_start_the_carbon_2_acknowledged(self) -> None:
        publisher = Carbon2Publisher({"error_code": 0})

        assert await publisher.client().start("cube.gcode") == {"ok": True}
        assert publisher.methods == [1020]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "data",
        [
            pytest.param({"Ack": 1}, id="nonzero"),
            pytest.param({"Ack": False}, id="boolean"),
            pytest.param({"Ack": "0"}, id="text"),
            pytest.param({"Ack": None}, id="null"),
            pytest.param({}, id="missing"),
            pytest.param(None, id="no-data"),
        ],
    )
    async def test_an_unsatisfactory_carbon_ack_is_uncertain(
        self, data: object
    ) -> None:
        with pytest.raises(ElegooCentauriError) as error:
            await CarbonSocket(_answers(data)).client().start("cube.gcode")

        assert error.value.code == "dispatch_outcome_unknown"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "respond",
        [
            pytest.param(_stays_silent, id="timeout"),
            pytest.param(_loses_the_connection, id="closed-while-waiting"),
            pytest.param(
                _raises(ConnectionClosedError(None, None)), id="closed-while-sending"
            ),
            pytest.param(_raises(ConnectionResetError("reset")), id="reset"),
            pytest.param(
                _raises(PrinterError("CC2 method 1020 returned error_code=1010")),
                id="unexpected-transport-message",
            ),
        ],
    )
    async def test_a_lost_carbon_reply_is_uncertain(
        self, short_waits, respond: Callable[[Printer, dict[str, Any]], None]
    ) -> None:
        socket = CarbonSocket(respond)

        with pytest.raises(ElegooCentauriError) as error:
            await socket.client().start("cube.gcode")

        assert error.value.code == "dispatch_outcome_unknown"
        assert str(error.value) == "dispatch_outcome_unknown"
        assert socket.commands == [int(sdcp.Cmd.START_PRINT)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "results",
        [
            pytest.param((), id="timeout"),
            pytest.param((None,), id="unreadable-reply"),
            pytest.param(({"error_code": None},), id="null-error-code"),
            pytest.param(({"error_code": "bad"},), id="malformed-error-code"),
        ],
    )
    async def test_a_lost_carbon_2_reply_is_uncertain(
        self, short_waits, results: tuple[object, ...]
    ) -> None:
        publisher = Carbon2Publisher(*results)

        with pytest.raises(ElegooCentauriError) as error:
            await publisher.client().start("cube.gcode")

        assert error.value.code == "dispatch_outcome_unknown"
        assert publisher.methods == [1020]

    @pytest.mark.asyncio
    async def test_a_carbon_2_refusal_stays_definite(self) -> None:
        with pytest.raises(ElegooCentauriError, match="error_code=1010") as error:
            await Carbon2Publisher({"error_code": 1010}).client().start("cube.gcode")

        assert error.value.code == "provider_transport_error"

    @pytest.mark.asyncio
    async def test_a_mainboard_timeout_is_not_a_lost_start(self, short_waits) -> None:
        socket = CarbonSocket(_stays_silent, mainboard_id=None)

        with pytest.raises(ElegooCentauriError) as error:
            await socket.client().start("cube.gcode")

        assert error.value.code == "provider_transport_error"
        assert socket.commands == []

    @pytest.mark.asyncio
    async def test_a_refused_connection_is_not_a_lost_start(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def connect(_host: str, **_kwargs: Any) -> FakeConnection:
            raise ConnectionRefusedError("refused")

        monkeypatch.setattr(Printer, "connect", connect)
        client = ElegooCentauriClient(
            ElegooCentauriConfig(HOST, "elegoo_centauri_carbon")
        )

        with pytest.raises(ElegooCentauriError) as error:
            await client.start("cube.gcode")

        assert error.value.code == "provider_transport_error"


class IndexingPrinter:
    """A Carbon that answers its start commands and status questions from a script."""

    def __init__(self, model: str, *answers: object) -> None:
        self.model = model
        self.starts = 0
        self.checks: list[Status | Exception] = []
        self.questions = 0
        self._answers = list(answers)

    @property
    def missing(self) -> object:
        """How this model says that it cannot find the file."""
        return 1021 if self.model == "elegoo_centauri_carbon_2" else 2

    def answer(self) -> sdcp.ParsedMessage:
        self.starts += 1
        answer = self._answers.pop(0) if self._answers else self.missing
        if isinstance(answer, Exception):
            raise answer
        if self.model == "elegoo_centauri_carbon_2" and answer != 0:
            raise PrinterError(f"CC2 method 1020 returned error_code={answer}")
        return _start_reply({"Ack": answer})

    def status(self) -> Status:
        self.questions += 1
        check = self.checks.pop(0) if self.checks else _status(0, CurrentStatus=[0])
        if isinstance(check, Exception):
            raise check
        return check

    def client(self) -> ElegooCentauriClient:
        printer = self

        class Connection(FakeConnection):
            async def start_print(self, filename: str) -> sdcp.ParsedMessage:
                self._require_control("start_print")
                return printer.answer()

            async def status(self) -> Status:
                return printer.status()

        async def connector(enable_control: bool) -> FakeConnection:
            return Connection(enable_control=enable_control)

        return ElegooCentauriClient(
            ElegooCentauriConfig(HOST, self.model, ACCESS_CODE), connector=connector
        )


@pytest.mark.parametrize(
    ("model", "missing"),
    [("elegoo_centauri_carbon", 2), ("elegoo_centauri_carbon_2", 1021)],
)
class TestStartRightAfterAnUpload:
    @pytest.fixture(autouse=True)
    def no_waits(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(elegoo_module, "_FILE_VISIBLE_WAIT_S", 0)

    @pytest.mark.asyncio
    async def test_starts_once_the_printer_sees_the_file(
        self, model: str, missing: int
    ) -> None:
        printer = IndexingPrinter(model, missing, missing, 0)

        assert await printer.client().start("cube.gcode") == {"ok": True}
        assert printer.starts == 3

    @pytest.mark.asyncio
    async def test_gives_up_with_a_reason_that_proves_no_start(
        self, model: str, missing: int
    ) -> None:
        printer = IndexingPrinter(model)

        with pytest.raises(ElegooCentauriError) as error:
            await printer.client().start("cube.gcode")

        assert error.value.code == FileRefusal.NOT_VISIBLE
        assert printer.starts == 6

    @pytest.mark.asyncio
    async def test_a_lost_reply_after_a_missing_file_is_uncertain(
        self, model: str, missing: int
    ) -> None:
        printer = IndexingPrinter(model, missing, ConnectionResetError("reset"))

        with pytest.raises(ElegooCentauriError) as error:
            await printer.client().start("cube.gcode")

        assert error.value.code == "dispatch_outcome_unknown"
        assert printer.starts == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("shown", "reason"),
        [
            pytest.param(PRINTING_CODE, StartRefusal.BUSY, id="printing"),
            pytest.param(5, StartRefusal.BUSY, id="paused"),
            pytest.param(99, StartRefusal.NOT_READY, id="unreadable"),
        ],
    )
    async def test_never_repeats_a_start_on_a_printer_in_use(
        self, model: str, missing: int, shown: int, reason: StartRefusal
    ) -> None:
        printer = IndexingPrinter(model, missing, 0)
        printer.checks = [_status(shown)]

        with pytest.raises(ElegooCentauriError) as error:
            await printer.client().start("cube.gcode")

        assert error.value.code == reason
        assert printer.starts == 1

    @pytest.mark.asyncio
    async def test_sends_nothing_more_to_a_printer_that_stops_answering(
        self, model: str, missing: int
    ) -> None:
        printer = IndexingPrinter(model, missing, 0)
        printer.checks = [PrinterError("connection closed")]

        with pytest.raises(ElegooCentauriError) as error:
            await printer.client().start("cube.gcode")

        assert error.value.code == StartRefusal.NO_ANSWER
        assert printer.starts == 1


class TestStartAnswersThatAreNeverRepeated:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("ack", [1, 3, 4, 5, 6, 1021])
    async def test_an_original_carbon_answer_with_another_meaning(
        self, ack: int
    ) -> None:
        printer = IndexingPrinter("elegoo_centauri_carbon", ack, 0)

        with pytest.raises(ElegooCentauriError) as error:
            await printer.client().start("cube.gcode")

        assert error.value.code == "dispatch_outcome_unknown"
        assert printer.starts == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("code", [2, 1003, 1009, 1026, 10210])
    async def test_a_carbon_2_refusal_with_another_meaning(self, code: int) -> None:
        printer = IndexingPrinter("elegoo_centauri_carbon_2", code, 0)

        with pytest.raises(ElegooCentauriError, match=f"error_code={code}"):
            await printer.client().start("cube.gcode")

        assert printer.starts == 1

    @pytest.mark.asyncio
    async def test_a_first_answer_that_accepts_asks_nothing_else(self) -> None:
        printer = IndexingPrinter("elegoo_centauri_carbon", 0)

        await printer.client().start("cube.gcode")

        assert printer.starts == 1
        assert printer.questions == 0


class TestPause:
    @pytest.mark.asyncio
    async def test_pauses_over_a_control_connection(self) -> None:
        connections: list[FakeConnection] = []

        assert await recording_client(connections).pause() == {"ok": True}
        assert connections[0].calls == [("pause", None)]


class TestResume:
    @pytest.mark.asyncio
    async def test_resumes_over_a_control_connection(self) -> None:
        connections: list[FakeConnection] = []

        assert await recording_client(connections).resume() == {"ok": True}
        assert connections[0].calls == [("resume", None)]


class TestCancel:
    @pytest.mark.asyncio
    async def test_sends_stop_rather_than_cancel(self) -> None:
        connections: list[FakeConnection] = []

        assert await recording_client(connections).cancel() == {"ok": True}
        # There is no cancel in this protocol; `stop` is it.
        assert connections[0].calls == [("stop", None)]


class TestCloseQuietly:
    @pytest.mark.asyncio
    async def test_logs_a_close_failure_instead_of_raising(self) -> None:
        class UncloseableConnection(FakeConnection):
            async def close(self) -> None:
                raise RuntimeError("socket already gone")

        logger = logging.getLogger("test.elegoo.close")
        records: list[str] = []
        logger.addHandler(_Collector(records))
        logger.setLevel(logging.DEBUG)

        await make_client(UncloseableConnection(), logger=logger).query_status()

        # Debug, not a warning: a close that fails after a successful read is
        # not the operator's problem, and the read's result still stands.
        assert any("close failed" in record for record in records)


class TestSubscribeStatus:
    @pytest.mark.asyncio
    async def test_a_connection_lost_while_asking_for_the_canvas_is_an_outage(
        self,
    ) -> None:
        class Connection(FakeConnection):
            async def watch(self) -> AsyncIterator[object]:
                while True:
                    yield Status.from_payload({"AmsConnectStatus": 1})
                    await asyncio.sleep(0)

            async def _request(self, *_args: object, **_kwargs: object) -> object:
                raise ConnectionClosedError(None, None)

        connection = Connection()

        async def connector(_enable_control: bool) -> Any:
            return connection

        async def ignore(_status: dict[str, Any]) -> None:
            return None

        client = ElegooCentauriClient(
            ElegooCentauriConfig(HOST, "elegoo_centauri_carbon"), connector=connector
        )
        async with asyncio.timeout(2):
            with pytest.raises(ElegooCentauriError) as error:
                await client.subscribe_status(ignore)

        assert error.value.code == "provider_transport_error"

    @pytest.mark.asyncio
    async def test_resets_carbon_2_progress_on_a_new_run(self) -> None:
        publisher = Carbon2Publisher(
            {
                "machine_status": {"status": 2, "progress": 81},
                "print_status": {"uuid": "a", "print_duration": 102},
            }
        )
        stop = asyncio.Event()
        readings: list[float | None] = []

        async def collect(status: dict[str, Any]) -> None:
            readings.append(status["virtual_sdcard"]["progress"])
            if len(readings) == 1:
                push = publisher._printer._apply_push
                push({"heater_bed": {"temperature": 54}})
                push({"print_status": {"uuid": "b"}})
                push(
                    {
                        "machine_status": {"progress": 4},
                        "print_status": {"print_duration": 10},
                    }
                )
                push({"print_status": {"print_duration": 0}})
                push({"machine_status": {"progress": 100, "status": 1}})
                push({"machine_status": {"status": 2}})
                push({"print_status": {"uuid": "c"}, "machine_status": {"progress": 0}})
            elif len(readings) == 8:
                stop.set()

        await publisher.client().subscribe_status(collect, stop_event=stop)

        assert readings == [0.81, 0.81, None, 0.04, None, 1.0, None, 0.0]
        assert set(publisher.methods) <= {1002, 2005}

    @pytest.mark.asyncio
    async def test_keeps_the_native_fan_with_each_push(self) -> None:
        publisher = Carbon2Publisher({"machine_status": {"status": 2}})
        stop = asyncio.Event()
        readings: list[tuple[float | None, float | None]] = []

        async def collect(status: dict[str, Any]) -> None:
            readings.append(
                (status["fan"]["speed"], status["virtual_sdcard"]["progress"])
            )
            if len(readings) == 1:
                push = publisher._printer._apply_push
                push(
                    {
                        "fans": {"fan": {"speed": 25.5}},
                        "machine_status": {"progress": 0},
                    }
                )
                push({"heater_bed": {"temperature": 55}})
                push(
                    {
                        "fans": {"fan": {"speed": 127.5}},
                        "machine_status": {"progress": 5},
                    }
                )
                push({"fans": {"fan": {"speed": 252}}})
            elif len(readings) == 5:
                stop.set()

        await publisher.client().subscribe_status(collect, stop_event=stop)

        assert readings == [
            (None, None),
            (0.1, 0.0),
            (0.1, 0.0),
            (0.5, 0.05),
            (252 / 255, 0.05),
        ]
        assert set(publisher.methods) <= {1002, 2005}

    @pytest.mark.asyncio
    async def test_isolates_carbon_2_statistics_across_pushes(self) -> None:
        publisher = Carbon2Publisher(
            {
                "machine_status": {"status": 2},
                "print_status": {
                    "uuid": "a",
                    "filename": "cube.gcode",
                    "remaining_time_sec": 61,
                    "current_layer": 8,
                },
            }
        )
        stop = asyncio.Event()
        readings: list[tuple[str, int | None, int | None]] = []

        async def collect(status: dict[str, Any]) -> None:
            stats = status["print_stats"]
            readings.append(
                (
                    stats["run_id"],
                    stats["remaining_minutes"],
                    stats["external_current_layer"],
                )
            )
            if len(readings) == 1:
                push = publisher._printer._apply_push
                push({"heater_bed": {"temperature": 54}})
                push({"print_status": {"remaining_time_sec": None}})
                push({"print_status": {"remaining_time_sec": 60}})
                push({"print_status": {"uuid": "b", "current_layer": 1}})
                push(
                    {
                        "print_status": {
                            "filename": "part.gcode",
                            "remaining_time_sec": 121,
                        }
                    }
                )
                push({"print_status": {"print_duration": 20}})
                push({"print_status": {"print_duration": 0}})
                push({"print_status": {"remaining_time_sec": 420}})
                push({"machine_status": {"status": 1}})
                push({"machine_status": {"status": 2}})
            elif len(readings) == 11:
                stop.set()

        await publisher.client().subscribe_status(collect, stop_event=stop)

        assert readings == [
            ("a", 2, 8),
            ("a", 2, 8),
            ("a", None, 8),
            ("a", 1, 8),
            ("b", None, 1),
            ("b", 3, None),
            ("b", 3, None),
            ("b", None, None),
            ("b", 7, None),
            ("b", None, None),
            ("b", None, None),
        ]
        assert set(publisher.methods) <= {1002, 2005}

    @pytest.mark.asyncio
    async def test_distinguishes_queued_carbon_2_readings(self) -> None:
        publisher = Carbon2Publisher({"machine_status": {"status": 2}})
        stop = asyncio.Event()
        readings: list[float | None] = []

        async def collect(status: dict[str, Any]) -> None:
            readings.append(status["virtual_sdcard"]["progress"])
            if len(readings) == 1:
                publisher._printer._apply_push({"heater_bed": {"temperature": 54}})
                publisher._printer._apply_push({"machine_status": {"progress": 25}})
                publisher._printer._apply_push({"machine_status": {"progress": 0}})
            elif len(readings) == 4:
                stop.set()

        await publisher.client().subscribe_status(collect, stop_event=stop)

        assert readings == [None, None, 0.25, 0.0]

    @pytest.mark.asyncio
    async def test_rejects_malformed_carbon_2_stream(self) -> None:
        publisher = Carbon2Publisher(
            {"machine_status": {"status": 2, "progress": "bad"}}
        )

        with pytest.raises(ElegooCentauriError) as error:
            await publisher.client().subscribe_status(_ignore)

        assert error.value.code == "provider_invalid_response"
        assert "bad" not in str(error.value)

    @pytest.mark.asyncio
    async def test_keeps_the_subscribers_own_errors(self) -> None:
        connection = FakeConnection()

        async def fail(_status: dict[str, Any]) -> None:
            raise ValueError("subscriber error")

        with pytest.raises(ValueError, match="subscriber error"):
            await make_client(connection).subscribe_status(fail)

        assert connection.closed is True

    @pytest.mark.asyncio
    async def test_delivers_the_watched_status(self) -> None:
        stop = asyncio.Event()
        received: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            received.append(status)
            stop.set()

        await make_client(FakeConnection(_status(6))).subscribe_status(
            on_status, stop_event=stop
        )

        assert [status["print_stats"]["state"] for status in received] == ["paused"]

    @pytest.mark.asyncio
    async def test_closes_the_connection_when_the_watch_ends(self) -> None:
        stop = asyncio.Event()
        connection = FakeConnection()

        async def on_status(_status: dict[str, Any]) -> None:
            stop.set()

        await make_client(connection).subscribe_status(on_status, stop_event=stop)

        assert connection.closed is True

    @pytest.mark.asyncio
    async def test_reports_a_printer_error_raised_by_the_watch(self) -> None:
        class RefusingConnection(FakeConnection):
            async def watch(self):
                raise PrinterError("watch rejected")
                yield  # pragma: no cover - generator marker

        connection = RefusingConnection()
        client = make_client(connection)

        with pytest.raises(ElegooCentauriError):
            await client.subscribe_status(_ignore)

        assert connection.closed is True

    @pytest.mark.asyncio
    async def test_reports_a_network_drop_during_the_watch(self) -> None:
        class DroppingConnection(FakeConnection):
            async def watch(self):
                raise OSError("connection reset")
                yield  # pragma: no cover - generator marker

        connection = DroppingConnection()
        client = make_client(connection)

        with pytest.raises(ElegooCentauriError):
            await client.subscribe_status(_ignore)

        assert connection.closed is True

    @pytest.mark.asyncio
    async def test_reports_a_silent_watch_after_receiving_status(
        self, monkeypatch
    ) -> None:
        class SilentConnection(FakeConnection):
            async def watch(self):
                yield self.current_status
                await asyncio.Event().wait()

        monkeypatch.setattr(elegoo_module, "_STATUS_UPDATE_TIMEOUT", 0.01)
        connection = SilentConnection(_status(6))
        received = []

        async def on_status(status: dict[str, Any]) -> None:
            received.append(status)

        async with asyncio.timeout(1):
            with pytest.raises(
                ElegooCentauriError, match="status stream timed out"
            ) as error:
                await make_client(connection).subscribe_status(on_status)

        assert error.value.code == "provider_transport_error"
        assert [status["print_stats"]["state"] for status in received] == ["paused"]
        assert connection.closed is True


class TestSubscribeSnapshots:
    @pytest.mark.asyncio
    async def test_delivers_a_typed_snapshot(self) -> None:
        stop = asyncio.Event()
        received: list[PrinterSnapshot] = []

        async def on_snapshot(snapshot: PrinterSnapshot) -> None:
            received.append(snapshot)
            stop.set()

        await make_client(FakeConnection(_status(6))).subscribe_snapshots(
            on_snapshot, stop_event=stop
        )

        assert [snapshot.state for snapshot in received] == ["paused"]


class _ReplyMessage:
    """What pycentauri's SDCP ``_request`` returns: the parsed inner message."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.inner = {"Data": data}


class HistoryConnection(FakeConnection):
    """A Carbon answering SDCP 320 (task IDs) and 321 (task details)."""

    def __init__(
        self,
        details: list[dict[str, Any]],
        status: Status | None = None,
    ) -> None:
        super().__init__(status or _status(code=0), enable_control=False)
        self.details = {detail["TaskId"]: detail for detail in details}
        self.requests: list[tuple[int, dict[str, Any]]] = []

    async def wait_for_mainboard(self) -> str:
        return MAINBOARD_ID

    async def _request(
        self, cmd: int, data: dict[str, Any], mainboard_id: str
    ) -> _ReplyMessage:
        assert mainboard_id == MAINBOARD_ID
        self.requests.append((cmd, data))
        if cmd == 320:
            # Newest first, as the printer lists them.
            return _ReplyMessage({"HistoryData": list(reversed(self.details))})
        if cmd == 321:
            return _ReplyMessage(
                {"HistoryDetailList": [self.details[i] for i in data["Id"]]}
            )
        raise AssertionError(f"unexpected SDCP command {cmd}")


class CC2HistoryConnection(FakeConnection):
    def __init__(self, tasks: list[dict[str, Any]]) -> None:
        super().__init__(_status(code=0), enable_control=False)
        self.tasks = tasks
        self.methods: list[int] = []

    async def _cc2_request(self, method: int, params: dict[str, Any]) -> dict[str, Any]:
        self.methods.append(method)
        return {"history_task_list": self.tasks}


def _detail(task_id: str, begin: int, status: int = 1, **extra: Any) -> dict[str, Any]:
    return {
        "TaskId": task_id,
        "TaskName": f"/local/{task_id}.gcode",
        "BeginTime": begin,
        "EndTime": begin + 600,
        "TaskStatus": status,
        **extra,
    }


class TestPrintHistory:
    @pytest.mark.asyncio
    async def test_reads_carbon_tasks_with_their_ids_oldest_first(self) -> None:
        connection = HistoryConnection(
            [_detail("a", 1_700_000_000), _detail("b", 1_700_001_000, status=3)]
        )

        page = await make_client(connection).print_history(since=None, limit=10)

        assert [(run.run_id, run.filename) for run in page.runs] == [
            ("a", "a.gcode"),
            ("b", "b.gcode"),
        ]
        assert page.runs[0].started_at == datetime.fromtimestamp(1_700_000_000, tz=UTC)
        assert page.runs[0].total_duration_s == 600
        # SDCP status 3 is a run stopped before its last layer.
        assert [run.outcome for run in page.runs] == [
            RunOutcome.COMPLETED,
            RunOutcome.CANCELLED,
        ]
        assert page.complete is True
        assert connection.closed is True

    @pytest.mark.asyncio
    async def test_sends_only_the_specified_history_commands(self) -> None:
        details = [_detail(f"t{index}", 1_700_000_000 + index) for index in range(45)]
        connection = HistoryConnection(details)

        await make_client(connection).print_history(since=None, limit=100)

        # An unknown command can crash the printer's daemon: only 320, then
        # 321 in batches small enough for one reply.
        assert [cmd for cmd, _data in connection.requests] == [320, 321, 321, 321]
        assert [len(data["Id"]) for cmd, data in connection.requests if cmd == 321] == [
            20,
            20,
            5,
        ]

    @pytest.mark.asyncio
    async def test_reads_nothing_while_the_printer_prints(self) -> None:
        connection = HistoryConnection(
            [_detail("a", 1_700_000_000)], status=_status(code=PRINTING_CODE)
        )

        with pytest.raises(ElegooCentauriError) as raised:
            await make_client(connection).print_history(since=None, limit=10)

        assert raised.value.code == "provider_busy"
        assert connection.requests == []
        assert connection.closed is True

    @pytest.mark.asyncio
    async def test_skips_tasks_without_an_outcome_or_start(self) -> None:
        connection = HistoryConnection(
            [
                _detail("other", 1_700_000_000, status=0),
                _detail("nostart", 0),
                _detail("failed", 1_700_002_000, status=2),
            ]
        )

        page = await make_client(connection).print_history(since=None, limit=10)

        assert [(run.run_id, run.outcome) for run in page.runs] == [
            ("failed", RunOutcome.FAILED)
        ]

    @pytest.mark.asyncio
    async def test_a_full_page_continues_after_the_cursor(self) -> None:
        connection = HistoryConnection(
            [_detail(f"t{index}", 1_700_000_000 + index * 100) for index in range(4)]
        )
        since = datetime.fromtimestamp(1_700_000_100, tz=UTC)

        page = await make_client(connection).print_history(since=since, limit=1)

        # Strictly after the cursor, and a full page says more may follow.
        assert [run.run_id for run in page.runs] == ["t2"]
        assert page.complete is False

    @pytest.mark.asyncio
    async def test_reads_carbon_2_history_from_method_1036(self) -> None:
        connection = CC2HistoryConnection(
            [
                {
                    "task_id": "uuid-1",
                    "task_name": "cube.gcode",
                    "task_status": 2,
                    "begin_time": 1_700_000_000,
                    "end_time": 1_700_000_300,
                },
                {"task_id": "uuid-2", "task_name": "cube.gcode", "task_status": 7},
            ]
        )
        client = make_client(
            connection, model="elegoo_centauri_carbon_2", access_code=ACCESS_CODE
        )

        page = await client.print_history(since=None, limit=10)

        assert connection.methods == [1036]
        assert [(run.run_id, run.outcome) for run in page.runs] == [
            ("uuid-1", RunOutcome.CANCELLED)
        ]

    @pytest.mark.asyncio
    async def test_reads_millisecond_times_as_seconds(self) -> None:
        connection = HistoryConnection([_detail("a", 1_700_000_000_000)])

        page = await make_client(connection).print_history(since=None, limit=10)

        assert page.runs[0].started_at == datetime.fromtimestamp(1_700_000_000, tz=UTC)

    @pytest.mark.asyncio
    async def test_an_end_before_the_start_is_not_a_run_end(self) -> None:
        connection = HistoryConnection([_detail("a", 1_700_000_000, EndTime=5)])

        page = await make_client(connection).print_history(since=None, limit=10)

        assert page.runs[0].finished_at is None

    @pytest.mark.asyncio
    async def test_skips_entries_that_are_not_task_records(self) -> None:
        class Garbled(HistoryConnection):
            async def _request(
                self, cmd: int, data: dict[str, Any], mainboard_id: str
            ) -> _ReplyMessage:
                if cmd == 321:
                    return _ReplyMessage(
                        {"HistoryDetailList": ["junk", self.details["a"]]}
                    )
                return await super()._request(cmd, data, mainboard_id)

        carbon = await make_client(
            Garbled([_detail("a", 1_700_000_000)])
        ).print_history(since=None, limit=10)
        carbon_2 = await make_client(
            CC2HistoryConnection(
                [
                    "junk",
                    {
                        "task_id": "u",
                        "task_name": "cube.gcode",
                        "task_status": 1,
                        "begin_time": 1_700_000_000,
                    },
                ]  # type: ignore[list-item]
            ),
            model="elegoo_centauri_carbon_2",
            access_code=ACCESS_CODE,
        ).print_history(since=None, limit=10)

        assert [run.run_id for run in carbon.runs] == ["a"]
        assert [run.run_id for run in carbon_2.runs] == ["u"]

    @pytest.mark.asyncio
    async def test_rejects_a_page_of_no_runs(self) -> None:
        connection = HistoryConnection([])

        with pytest.raises(ValueError, match="positive"):
            await make_client(connection).print_history(since=None, limit=0)


class TestRunIdentity:
    def test_reports_the_task_id_of_the_current_run(self) -> None:
        status = _status(
            PrintInfo={
                "Status": PRINTING_CODE,
                "Filename": "cube.gcode",
                "Progress": 25,
                "CurrentTicks": 120,
                "TaskId": "295cb186-daf5-4b84-9668-59a520e4640a",
            }
        )

        print_stats = ElegooCentauriClient.normalize_status(status)["print_stats"]

        assert print_stats["run_id"] == "295cb186-daf5-4b84-9668-59a520e4640a"

    def test_an_empty_task_id_is_no_identity(self) -> None:
        status = _status(
            PrintInfo={"Status": 0, "Filename": "", "Progress": 0, "TaskId": " "}
        )

        print_stats = ElegooCentauriClient.normalize_status(status)["print_stats"]

        assert print_stats["run_id"] is None


class TestCapabilities:
    def test_reads_print_history(self) -> None:
        assert ELEGOO_CENTAURI_CAPABILITIES.can_import_history

    def test_satisfies_the_neutral_printer_protocol(self) -> None:
        client = ElegooCentauriFactory().build(
            ElegooCentauriConfig(HOST, "elegoo_centauri_carbon")
        )

        assert isinstance(client, PrinterClient)


class TestElegooCentauriFactory:
    def test_builds_an_elegoo_client(self) -> None:
        config = ElegooCentauriConfig(HOST, "elegoo_centauri_carbon")

        client = ElegooCentauriFactory().build(config)

        assert isinstance(client, ElegooCentauriClient)
        assert client.config is config

    def test_passes_injected_dependencies_through_to_the_client(self) -> None:
        logger = logging.getLogger("test.elegoo.factory")

        async def connector(_enable_control: bool) -> FakeConnection:
            return FakeConnection()

        client = ElegooCentauriFactory(connector=connector, logger=logger).build(
            ElegooCentauriConfig(HOST, "elegoo_centauri_carbon")
        )

        assert client._connector is connector
        assert client._logger is logger

    def test_advertises_the_capabilities_before_building_a_client(self) -> None:
        assert ElegooCentauriFactory().capabilities is ELEGOO_CENTAURI_CAPABILITIES

    def test_refuses_a_configuration_for_another_provider(self) -> None:
        with pytest.raises(ProviderError) as error:
            ElegooCentauriFactory().build(
                OctoPrintConfig("http://octoprint.local", "key")
            )

        assert error.value.code == "provider_config_mismatch"


class _Collector(logging.Handler):
    def __init__(self, into: list[str]) -> None:
        super().__init__()
        self._into = into

    def emit(self, record: logging.LogRecord) -> None:
        self._into.append(record.getMessage())


def _uninspectable() -> Any:
    """A callable whose signature cannot be retrieved."""

    class Uninspectable:
        # `inspect.signature` raises TypeError when this attribute is not a
        # Signature, which is how a wrapped or C-implemented callable reaches
        # the fall-through branch.
        __signature__ = "not a signature"

        async def __call__(self, host: str) -> str:
            return host

    return Uninspectable()


async def _ignore(_status: dict[str, Any]) -> None:
    return None


class TestConnect:
    """The real `_connect`, which is where credentials and errors are decided."""

    def test_second_generation_requires_an_access_code(self) -> None:
        from printstash_core.printers.models import ProviderError

        # Refused when the *config* is built, not when the connection is opened —
        # which is earlier and better: the failure lands in the settings form
        # rather than mid-queue, and no connection is spent discovering it.
        with pytest.raises(ProviderError) as caught:
            ElegooCentauriConfig(
                host="printer.invalid",
                model="elegoo_centauri_carbon_2",
                access_code=None,
                mainboard_id=None,
            )

        assert "credentials_missing" in str(caught.value)

    @pytest.mark.asyncio
    async def test_maps_an_auth_shaped_printer_error_to_an_auth_code(
        self, monkeypatch
    ) -> None:
        async def refuse(*_args: object, **_kwargs: object):
            raise PrinterError("access code rejected")

        monkeypatch.setattr(Printer, "connect", staticmethod(refuse))
        client = ElegooCentauriClient(
            ElegooCentauriConfig(
                host="printer.invalid",
                model="elegoo_centauri_carbon",
                access_code=None,
                mainboard_id=None,
            )
        )

        # From the user's side a wrong access code and a refusing printer are the
        # same thing to fix, so both surface as an authentication failure — which
        # is the code that prompts for credentials exactly once.
        with pytest.raises(ElegooCentauriError) as caught:
            await client.query_status()

        assert caught.value.code == "provider_authentication_failed"

    @pytest.mark.asyncio
    async def test_maps_any_other_printer_error_to_a_transport_code(
        self, monkeypatch
    ) -> None:
        async def refuse(*_args: object, **_kwargs: object):
            raise PrinterError("mainboard busy")

        monkeypatch.setattr(Printer, "connect", staticmethod(refuse))
        client = ElegooCentauriClient(
            ElegooCentauriConfig(
                host="printer.invalid",
                model="elegoo_centauri_carbon",
                access_code=None,
                mainboard_id=None,
            )
        )

        # Not an auth problem: prompting for credentials here would send the user
        # to fix something that is already correct.
        with pytest.raises(ElegooCentauriError) as caught:
            await client.query_status()

        assert caught.value.code == "provider_transport_error"

    @pytest.mark.asyncio
    async def test_reports_a_network_failure_as_a_provider_error(
        self, monkeypatch
    ) -> None:
        async def unreachable(*_args: object, **_kwargs: object):
            raise OSError("no route to host")

        monkeypatch.setattr(Printer, "connect", staticmethod(unreachable))
        client = ElegooCentauriClient(
            ElegooCentauriConfig(
                host="printer.invalid",
                model="elegoo_centauri_carbon",
                access_code=None,
                mainboard_id=None,
            )
        )

        with pytest.raises(ElegooCentauriError):
            await client.query_status()

    @pytest.mark.asyncio
    async def test_reports_a_timeout_as_a_provider_error(self, monkeypatch) -> None:
        async def too_slow(*_args: object, **_kwargs: object):
            raise asyncio.TimeoutError

        monkeypatch.setattr(Printer, "connect", staticmethod(too_slow))
        client = ElegooCentauriClient(
            ElegooCentauriConfig(
                host="printer.invalid",
                model="elegoo_centauri_carbon",
                access_code=None,
                mainboard_id=None,
            )
        )

        with pytest.raises(ElegooCentauriError):
            await client.query_status()


class TestWithConnection:
    """Whatever happens, the connection closes — the printer grants few of them."""

    def _client(self, connection) -> ElegooCentauriClient:
        async def connector(_enable_control: bool):
            return connection

        return ElegooCentauriClient(
            ElegooCentauriConfig(
                host="printer.invalid",
                model="elegoo_centauri_carbon",
                access_code=None,
                mainboard_id=None,
            ),
            connector=connector,
        )

    @pytest.mark.asyncio
    async def test_closes_the_connection_after_a_read(self) -> None:
        connection = FakeConnection()

        await self._client(connection).query_status()

        # Leaking a connection leaves the printer unreachable until it is
        # power-cycled, which the user experiences as broken hardware.
        assert connection.closed is True

    @pytest.mark.asyncio
    async def test_closes_the_connection_after_a_failed_action(self) -> None:
        connection = FakeConnection(enable_control=False)
        client = self._client(connection)

        with pytest.raises(ElegooCentauriError):
            await client.pause()

        assert connection.closed is True

    @pytest.mark.asyncio
    async def test_swallows_a_failure_raised_by_the_close_itself(self) -> None:
        class UncloseableConnection(FakeConnection):
            async def close(self) -> None:
                raise RuntimeError("socket already gone")

        connection = UncloseableConnection()

        # A close error must not mask the result of an operation that already
        # succeeded — the caller has a valid status either way.
        snapshot = await self._client(connection).query_snapshot()

        assert isinstance(snapshot, PrinterSnapshot)

    @pytest.mark.asyncio
    async def test_reports_a_network_drop_mid_action(self) -> None:
        class DroppingConnection(FakeConnection):
            async def pause(self) -> dict[str, Any]:
                raise OSError("connection reset")

        connection = DroppingConnection()
        client = self._client(connection)

        with pytest.raises(ElegooCentauriError):
            await client.pause()

        assert connection.closed is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("lose", [_stays_silent, _loses_the_connection])
    @pytest.mark.parametrize("command", ["pause", "resume", "cancel"])
    async def test_a_lost_reply_to_another_command_is_unconfirmed(
        self, short_waits, command: str, lose
    ) -> None:
        socket = CarbonSocket(lose)

        with pytest.raises(ElegooCentauriError) as error:
            await getattr(socket.client(), command)()

        assert error.value.code == "printer_command_unconfirmed"
        assert len(socket.commands) == 1

    @pytest.mark.asyncio
    async def test_a_command_that_never_left_is_a_transport_error(
        self, short_waits
    ) -> None:
        socket = CarbonSocket(_stays_silent, mainboard_id=None)

        with pytest.raises(ElegooCentauriError) as error:
            await socket.client().pause()

        assert (error.value.code, socket.commands) == ("provider_transport_error", [])

    @pytest.mark.asyncio
    async def test_a_refused_carbon_2_command_stays_definite(self) -> None:
        with pytest.raises(ElegooCentauriError) as error:
            await Carbon2Publisher({"error_code": 1010}).client().pause()

        assert error.value.code == "provider_transport_error"


class TestWithConnectionErrorPassThrough:
    @pytest.mark.asyncio
    async def test_does_not_reclassify_an_error_the_action_already_named(
        self,
    ) -> None:
        class RefusingConnection(FakeConnection):
            async def status(self) -> Status:
                raise ElegooCentauriError(
                    "already classified", code="provider_credentials_missing"
                )

        connection = RefusingConnection()
        client = make_client(connection)

        with pytest.raises(ElegooCentauriError) as error:
            await client.query_status()

        # Wrapping it again would flatten a specific cause into a generic
        # transport error and lose the prompt it was meant to trigger.
        assert error.value.code == "provider_credentials_missing"
        assert connection.closed is True


class TestUnsupportedActions:
    """A beta provider says what it cannot do rather than failing obscurely."""

    def _client(self) -> ElegooCentauriClient:
        async def connector(_enable_control: bool):
            return FakeConnection()

        return ElegooCentauriClient(
            ElegooCentauriConfig(
                host="printer.invalid",
                model="elegoo_centauri_carbon",
                access_code=None,
                mainboard_id=None,
            ),
            connector=connector,
        )

    @pytest.mark.parametrize(
        "action",
        [
            pytest.param("list_files", id="list-files"),
            pytest.param("delete_file", id="delete-file"),
            pytest.param("run_gcode", id="run-gcode"),
            pytest.param("emergency_stop", id="emergency-stop"),
            pytest.param("server_config", id="server-config"),
            pytest.param("printer_config", id="printer-config"),
        ],
    )
    @pytest.mark.asyncio
    async def test_refuses_an_action_the_printer_does_not_expose(
        self, action: str
    ) -> None:
        client = self._client()
        target = getattr(client, action)

        # The capability block already tells the UI to hide these, so reaching
        # one means something bypassed it — which must be an explicit refusal,
        # not a silent no-op that looks like success.
        takes_argument = action in {"delete_file", "run_gcode"}

        with pytest.raises(ElegooCentauriError):
            await (target("x") if takes_argument else target())
