"""Integration pack for Centauri CC1 SDCP WebSocket and CC2 connection seam."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import pycentauri.client as pycentauri_client
import pytest
from printstash_core.printers.material_stations import (
    STATION_STATUS_KEY,
    StationSlots,
    StationUnread,
)
from websockets.asyncio.client import connect

from app.db.models import PrinterProvider
from app.modules.printing.elegoo_centauri import ElegooCentauriClient
from app.modules.printing.printer_provider import (
    ElegooCentauriProvider,
    ProviderError,
    build_provider_registry,
    get_provider_client,
    status_from_reply,
)
from tests.factories import printer_config
from tests.fakes.mock_centauri import (
    CC2_CANVAS_STATUS,
    MockCanvas,
    SimulatedCC2Broker,
    _CC2Session,
    make_connector,
    start_cc1_server,
)
from tests.fakes.print_sim import PrintSim

REMOTE = "demo.gcode"
REGISTRY = build_provider_registry()


class TestQueryStatus:
    @pytest.mark.asyncio
    async def test_carbon_2_clears_missing_live_statistics(self, monkeypatch) -> None:
        sim = PrintSim(total_mm=1000.0, total_seconds=10.0, print_seconds=5.0)
        sim.start(REMOTE)
        SimulatedCC2Broker(sim).install(monkeypatch)
        provider = _carbon_2()

        status = status_from_reply(await provider.query_status())

        assert status is not None
        stats = status["print_stats"]
        assert isinstance(stats, dict)
        assert stats["filename"] == REMOTE
        assert stats["remaining_minutes"] is None
        assert stats["external_current_layer"] is None
        assert stats["external_total_layers"] is None

    @pytest.mark.asyncio
    async def test_carbon_2_says_what_it_does_until_it_stops(self, monkeypatch) -> None:
        sim = PrintSim(total_mm=1000.0, total_seconds=10.0, print_seconds=60.0)
        sim.start(REMOTE)
        broker = SimulatedCC2Broker(sim)
        broker.install(monkeypatch)
        broker.step = 1405
        client = ElegooCentauriClient(
            "192.0.2.10", model="elegoo_centauri_carbon_2", access_code="mock"
        )

        heating = (await client.query_status())["result"]["status"]
        sim.pause()
        broker.step, broker.exceptions = None, [109, 1211, 1299]
        stopped = (await client.query_status())["result"]["status"]

        assert heating["print_stats"]["stage"] == "bed_heating"
        assert heating["faults"] == {"active": [], "maintenance": []}
        assert stopped["print_stats"]["stage"] is None
        assert stopped["print_stats"]["message"] == "1211"
        assert [
            (fault["code"], fault["cause"]) for fault in stopped["faults"]["active"]
        ] == [("1211", "filament_runout"), ("1299", None)]
        assert stopped["faults"]["maintenance"] == [
            {"code": "109", "task": "replace_air_filter"}
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("print_info", "stage", "cause"),
        [
            pytest.param({"Status": 16}, "heating", None, id="heating"),
            pytest.param(
                {"Status": 14, "ErrorNumber": 1}, None, "file_damaged", id="failed"
            ),
        ],
    )
    async def test_carbon_names_its_step_or_its_error(
        self, monkeypatch, print_info, stage, cause
    ) -> None:
        sim = PrintSim(total_mm=1000.0, total_seconds=10.0, print_seconds=60.0)
        sim.start(REMOTE)
        running = start_cc1_server(sim, print_info=print_info)
        monkeypatch.setattr(pycentauri_client, "WS_PORT", running.port)
        client = ElegooCentauriClient("127.0.0.1", model="elegoo_centauri_carbon")
        try:
            status = (await client.query_status())["result"]["status"]
        finally:
            running.stop()

        assert status["print_stats"]["stage"] == stage
        assert [fault["cause"] for fault in status["faults"]["active"]] == (
            [cause] if cause else []
        )


class TestStart:
    def test_cc1_real_sdcp_websocket_round_trip(self, monkeypatch) -> None:
        sim = PrintSim(total_mm=1000.0, total_seconds=10.0, print_seconds=5.0)
        running = start_cc1_server(sim)
        monkeypatch.setattr(pycentauri_client, "WS_PORT", running.port)
        provider = ElegooCentauriProvider(
            ElegooCentauriClient("127.0.0.1", model="elegoo_centauri_carbon")
        )
        try:

            async def _run() -> None:
                await provider.start(REMOTE)
                await _wait_state(provider, "printing")
                await provider.pause()
                await _wait_state(provider, "paused")
                await provider.resume()
                await _wait_state(provider, "printing")
                await provider.cancel()
                await _wait_state(provider, "cancelled")

            asyncio.run(_run())
        finally:
            running.stop()

    def test_send_print_completes(self) -> None:
        sim = PrintSim(total_mm=1000.0, total_seconds=10.0, print_seconds=1.0)
        provider, connection = _provider(sim)

        async def _run() -> None:
            await provider.start(REMOTE)
            assert connection.calls[0] == (
                "start_print",
                (
                    REMOTE,
                    {"storage": "local", "auto_leveling": True, "timelapse": False},
                ),
            )
            await _wait_state(provider, "complete")

        asyncio.run(_run())


def _provider(sim: PrintSim, **connector_kwargs):
    connector, connection = make_connector(sim, **connector_kwargs)
    client = ElegooCentauriClient(
        "192.0.2.10", model="elegoo_centauri_carbon", connector=connector
    )
    return ElegooCentauriProvider(client), connection


def _carbon_2(*, access_code: str = "mock") -> ElegooCentauriProvider:
    return ElegooCentauriProvider(
        ElegooCentauriClient(
            "192.0.2.10", model="elegoo_centauri_carbon_2", access_code=access_code
        )
    )


async def _wait_state(provider, state: str, *, timeout: float = 10.0) -> None:
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        result = await provider.query_status()
        if result["result"]["status"]["print_stats"]["state"] == state:
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"never reached state {state!r}")


class TestConnect:
    def test_carbon2_missing_access_code_rejected_at_build(self) -> None:
        # This guard lives in ElegooCentauriProvider.build() (Printer-row level),
        # not the client — a Carbon 2 printer row saved without an access code
        # must never reach the network.
        printer = printer_config(
            "Carbon 2",
            provider=PrinterProvider.ELEGOO_CENTAURI,
            provider_variant="elegoo_centauri_carbon_2",
            elegoo_centauri_host="192.0.2.10",
            elegoo_centauri_access_code=None,
        )
        with pytest.raises(ProviderError) as exc_info:
            get_provider_client(printer, registry=REGISTRY)
        assert exc_info.value.code == "provider_credentials_missing"


class TestRaises:
    @pytest.mark.asyncio
    async def test_a_wrong_access_code_is_an_authentication_error(
        self, monkeypatch
    ) -> None:
        sim = PrintSim(total_mm=1000.0, total_seconds=10.0, print_seconds=5.0)
        SimulatedCC2Broker(sim, access_code="right-code").install(monkeypatch)

        with pytest.raises(ProviderError) as error:
            await _carbon_2(access_code="wrong-code").query_status()

        assert error.value.code == "provider_authentication_failed"

    @pytest.mark.asyncio
    async def test_a_carbon_2_with_too_many_clients_is_a_connection_error(
        self, monkeypatch
    ) -> None:
        sim = PrintSim(total_mm=1000.0, total_seconds=10.0, print_seconds=5.0)
        broker = SimulatedCC2Broker(sim, full=True)
        broker.install(monkeypatch)

        with pytest.raises(ProviderError, match="too many clients") as error:
            await _carbon_2().start(REMOTE)

        assert error.value.code == "provider_transport_error"
        assert broker.starts == []
        assert broker.sessions == []

    @pytest.mark.asyncio
    async def test_a_carbon_with_too_many_clients_is_a_connection_error(
        self, monkeypatch
    ) -> None:
        sim = PrintSim(total_mm=1000.0, total_seconds=10.0, print_seconds=5.0)
        running = start_cc1_server(sim, max_clients=1)
        monkeypatch.setattr(pycentauri_client, "WS_PORT", running.port)
        provider = ElegooCentauriProvider(
            ElegooCentauriClient("127.0.0.1", model="elegoo_centauri_carbon")
        )
        try:
            async with connect(f"ws://127.0.0.1:{running.port}/websocket"):
                with pytest.raises(ProviderError) as error:
                    await provider.query_status()
        finally:
            running.stop()

        assert error.value.code == "provider_transport_error"

    def test_network_drop_mid_print_raises_transport_error(self) -> None:
        sim = PrintSim(total_mm=1000.0, total_seconds=10.0, print_seconds=5.0)
        provider, _connection = _provider(sim, fail_after_connects=1)

        async def _run() -> None:
            await provider.start(REMOTE)
            with pytest.raises(ProviderError) as exc_info:
                await provider.query_status()
            assert exc_info.value.code == "provider_transport_error"

        asyncio.run(_run())


class TestResume:
    def test_pause_then_resume_runs_to_completion(self) -> None:
        sim = PrintSim(total_mm=1000.0, total_seconds=10.0, print_seconds=1.5)
        provider, connection = _provider(sim)

        async def _run() -> None:
            await provider.start(REMOTE)
            await provider.pause()
            await _wait_state(provider, "paused")
            await provider.resume()
            await _wait_state(provider, "complete")
            assert ("pause", None) in connection.calls
            assert ("resume", None) in connection.calls

        asyncio.run(_run())


class TestCancel:
    def test_cancel_reports_cancelled(self) -> None:
        sim = PrintSim(total_mm=1000.0, total_seconds=10.0, print_seconds=5.0)
        provider, connection = _provider(sim)

        async def _run() -> None:
            await provider.start(REMOTE)
            await _wait_state(provider, "printing")
            await provider.cancel()
            await _wait_state(provider, "cancelled")
            assert ("stop", None) in connection.calls

        asyncio.run(_run())


class TestSubscribeStatus:
    """A question about the Canvas never costs the status that shares its connection."""

    @pytest.fixture
    def broker(self, monkeypatch: pytest.MonkeyPatch) -> SimulatedCC2Broker:
        sim = PrintSim(total_mm=1000.0, total_seconds=600.0, print_seconds=600.0)
        sim.start(REMOTE)
        broker = SimulatedCC2Broker(sim, canvas=MockCanvas())
        broker.install(monkeypatch)
        return broker

    @staticmethod
    async def _follow(
        within_s: float, seen: Callable[[list[dict[str, Any]]], bool]
    ) -> list[dict[str, Any]]:
        stop = asyncio.Event()
        statuses: list[dict[str, Any]] = []

        async def on_status(status: dict[str, Any]) -> None:
            statuses.append(status)
            if seen(statuses):
                stop.set()

        client = ElegooCentauriClient(
            "192.0.2.10", model="elegoo_centauri_carbon_2", access_code="mock"
        )
        async with asyncio.timeout(within_s):
            await client.subscribe_status(on_status, stop_event=stop)
        return statuses

    @pytest.mark.asyncio
    async def test_an_unanswered_canvas_question_does_not_hold_the_status_back(
        self, broker: SimulatedCC2Broker
    ) -> None:
        assert broker.canvas is not None
        broker.canvas.answers = False

        def seen(statuses: list[dict[str, Any]]) -> bool:
            if len(statuses) == 1:
                broker.push({"extruder": {"temperature": 187}})
            return len(statuses) == 2

        statuses = await self._follow(2, seen)

        assert statuses[-1]["extruder"]["temperature"] == 187
        assert broker.sessions == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("result", [[], None, "busy"], ids=["list", "null", "text"])
    async def test_a_canvas_answer_that_is_no_object_keeps_the_connection(
        self,
        broker: SimulatedCC2Broker,
        monkeypatch: pytest.MonkeyPatch,
        result: object,
    ) -> None:
        publish = _CC2Session.publish

        def deliver_anything(
            session: _CC2Session, topic: str, body: str, qos: int = 0
        ) -> None:
            request = json.loads(body)
            if request.get("method") != CC2_CANVAS_STATUS:
                return publish(session, topic, body, qos)
            session.deliver(
                topic.replace("api_request", "api_response"),
                {"id": request["id"], "result": result},
            )

        monkeypatch.setattr(_CC2Session, "publish", deliver_anything)

        def seen(statuses: list[dict[str, Any]]) -> bool:
            broker.push({"extruder": {"temperature": 187}})
            return STATION_STATUS_KEY in statuses[-1]

        statuses = await self._follow(2, seen)

        assert statuses[-1][STATION_STATUS_KEY] == StationUnread()

    @pytest.mark.asyncio
    async def test_a_stop_held_back_keeps_its_canvas_descriptions_in_order(
        self, broker: SimulatedCC2Broker
    ) -> None:
        assert broker.canvas is not None
        broker.canvas.answers = False
        first = broker.canvas.described()
        broker.canvas.trays[0]["status"] = 0
        second = broker.canvas.described()

        def seen(statuses: list[dict[str, Any]]) -> bool:
            if len(statuses) == 1:
                broker.push(
                    {"machine_status": {"sub_status": 2504}, "canvas_info": first},
                    {"canvas_info": second},
                    {"print_status": {"state": "cancelled"}},
                )
            return len(statuses) == 4

        statuses = await self._follow(1.5, seen)

        report = statuses[-1][STATION_STATUS_KEY]
        assert isinstance(report, StationSlots)
        assert [slot["state"] for slot in report.slots] == [
            "empty",
            "empty",
            "loaded",
            "loaded",
        ]

    @pytest.mark.asyncio
    async def test_a_stop_nobody_explains_still_brings_its_canvas_description(
        self, broker: SimulatedCC2Broker
    ) -> None:
        assert broker.canvas is not None
        broker.canvas.answers = False
        described = broker.canvas.described()

        def seen(statuses: list[dict[str, Any]]) -> bool:
            if len(statuses) == 1:
                broker.push(
                    {"machine_status": {"sub_status": 2504}, "canvas_info": described}
                )
            return len(statuses) == 2

        statuses = await self._follow(4, seen)

        assert isinstance(statuses[-1][STATION_STATUS_KEY], StationSlots)
