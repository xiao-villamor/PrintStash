"""Every printer control answers before a reverse proxy stops waiting.

A proxy that gives up answers in place of PrintStash. The person then sees a gateway
error and cannot tell whether the printer took the command.
"""

from __future__ import annotations

import asyncio
import selectors
from collections.abc import Awaitable, Callable
from math import inf

import httpx
import pytest
from printstash_core.printers import DuetConfig, ProviderError
from printstash_core.printers.bambu import BambuClient
from printstash_core.printers.native_queue import NativeQueue

from app.db.models import PrinterProvider
from app.modules.printing import command_deadline
from app.modules.printing.printer_provider import (
    ElegooCentauriProvider,
    MoonrakerProvider,
)
from tests.factories import build_printer, printer_config
from tests.fakes.mock_centauri import SimulatedCC2Broker
from tests.fakes.print_sim import PrintSim

SKIPPED = {"name": "cube", "filename": "cube.gcode", "started_at": None}


async def _answers_too_late(*_args: object, **_kwargs: object) -> dict[str, object]:
    await asyncio.sleep(1)
    return {"result": "ok"}


class _SkippingSelector(selectors.DefaultSelector):
    """Never waits for a timer, and adds up the time that it skipped."""

    skipped = 0.0

    def select(self, timeout: float | None = None):
        if timeout is not None and timeout > 0:
            self.skipped += timeout
            timeout = 0
        return super().select(timeout)


class _SkippingLoop(asyncio.SelectorEventLoop):
    """An event loop where minutes of waiting take no time."""

    def __init__(self) -> None:
        self.selector = _SkippingSelector()
        super().__init__(self.selector)

    def time(self) -> float:
        return super().time() + self.selector.skipped


class _HangingDuet:
    """Greets slowly, takes one code without an answer and never says goodbye."""

    def __init__(self, greeting_s: float) -> None:
        self.greeting_s = greeting_s
        self.codes: list[bytes] = []

    async def answer(self, request: httpx.Request) -> httpx.Response:
        match request.url.path:
            case "/machine/connect":
                await asyncio.sleep(self.greeting_s)
                return httpx.Response(200, json={"sessionKey": "test-key"})
            case "/machine/status":
                await asyncio.sleep(self.greeting_s)
                job = {"file": {"fileName": "0:/gcodes/cube.gcode"}}
                return httpx.Response(
                    200, json={"state": {"status": "processing"}, "job": job}
                )
            case "/machine/disconnect":
                limits = request.extensions["timeout"]
                await asyncio.sleep(limits["connect"] + limits["read"])
                raise httpx.ReadTimeout("no answer")
        self.codes.append(request.content)
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


def _timed(command: Callable[[], Awaitable[object]]) -> tuple[str, float]:
    """The error code of a command, or "ok", and the seconds a person waited."""

    async def run() -> tuple[str, float]:
        clock = asyncio.get_running_loop().time
        begun = clock()
        try:
            await command_deadline.in_time(command())
        except ProviderError as error:
            return error.code, clock() - begun
        return "ok", clock() - begun

    with asyncio.Runner(loop_factory=_SkippingLoop) as runner:
        return runner.run(run())


STATUS = 1002
CARBON_2_COMMANDS = [
    pytest.param("pause", 1021, id="pause"),
    pytest.param("resume", 1023, id="resume"),
    pytest.param("cancel", 1022, id="cancel"),
]


class TestCarbon2:
    """A Carbon 2 answers a command after the movement and the heating it takes."""

    @pytest.fixture
    def broker(self, monkeypatch) -> SimulatedCC2Broker:
        sim = PrintSim(total_mm=1000.0, total_seconds=600.0, print_seconds=600.0)
        sim.start("cube.gcode")
        broker = SimulatedCC2Broker(sim)
        broker.install(monkeypatch)
        return broker

    @pytest.fixture
    def carbon_2(self, broker) -> ElegooCentauriProvider:
        return ElegooCentauriProvider.build(
            printer_config(
                PrinterProvider.ELEGOO_CENTAURI,
                elegoo_centauri_host="10.0.0.3",
                elegoo_centauri_access_code=broker.access_code,
                provider_variant="elegoo_centauri_carbon_2",
            )
        )

    @pytest.mark.parametrize("status_after", [0, inf], ids=["at-work", "deaf"])
    @pytest.mark.parametrize(("command", "method"), CARBON_2_COMMANDS)
    def test_a_lost_answer_is_unconfirmed_within_half_a_minute(
        self, broker, carbon_2, command, method, status_after
    ):
        broker.reply_after = {method: inf, STATUS: status_after}

        code, seconds = _timed(getattr(carbon_2, command))

        assert code == "printer_command_unconfirmed"
        assert seconds <= 30
        assert broker.methods.count(method) == 1

    @pytest.mark.parametrize(
        ("step", "seconds"),
        [
            pytest.param(None, 18, id="late"),
            pytest.param(2401, 80, id="resuming"),
            pytest.param(1045, 80, id="heating"),
        ],
    )
    def test_waits_for_the_answer_while_the_printer_acts(
        self, broker, carbon_2, step, seconds
    ):
        broker.step = step
        broker.reply_after = {1023: seconds}

        assert _timed(carbon_2.resume)[0] == "ok"

    def test_a_command_that_never_ends_is_unconfirmed(self, broker, carbon_2):
        broker.step = 2501
        broker.reply_after = {1021: inf}

        code, seconds = _timed(carbon_2.pause)

        assert code == "printer_command_unconfirmed"
        assert seconds < command_deadline.COMMAND_DEADLINE_S
        assert broker.methods.count(1021) == 1


class TestInTime:
    @pytest.mark.parametrize(
        ("greeting_s", "code", "sent"),
        [
            pytest.param(1, "printer_command_unconfirmed", [b"M25"], id="quick"),
            pytest.param(14, "printer_command_unconfirmed", [b"M25"], id="slow"),
            pytest.param(28, "provider_transport_error", [], id="too-slow"),
        ],
    )
    def test_a_duet_that_hangs_is_answered_before_the_deadline(
        self, greeting_s, code, sent
    ):
        device = _HangingDuet(greeting_s)
        queue = NativeQueue(
            DuetConfig("http://duet.local"),
            "enabled",
            transport=httpx.MockTransport(device.answer),
        )

        async def pause() -> tuple[str, float]:
            clock = asyncio.get_running_loop().time
            begun = clock()
            with pytest.raises(ProviderError) as error:
                await command_deadline.in_time(queue.pause())
            return error.value.code, clock() - begun

        with asyncio.Runner(loop_factory=_SkippingLoop) as runner:
            answer, seconds = runner.run(pause())

        assert seconds < command_deadline.COMMAND_DEADLINE_S
        assert (answer, device.codes) == (code, sent)

    @pytest.mark.parametrize(
        ("path", "body", "method"),
        [
            pytest.param("pause", None, "pause", id="pause"),
            pytest.param("resume", None, "resume", id="resume"),
            pytest.param("cancel", None, "cancel", id="cancel"),
            pytest.param("emergency_stop", None, "emergency_stop", id="emergency-stop"),
            pytest.param(
                "temperature",
                {"heater": "bed", "target": 50},
                "run_gcode",
                id="temperature",
            ),
            pytest.param("home", {}, "home", id="home"),
            pytest.param("jog", {"axis": "x", "distance": 1}, "jog", id="jog"),
            pytest.param("extrude", {"distance": 1}, "extrude", id="extrude"),
            pytest.param("tune", {"control": "fan", "percent": 50}, "tune", id="tune"),
            pytest.param("console", {"command": "M105"}, "run_gcode", id="console"),
            pytest.param("objects/skip", SKIPPED, "skip_object", id="skip-object"),
            pytest.param(
                "bed-mesh/measurement", {"confirmed": True}, "measure_bed", id="bed"
            ),
        ],
    )
    def test_a_moonraker_command_without_an_answer_is_unconfirmed(
        self, client, auth_headers, db_session, monkeypatch, path, body, method
    ):
        monkeypatch.setattr(command_deadline, "COMMAND_DEADLINE_S", 0.05)
        monkeypatch.setattr(MoonrakerProvider, method, _answers_too_late)
        printer = build_printer(db_session, moonraker_url="http://10.0.0.1:7125")

        response = client.post(
            f"/api/v1/printers/{printer.id}/{path}", json=body, headers=auth_headers
        )

        assert (response.status_code, response.json()["detail"]) == (
            502,
            "printer_command_unconfirmed",
        )

    @pytest.mark.parametrize(
        ("path", "body", "method"),
        [
            pytest.param(
                "light", {"light": "chamber", "on": True}, "set_light", id="light"
            ),
            pytest.param(
                "speed-profile", {"profile": "silent"}, "set_speed_profile", id="speed"
            ),
        ],
    )
    def test_a_bambu_control_without_an_answer_is_unconfirmed(
        self, client, auth_headers, db_session, monkeypatch, path, body, method
    ):
        monkeypatch.setattr(command_deadline, "COMMAND_DEADLINE_S", 0.05)
        monkeypatch.setattr(BambuClient, method, _answers_too_late)
        printer = build_printer(
            db_session,
            provider=PrinterProvider.BAMBU_LAN,
            bambu_host="10.0.0.2",
            bambu_serial="01P00A000000001",
            bambu_access_code="12345678",
        )

        response = client.post(
            f"/api/v1/printers/{printer.id}/{path}", json=body, headers=auth_headers
        )

        assert (response.status_code, response.json()["detail"]) == (
            502,
            "printer_command_unconfirmed",
        )

    @pytest.mark.asyncio
    async def test_keeps_a_timeout_that_is_not_the_deadline(self) -> None:
        async def printer_client_timeout() -> None:
            raise TimeoutError("socket")

        with pytest.raises(TimeoutError, match="socket"):
            await command_deadline.in_time(printer_client_timeout())
