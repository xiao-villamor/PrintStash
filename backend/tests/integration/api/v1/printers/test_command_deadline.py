"""Every printer control answers before a reverse proxy stops waiting.

A proxy that gives up answers in place of PrintStash. The person then sees a gateway
error and cannot tell whether the printer took the command.
"""

from __future__ import annotations

import asyncio
import selectors

import httpx
import pytest
from printstash_core.printers import DuetConfig, ProviderError
from printstash_core.printers.bambu import BambuClient
from printstash_core.printers.native_queue import NativeQueue

from app.db.models import PrinterProvider
from app.modules.printing import command_deadline
from app.modules.printing.printer_provider import MoonrakerProvider
from tests.factories import build_printer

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
