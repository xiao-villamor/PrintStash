"""One open connection serves the follower of an Elegoo printer and everybody else.

A borrower that used a dead connection would report a pause that never happened, and
one that used a connection of old settings would pause another machine.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable, Coroutine, Iterator
from concurrent.futures import Future
from types import SimpleNamespace
from typing import Any

import pytest
from pycentauri.client import PrinterError
from pycentauri.models import Status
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


class _JobLoop:
    """A borrower in another thread whose request has been handed over, no more.

    ``ask`` returns while the owner's loop is still held by its caller, so whatever
    the caller does next happens before the request begins there.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._handed_over = threading.Event()
        hand_over = asyncio.run_coroutine_threadsafe

        def announced[Result](
            coroutine: Coroutine[Any, Any, Result], loop: asyncio.AbstractEventLoop
        ) -> Future[Result]:
            future = hand_over(coroutine, loop)
            self._handed_over.set()
            return future

        monkeypatch.setattr(
            elegoo_sharing.asyncio, "run_coroutine_threadsafe", announced
        )
        self.loop = asyncio.new_event_loop()
        self.errors: list[BaseException] = []
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        self.loop.run_forever()
        self.loop.close()

    def ask(self, request: Coroutine[Any, Any, object]) -> asyncio.Task[object]:
        started: Future[asyncio.Task[object]] = Future()

        async def begin() -> None:
            task = asyncio.ensure_future(request)
            task.add_done_callback(self._keep_error)
            started.set_result(task)

        self.loop.call_soon_threadsafe(lambda: self.loop.create_task(begin()))
        task = started.result(5)
        assert self._handed_over.wait(5)
        return task

    def _keep_error(self, task: asyncio.Task[object]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            self.errors.append(error)

    def settle(self, action: Callable[[], object] = lambda: None) -> None:
        """Do this on the borrower's loop, and return once its effects are over."""
        self.loop.call_soon_threadsafe(action)
        for _ in range(2):
            turn = threading.Event()
            self.loop.call_soon_threadsafe(turn.set)
            assert turn.wait(5)

    def end(self) -> None:
        if self._thread.is_alive():
            self.loop.call_soon_threadsafe(self.loop.stop)
            self._thread.join(5)
        assert not self._thread.is_alive()


@pytest.fixture
def job_loop(monkeypatch: pytest.MonkeyPatch) -> Iterator[_JobLoop]:
    job = _JobLoop(monkeypatch)
    yield job
    job.end()


class TestJobLoop:
    """What a borrower on the job loop asks is carried out later, on the owner's."""

    @pytest.mark.asyncio
    async def test_a_connection_replaced_meanwhile_receives_nothing(
        self, job_loop: _JobLoop
    ) -> None:
        shared = SharedConnection()

        with shared.lend(_Line()):
            task = job_loop.ask(shared.use(True, _never_asked))
        with shared.lend(_Line()):
            async with asyncio.timeout(5):
                while not task.done():
                    await asyncio.sleep(0)
        job_loop.settle()

        assert [type(error) for error in job_loop.errors] == [NotLent]

    @pytest.mark.asyncio
    async def test_a_command_given_up_before_it_began_is_never_sent(
        self, job_loop: _JobLoop
    ) -> None:
        shared = SharedConnection()
        sent: list[object] = []

        async def send(view: object) -> None:
            sent.append(view)

        with shared.lend(_Line()):
            task = job_loop.ask(shared.use(True, send))
            job_loop.settle(task.cancel)
            for _ in range(5):
                await asyncio.sleep(0)

        assert (task.cancelled(), sent) == (True, [])

    @pytest.mark.asyncio
    async def test_a_loop_that_ends_mid_question_leaves_the_owner_well(
        self, job_loop: _JobLoop
    ) -> None:
        shared, carbon = SharedConnection(), _Carbon()
        carbon.says_status(20)
        problems: list[dict[str, Any]] = []
        asyncio.get_running_loop().set_exception_handler(
            lambda _loop, context: problems.append(context)
        )

        async def status(view: Any) -> Status:
            return await view.status()

        with shared.lend(carbon.connection):
            job_loop.ask(shared.use(False, status))
            await carbon.is_asked()
            job_loop.end()
            carbon.replies()
            carbon.says_status(22)
            async with asyncio.timeout(5):
                while carbon.connection._pending:
                    await asyncio.sleep(0)

            carbon.socket.asked.clear()
            mine = asyncio.create_task(shared.use(False, status))
            await carbon.is_asked()
            carbon.replies()
            carbon.says_status(23)

            assert (await mine).temp_nozzle == 23
        assert problems == []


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

    def replies(self, to: int = -1) -> None:
        self.connection._handle_frame(
            json.dumps(
                {
                    "Topic": f"sdcp/response/{MAINBOARD_ID}",
                    "Data": {"RequestID": self.socket.asked[to], "Data": {"Ack": 0}},
                }
            )
        )

    async def is_asked(self, times: int = 1) -> None:
        async with asyncio.timeout(5):
            while len(self.socket.asked) < times:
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
    async def test_the_reply_to_a_command_given_up_confirms_no_other(self) -> None:
        carbon = _Carbon()
        borrower = carbon.connection.borrowed(enable_control=True)
        given_up = asyncio.create_task(borrower.pause())
        other = asyncio.create_task(
            carbon.connection.borrowed(enable_control=True).resume()
        )
        await carbon.is_asked(2)
        given_up.cancel()
        await asyncio.gather(given_up, return_exceptions=True)

        carbon.replies(to=0)
        for _ in range(5):
            await asyncio.sleep(0)
        waited = not other.done()
        carbon.replies(to=1)

        assert (waited, (await other).request_id) == (True, carbon.socket.asked[1])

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
