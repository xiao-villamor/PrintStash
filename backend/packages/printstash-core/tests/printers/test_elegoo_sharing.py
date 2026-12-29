"""One open connection serves the follower of an Elegoo printer and everybody else.

A borrower that used a dead connection would report a pause that never happened, and
one that used a connection of old settings would pause another machine.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from pycentauri.client import PrinterError
from websockets.protocol import State

from printstash_core.printers import elegoo_sharing
from printstash_core.printers.elegoo_sharing import (
    CarbonPrinter,
    NotLent,
    SharedConnection,
    SharedConnections,
)
from printstash_core.printers.models import ElegooCentauriConfig

MAINBOARD_ID = "mainboard-id"
CONFIG = ElegooCentauriConfig("192.0.2.10", "elegoo_centauri_carbon")


class _Line:
    def __init__(self, *, usable: bool = True) -> None:
        self.usable = usable

    def borrowed(self, *, enable_control: bool) -> tuple[_Line, bool]:
        return self, enable_control


async def _never_asked(_view: object) -> None:
    raise AssertionError("nothing may be sent")


async def _loop_of(_view: object) -> asyncio.AbstractEventLoop:
    return asyncio.get_running_loop()


class TestSharedConnection:
    @pytest.mark.asyncio
    async def test_gives_the_borrower_a_view_with_the_control_it_asked_for(
        self,
    ) -> None:
        shared, line = SharedConnection(), _Line()

        async def view(borrowed: object) -> object:
            return borrowed

        with shared.lend(line):
            seen = [await shared.use(control, view) for control in (True, False)]

        assert seen == [(line, True), (line, False)]

    @pytest.mark.asyncio
    async def test_lends_nothing_before_the_printer_is_followed(self) -> None:
        with pytest.raises(NotLent):
            await SharedConnection().use(True, _never_asked)

    @pytest.mark.asyncio
    async def test_lends_nothing_once_the_printer_is_no_longer_followed(self) -> None:
        shared = SharedConnection()
        with shared.lend(_Line()):
            pass

        with pytest.raises(NotLent):
            await shared.use(True, _never_asked)

    @pytest.mark.asyncio
    async def test_lends_no_connection_that_is_not_usable(self) -> None:
        shared = SharedConnection()

        with shared.lend(_Line(usable=False)), pytest.raises(NotLent):
            await shared.use(True, _never_asked)

    @pytest.mark.asyncio
    async def test_an_earlier_follower_that_ends_late_leaves_the_new_one(self) -> None:
        shared = SharedConnection()
        earlier = shared.lend(_Line())
        earlier.__enter__()

        with shared.lend(_Line()):
            earlier.__exit__(None, None, None)

            assert await shared.use(False, _loop_of) is asyncio.get_running_loop()

    @pytest.mark.asyncio
    async def test_a_borrower_on_another_loop_is_served_on_the_owner_s(self) -> None:
        shared = SharedConnection()

        with shared.lend(_Line()):
            served_on = await asyncio.to_thread(
                lambda: asyncio.run(shared.use(False, _loop_of))
            )

        assert served_on is asyncio.get_running_loop()

    @pytest.mark.asyncio
    async def test_a_borrower_on_another_loop_that_gives_up_stops_the_request(
        self,
    ) -> None:
        shared = SharedConnection()
        stopped = asyncio.Event()

        async def silence(_view: object) -> None:
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        async def give_up() -> None:
            async with asyncio.timeout(0.05):
                await shared.use(True, silence)

        with shared.lend(_Line()):
            with pytest.raises(TimeoutError):
                await asyncio.to_thread(lambda: asyncio.run(give_up()))
            async with asyncio.timeout(5):
                await stopped.wait()


class TestSharedConnections:
    def test_clients_of_one_printer_share_a_connection(self) -> None:
        connections = SharedConnections()
        first = connections.of(1, CONFIG)

        assert (
            connections.of(1, ElegooCentauriConfig(CONFIG.host, CONFIG.model)) is first
        )

    @pytest.mark.parametrize(
        ("printer_id", "config"),
        [
            pytest.param(2, CONFIG, id="another-printer"),
            pytest.param(
                1,
                ElegooCentauriConfig("192.0.2.11", CONFIG.model),
                id="another-address",
            ),
            pytest.param(
                1,
                ElegooCentauriConfig(CONFIG.host, CONFIG.model, mainboard_id="other"),
                id="another-machine",
            ),
            pytest.param(
                1,
                ElegooCentauriConfig(CONFIG.host, CONFIG.model, access_code="other"),
                id="another-access-code",
            ),
        ],
    )
    def test_other_settings_never_reach_that_connection(
        self, printer_id: int, config: ElegooCentauriConfig
    ) -> None:
        connections = SharedConnections()
        first = connections.of(1, CONFIG)

        assert connections.of(printer_id, config) is not first


class _Socket:
    def __init__(self) -> None:
        self.state = State.OPEN
        self.asked: list[str] = []

    async def send(self, text: str) -> None:
        self.asked.append(json.loads(text)["Data"]["RequestID"])


class _Carbon:
    """A Carbon connection whose printer says only what a test tells it to."""

    def __init__(self) -> None:
        self.socket = _Socket()
        self.connection = CarbonPrinter("192.0.2.10", mainboard_id=MAINBOARD_ID)
        socket: Any = self.socket
        self.connection._ws = socket

    def says_status(self, nozzle: float) -> None:
        self.connection._handle_frame(
            json.dumps(
                {
                    "Status": {"TempOfNozzle": nozzle},
                    "Topic": f"sdcp/status/{MAINBOARD_ID}",
                }
            )
        )

    def replies(self) -> None:
        self.connection._handle_frame(
            json.dumps(
                {
                    "Topic": f"sdcp/response/{MAINBOARD_ID}",
                    "Data": {"RequestID": self.socket.asked[-1], "Data": {"Ack": 0}},
                }
            )
        )

    async def is_asked(self) -> None:
        async with asyncio.timeout(5):
            while not self.socket.asked:
                await asyncio.sleep(0)


class TestCarbonPrinter:
    @pytest.mark.asyncio
    async def test_a_status_on_its_way_is_no_answer_to_a_later_question(self) -> None:
        carbon = _Carbon()
        carbon.says_status(20)
        question = asyncio.create_task(carbon.connection.answered_status())
        await carbon.is_asked()

        carbon.says_status(21)
        carbon.replies()
        carbon.says_status(22)

        assert (await question).temp_nozzle == 22

    @pytest.mark.asyncio
    async def test_a_question_leaves_nothing_waiting(self) -> None:
        carbon = _Carbon()
        question = asyncio.create_task(carbon.connection.answered_status())
        await carbon.is_asked()
        carbon.replies()
        carbon.says_status(22)
        await question

        assert (carbon.connection._pending, carbon.connection._status_queues) == (
            {},
            set(),
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("replied", [False, True], ids=["before", "after"])
    async def test_a_connection_that_ends_ends_the_question(
        self, replied: bool
    ) -> None:
        carbon = _Carbon()
        question = asyncio.create_task(carbon.connection.answered_status())
        await carbon.is_asked()
        if replied:
            carbon.replies()

        await carbon.connection.close()

        with pytest.raises(PrinterError, match="connection closed"):
            await question

    @pytest.mark.asyncio
    async def test_is_usable_from_the_first_status_until_it_goes_silent(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        now = [100.0]
        monkeypatch.setattr(
            elegoo_sharing, "time", SimpleNamespace(monotonic=lambda: now[0])
        )
        carbon = _Carbon()
        seen = [carbon.connection.usable]
        carbon.says_status(20)
        for now[0] in (100.0, 109.9, 110.0):
            seen.append(carbon.connection.usable)

        assert seen == [False, True, True, False]

    @pytest.mark.asyncio
    async def test_is_not_usable_while_the_socket_closes(self) -> None:
        carbon = _Carbon()
        carbon.says_status(20)

        carbon.socket.state = State.CLOSING

        assert not carbon.connection.usable
