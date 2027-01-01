"""One Carbon 2 session, from its registration to the reason a print stopped.

The Carbon 2 answers only clients it has accepted, forgets them on a reconnect, and
says that a print stopped before it says why. A session that trusted any of these too
early would report a failed print as cancelled, or send a pause that nobody hears.
The messages enter through the callbacks paho would call.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from pycentauri.client import RequestTimeoutError

import printstash_core.printers.elegoo_centauri as elegoo_module
from printstash_core.printers.elegoo_centauri import (
    ElegooCentauriClient,
    ElegooCentauriError,
)
from printstash_core.printers.elegoo_sharing import SharedConnection
from printstash_core.printers.models import ElegooCentauriConfig

HOST = "192.0.2.10"
ACCESS_CODE = "ABC123"
SERIAL = "CC2000000000001"
CONFIG = ElegooCentauriConfig(HOST, "elegoo_centauri_carbon_2", ACCESS_CODE)
STATUS, PAUSE = 1002, 1021
PRINTING = {
    "machine_status": {"status": 2, "sub_status": 2075, "progress": 40},
    "print_status": {"uuid": "a", "filename": "cube.gcode", "state": "printing"},
}
IDLE = {"machine_status": {"status": 1}}
STOPPED = {"machine_status": {"sub_status": 2504}}


class Session:
    """A Carbon 2 client whose MQTT line is this object."""

    def __init__(self, answers: dict[int, Any]) -> None:
        self.answers = answers
        self.methods: list[int] = []
        self.subscribed: list[str] = []
        self.hung_up = False
        self.printer = elegoo_module._Carbon2Printer(
            HOST,
            enable_control=True,
            access_code=ACCESS_CODE,
            serial_number=SERIAL,
            mainboard_id=SERIAL,
        )
        self.printer._loop = asyncio.get_running_loop()
        self.printer._mqtt = self

    def subscribe(self, topic: str, qos: int) -> None:
        self.subscribed.append(topic)

    def publish(self, _topic: str, body: str, qos: int) -> None:
        request = json.loads(body)
        if "method" not in request:
            return
        self.methods.append(request["method"])
        answer = self.answers.get(request["method"])
        if answer is not None:
            self.hear("api_response", {"id": request["id"], "result": answer})

    def disconnect(self) -> None:
        self.hung_up = True

    def loop_stop(self) -> None:
        return None

    def hear(self, topic: str, message: object) -> None:
        payload = message if isinstance(message, bytes) else json.dumps(message)
        ours = {
            "register_response": self.printer._request_id_prefix,
            "api_response": self.printer._client_id,
        }[topic]
        self.printer._on_message(
            None,
            None,
            SimpleNamespace(topic=f"elegoo/{SERIAL}/{ours}/{topic}", payload=payload),
        )

    async def push(self, *changes: dict[str, Any]) -> None:
        for change in changes:
            self.hear("api_response", {"id": 1, "method": 6000, "result": change})
        await asyncio.sleep(0)

    async def admit(self) -> None:
        self.hear("register_response", {"error": "ok"})
        await self.push({})

    def client(self) -> ElegooCentauriClient:
        async def connector(_enable_control: bool) -> Any:
            return self.printer

        return ElegooCentauriClient(CONFIG, connector=connector)

    @property
    def state(self) -> str:
        shown = self.printer._latest_status
        return ElegooCentauriClient.normalize_status(shown)["print_stats"]["state"]


def _borrower(session: Session) -> tuple[ElegooCentauriClient, SharedConnection]:
    async def no_other_connection(_enable_control: bool) -> Any:
        raise AssertionError("the open connection must carry this")

    shared = SharedConnection()
    client = ElegooCentauriClient(CONFIG, connector=no_other_connection)
    client.share(shared)
    return client, shared


class TestRegistration:
    @pytest.mark.asyncio
    async def test_keeps_the_reason_of_a_refusal(self) -> None:
        session = Session({})

        session.hear("register_response", {"error": "too many clients"})
        await session.push({})

        assert session.printer.registration_refusal == "too many clients"
        assert session.printer.usable is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "reply",
        [{"error": "ok"}, {"error": ""}, {}, {"error": None}, b"not json"],
        ids=repr,
    )
    async def test_reads_any_other_reply_as_accepted(self, reply: object) -> None:
        session = Session({})

        session.hear("register_response", reply)

        assert session.printer.registration_refusal is None

    @pytest.mark.asyncio
    async def test_a_refused_client_says_so_instead_of_timing_out(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        session = Session({})

        async def connect(_host: str, **_kwargs: Any) -> Any:
            session.hear("register_response", {"error": "too many clients"})
            return session.printer

        monkeypatch.setattr(elegoo_module._Carbon2Printer, "connect", connect)

        with pytest.raises(ElegooCentauriError, match="too many clients"):
            await ElegooCentauriClient(CONFIG).query_status()

        assert session.methods == []
        assert session.hung_up is True


class TestUsable:
    @pytest.mark.asyncio
    async def test_serves_once_the_printer_accepted_the_client(self) -> None:
        session = Session({})
        before = session.printer.usable

        await session.admit()

        assert (before, session.printer.usable) == (False, True)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "lose",
        [
            pytest.param(lambda s: s.printer._on_disconnect(s), id="disconnected"),
            pytest.param(
                lambda s: s.printer._on_connect(s, None, None, 0), id="reconnected"
            ),
        ],
    )
    async def test_waits_to_be_accepted_again(
        self, lose: Callable[[Session], None]
    ) -> None:
        session = Session({})
        await session.admit()

        lose(session)
        await session.push({})
        lost = session.printer.usable
        await session.admit()

        assert (lost, session.printer.usable) == (False, True)


class TestStopReason:
    @pytest.mark.asyncio
    async def test_waits_for_the_printer_to_say_why(self) -> None:
        session = Session({STATUS: PRINTING})
        await session.client().query_status()

        await session.push(STOPPED, {"heater_bed": {"temperature": 54}})
        waiting = session.state
        await session.push({"print_status": {"state": "error"}})

        assert (waiting, session.state) == ("printing", "error")
        assert session.printer._latest_status.temp_bed == 54

    @pytest.mark.asyncio
    async def test_reports_a_stop_that_stays_unexplained(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(elegoo_module, "_STOP_REASON_WAIT_S", 0.01)
        session = Session({STATUS: PRINTING})
        await session.client().query_status()

        await session.push(STOPPED)
        async with asyncio.timeout(2):
            while session.state == "printing":
                await asyncio.sleep(0.005)

        assert session.state == "cancelled"


class TestBorrowedConnection:
    @pytest.mark.asyncio
    async def test_sends_a_command_over_the_followers_connection(self) -> None:
        session = Session({PAUSE: {"error_code": 0}})
        await session.admit()
        client, shared = _borrower(session)

        with shared.lend(session.printer):
            assert await client.pause() == {"ok": True}

        assert session.methods == [PAUSE]
        assert session.hung_up is False

    @pytest.mark.asyncio
    async def test_keeps_an_answered_status_from_the_follower(self) -> None:
        session = Session({STATUS: PRINTING})
        await session.admit()
        client, shared = _borrower(session)

        with shared.lend(session.printer):
            snapshot = await client.query_snapshot()

        assert snapshot.state == "printing"
        assert session.printer._latest_status is None

    @pytest.mark.asyncio
    async def test_an_unanswered_question_ends_the_lending(self) -> None:
        session = Session({})
        await session.admit()
        borrowed = session.printer.borrowed(enable_control=False)

        with pytest.raises(RequestTimeoutError):
            await borrowed._cc2_request(STATUS, {}, timeout=0.01)

        assert session.printer.usable is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("patience", "usable"),
        [
            pytest.param(60.0, True, id="too-soon-to-tell"),
            pytest.param(0.0, False, id="after-long-enough"),
        ],
    )
    async def test_judges_a_question_that_was_given_up(
        self, monkeypatch: pytest.MonkeyPatch, patience: float, usable: bool
    ) -> None:
        monkeypatch.setattr(elegoo_module, "_CARBON_2_STATUS_S", patience)
        session = Session({})
        await session.admit()
        borrowed = session.printer.borrowed(enable_control=False)

        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.01):
                await borrowed._cc2_request(STATUS, {})

        assert session.printer.usable is usable


class TestLateAnswer:
    """A Carbon 2 answers a pause when it has moved, not when it has heard it."""

    @pytest.fixture(autouse=True)
    def _brief(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(elegoo_module, "_CARBON_2_ANSWER_S", 0.01)
        monkeypatch.setattr(elegoo_module, "_CARBON_2_LATE_ANSWER_S", 0.01)
        monkeypatch.setattr(elegoo_module, "_CARBON_2_STATUS_S", 0.05)

    @pytest.mark.asyncio
    async def test_waits_while_the_printer_acts_on_the_command(self) -> None:
        pausing = {"machine_status": {"status": 2, "sub_status": 2501}}

        class Moving(Session):
            def publish(self, topic: str, body: str, qos: int) -> None:
                super().publish(topic, body, qos)
                if self.methods.count(STATUS) == 2:
                    self.hear("api_response", {"id": 1, "result": {"error_code": 0}})

        session = Moving({STATUS: pausing})

        assert await session.client().pause() == {"ok": True}
        assert session.methods == [PAUSE, STATUS, STATUS]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "answers",
        [
            pytest.param({STATUS: IDLE}, id="at-rest"),
            pytest.param({}, id="silent"),
            pytest.param({STATUS: {"error_code": 1}}, id="refuses-the-question"),
        ],
    )
    async def test_leaves_the_outcome_open_without_one(
        self, answers: dict[int, Any]
    ) -> None:
        session = Session(answers)

        with pytest.raises(ElegooCentauriError) as error:
            await session.client().pause()

        assert error.value.code == "printer_command_unconfirmed"
        assert session.methods == [PAUSE, STATUS]
