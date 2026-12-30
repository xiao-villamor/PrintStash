"""Integration pack for Centauri CC1 SDCP WebSocket and CC2 connection seam."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any

import pycentauri.cc2 as cc2_transport
import pycentauri.client as pycentauri_client
import pytest
import pytest_asyncio
from printstash_core.printers import elegoo_centauri
from printstash_core.printers.elegoo_sharing import SharedConnection
from printstash_core.printers.material_stations import (
    STATION_STATUS_KEY,
    StationSlots,
    StationUnread,
)
from websockets.asyncio.client import connect

from app.db.models import PrinterProvider
from app.modules.printing.elegoo_centauri import (
    ElegooCentauriClient,
    ElegooCentauriError,
)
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
    CC2_FAILS_STEP_FIRST,
    MockCanvas,
    RunningCentauriServer,
    SimulatedCC2Broker,
    StartFault,
    _CC2Session,
    make_connector,
    start_cc1_server,
)
from tests.fakes.print_sim import PrintSim

REMOTE = "demo.gcode"
REGISTRY = build_provider_registry()
CARBON = "elegoo_centauri_carbon"
CARBON_2 = "elegoo_centauri_carbon_2"
BOTH = pytest.mark.parametrize("model", [CARBON, CARBON_2])
REPLY_TIMEOUT_S = 0.4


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


@dataclass
class Followed:
    """A printer whose status one client follows, and another client of it."""

    printer: RunningCentauriServer | SimulatedCC2Broker
    sim: PrintSim
    client: ElegooCentauriClient
    follower: asyncio.Task[None]
    statuses: list[dict[str, Any]]

    @property
    def broker(self) -> SimulatedCC2Broker:
        assert isinstance(self.printer, SimulatedCC2Broker)
        return self.printer

    async def stop_following(self) -> None:
        self.follower.cancel()
        await asyncio.gather(self.follower, return_exceptions=True)

    async def hears(self, more: int) -> None:
        wanted = len(self.statuses) + more
        async with asyncio.timeout(5):
            while len(self.statuses) < wanted:
                await asyncio.sleep(0.01)

    async def receives(self, control: str) -> None:
        async with asyncio.timeout(5):
            while control not in self.printer.controls:
                await asyncio.sleep(0.01)


Follow = Callable[..., Awaitable[Followed]]


@pytest_asyncio.fixture
async def follow(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Follow]:
    """Follow a printer that has room for one client, unless a test gives it more."""
    monkeypatch.setattr("printstash_core.printers.elegoo_centauri._LIVE_PERIOD_MS", 100)
    async with AsyncExitStack() as stack:

        async def begin(
            model: str, *control_faults: StartFault, max_clients: int = 1
        ) -> Followed:
            sim = PrintSim(total_mm=1000.0, total_seconds=600.0, print_seconds=600.0)
            sim.start(REMOTE)
            printer: RunningCentauriServer | SimulatedCC2Broker
            if model == CARBON:
                printer = start_cc1_server(
                    sim, max_clients=max_clients, control_faults=control_faults
                )
                stack.callback(printer.stop)
                monkeypatch.setattr(pycentauri_client, "WS_PORT", printer.port)
            else:
                printer = SimulatedCC2Broker(
                    sim, max_clients=max_clients, control_faults=control_faults
                )
                printer.install(monkeypatch)
            shared = SharedConnection()

            def client() -> ElegooCentauriClient:
                made = ElegooCentauriClient(
                    "127.0.0.1", model=model, access_code="mock"
                )
                made.share(shared)
                return made

            statuses: list[dict[str, Any]] = []

            async def on_status(status: dict[str, Any]) -> None:
                statuses.append(status)

            follower = asyncio.create_task(client().subscribe_status(on_status))

            async def end() -> None:
                follower.cancel()
                await asyncio.gather(follower, return_exceptions=True)

            stack.push_async_callback(end)
            followed = Followed(printer, sim, client(), follower, statuses)
            await followed.hears(1)
            return followed

        yield begin


@pytest.fixture
def short_replies(monkeypatch: pytest.MonkeyPatch) -> None:
    carbon_defaults = pycentauri_client.Printer._request.__kwdefaults__
    assert carbon_defaults is not None
    monkeypatch.setitem(carbon_defaults, "timeout", REPLY_TIMEOUT_S)
    monkeypatch.setattr(cc2_transport, "CONTROL_TIMEOUT_S", REPLY_TIMEOUT_S)


class TestControl:
    """A command over the connection that follows the printer is sent once."""

    @pytest.mark.asyncio
    @BOTH
    @pytest.mark.parametrize("fault", [StartFault.CLOSE, StartFault.SILENCE])
    async def test_a_lost_reply_is_unconfirmed(
        self, follow: Follow, short_replies: None, model: str, fault: StartFault
    ) -> None:
        followed = await follow(model, fault, max_clients=9)

        with pytest.raises(ElegooCentauriError) as error:
            await followed.client.pause()

        assert error.value.code == "printer_command_unconfirmed"
        assert (followed.printer.controls, followed.sim.state) == (["pause"], "paused")

    @pytest.mark.asyncio
    @BOTH
    @pytest.mark.parametrize("fault", [StartFault.CLOSE, StartFault.SILENCE])
    async def test_a_reply_lost_on_a_connection_of_its_own_is_unconfirmed(
        self, follow: Follow, short_replies: None, model: str, fault: StartFault
    ) -> None:
        followed = await follow(model, fault, max_clients=9)
        await followed.stop_following()

        with pytest.raises(ElegooCentauriError) as error:
            await followed.client.pause()

        assert error.value.code == "printer_command_unconfirmed"
        assert (followed.printer.controls, followed.sim.state) == (["pause"], "paused")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("followed_now", [True, False], ids=["borrowed", "own"])
    async def test_a_reply_of_the_carbon_that_names_no_success_confirms_nothing(
        self, follow: Follow, followed_now: bool
    ) -> None:
        followed = await follow(CARBON, StartFault.REFUSE, max_clients=9)
        if not followed_now:
            await followed.stop_following()

        with pytest.raises(ElegooCentauriError) as error:
            await followed.client.cancel()

        assert error.value.code == "printer_command_unconfirmed"
        assert (followed.printer.controls, followed.sim.state) == (
            ["cancel"],
            "printing",
        )

    @pytest.mark.asyncio
    async def test_a_connection_the_printer_stopped_answering_is_not_lent_again(
        self, follow: Follow, short_replies: None
    ) -> None:
        followed = await follow(CARBON_2)
        followed.broker.forget_clients()
        followed.broker.push({"extruder": {"temperature": 187}})
        with pytest.raises(ElegooCentauriError) as error:
            await followed.client.pause()
        assert error.value.code == "printer_command_unconfirmed"

        followed.broker.push({"extruder": {"temperature": 188}})
        await followed.client.pause()

        assert (followed.printer.controls, followed.sim.state) == (["pause"], "paused")

    @pytest.mark.asyncio
    async def test_a_connection_given_up_early_is_not_lent_again(
        self, follow: Follow, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """PrintStash stops waiting before pycentauri does, which cancels the request."""
        for wait in ("_CARBON_2_ANSWER_S", "_CARBON_2_STATUS_S"):
            monkeypatch.setattr(elegoo_centauri, wait, REPLY_TIMEOUT_S)
        monkeypatch.setattr(elegoo_centauri, "_CARBON_2_LATE_ANSWER_S", 0)
        followed = await follow(CARBON_2)
        followed.broker.forget_clients()
        followed.broker.push({"extruder": {"temperature": 187}})
        with pytest.raises(ElegooCentauriError):
            await followed.client.pause()

        followed.broker.push({"extruder": {"temperature": 188}})
        await followed.client.pause()

        assert (followed.printer.controls, followed.sim.state) == (["pause"], "paused")

    @pytest.mark.asyncio
    async def test_a_connection_that_answers_something_else_is_still_lent(
        self, follow: Follow, short_replies: None
    ) -> None:
        followed = await follow(CARBON_2, StartFault.SILENCE)
        pausing = asyncio.create_task(followed.client.pause())
        await followed.receives("pause")
        await followed.client.query_status()
        with pytest.raises(ElegooCentauriError):
            await pausing

        await followed.client.resume()

        assert followed.printer.controls == ["pause", "resume"]
        assert followed.printer.clients.ever == 1

    @pytest.mark.asyncio
    @BOTH
    async def test_a_connection_lost_before_the_command_gives_way_to_a_new_one(
        self, follow: Follow, model: str
    ) -> None:
        followed = await follow(model)
        await asyncio.to_thread(followed.printer.drop_clients)
        await asyncio.sleep(0.05)

        await followed.client.pause()

        assert (followed.printer.controls, followed.sim.state) == (["pause"], "paused")

    @pytest.mark.asyncio
    async def test_a_reconnected_client_that_is_refused_sends_nothing(
        self, follow: Follow
    ) -> None:
        followed = await follow(CARBON_2)
        broker = followed.broker
        (session,) = broker.sessions
        broker.drop_clients()
        broker.full = True
        session.loop_start()

        with pytest.raises(ElegooCentauriError, match="too many clients") as error:
            await followed.client.pause()

        assert (error.value.code, broker.controls) == ("provider_transport_error", [])

    @pytest.mark.asyncio
    async def test_an_error_the_printer_names_is_a_refusal(
        self, follow: Follow
    ) -> None:
        followed = await follow(CARBON_2, StartFault.REFUSE)

        with pytest.raises(ElegooCentauriError, match="error_code=1010") as error:
            await followed.client.pause()

        assert error.value.code == "provider_transport_error"
        assert followed.printer.controls == ["pause"]

    @pytest.mark.asyncio
    @BOTH
    async def test_the_status_goes_on_while_a_command_waits(
        self, follow: Follow, model: str
    ) -> None:
        followed = await follow(model, StartFault.SILENCE)
        pausing = asyncio.create_task(followed.client.pause())
        await followed.receives("pause")

        if model == CARBON_2:
            followed.broker.push(*({"extruder": {"target": n}} for n in range(3)))
        await followed.hears(3)

        assert not pausing.done()
        pausing.cancel()

    @pytest.mark.asyncio
    @BOTH
    async def test_a_command_ends_with_the_follower(
        self, follow: Follow, model: str
    ) -> None:
        followed = await follow(model, StartFault.SILENCE)
        pausing = asyncio.create_task(followed.client.pause())
        await followed.receives("pause")

        followed.follower.cancel()

        async with asyncio.timeout(2):
            with pytest.raises(ElegooCentauriError) as error:
                await pausing
        assert error.value.code == "printer_command_unconfirmed"
        assert followed.printer.controls == ["pause"]


class TestQuestion:
    @pytest.mark.asyncio
    @BOTH
    async def test_a_status_comes_from_the_printer_rather_than_memory(
        self, follow: Follow, model: str
    ) -> None:
        followed = await follow(model)

        followed.sim.pause()
        status = (await followed.client.query_status())["result"]["status"]

        assert status["print_stats"]["state"] == "paused"
        assert followed.printer.clients.most == 1

    @pytest.mark.asyncio
    async def test_a_status_asked_as_a_print_fails_leaves_the_follower_its_reason(
        self, follow: Follow
    ) -> None:
        followed = await follow(CARBON_2)
        followed.sim.cancel()

        await followed.client.query_status()
        followed.broker.push(*CC2_FAILS_STEP_FIRST)
        await followed.hears(len(CC2_FAILS_STEP_FIRST) - 1)

        states = [status["print_stats"]["state"] for status in followed.statuses]
        assert [state for state in states if state != "printing"][0] == "error"


class TestStartOverItsOwnConnection:
    @pytest.mark.asyncio
    @BOTH
    async def test_a_printer_without_room_receives_no_start(
        self, follow: Follow, model: str
    ) -> None:
        followed = await follow(model)

        with pytest.raises(ElegooCentauriError) as error:
            await followed.client.start(REMOTE)

        assert error.value.code == "provider_transport_error"
        assert followed.printer.starts == []


class TestRegistry:
    """Only clients of the same printer with the same settings share a connection."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("change", "clients"),
        [
            pytest.param({}, 1, id="same"),
            pytest.param({"elegoo_centauri_host": "localhost"}, 2, id="address"),
            pytest.param({"elegoo_centauri_mainboard_id": "other"}, 2, id="machine"),
            pytest.param({"id": 2}, 2, id="printer"),
            pytest.param({"id": None}, 2, id="unsaved"),
        ],
    )
    async def test_a_client_with_other_settings_opens_its_own(
        self,
        monkeypatch: pytest.MonkeyPatch,
        change: dict[str, Any],
        clients: int,
    ) -> None:
        settings: dict[str, Any] = {
            "id": 1,
            "provider": PrinterProvider.ELEGOO_CENTAURI,
            "provider_variant": CARBON,
            "elegoo_centauri_host": "127.0.0.1",
        }
        registry = build_provider_registry()
        running = start_cc1_server(
            PrintSim(total_mm=1.0, total_seconds=1.0, print_seconds=1.0)
        )
        monkeypatch.setattr(pycentauri_client, "WS_PORT", running.port)
        heard = asyncio.Event()

        async def on_status(_status: dict[str, Any]) -> None:
            heard.set()

        following = get_provider_client(
            printer_config("Carbon", **settings), registry=registry
        )
        follower = asyncio.create_task(following.subscribe_status(on_status))
        try:
            async with asyncio.timeout(5):
                await heard.wait()

            other = printer_config("Carbon", **(settings | change))
            await get_provider_client(other, registry=registry).query_status()
        finally:
            follower.cancel()
            await asyncio.gather(follower, return_exceptions=True)
            running.stop()

        assert running.clients.most == clients
