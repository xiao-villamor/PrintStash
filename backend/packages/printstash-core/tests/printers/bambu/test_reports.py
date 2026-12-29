"""A Bambu's reports take effect one at a time, in the order it sent them.

Applying a report writes to the database from worker threads, so two at once can
finish in either order and leave the older reading in place. The network thread
that hears them must wait when the reader falls behind, and must never keep the
connection from closing: paho joins it from the event loop.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from typing import Any

import pytest

from printstash_core.printers.bambu_reports import WAITING_REPORTS
from printstash_core.printers.models import ProviderError

from .conftest import ScriptedMqttClient, make_client

WAIT_SECONDS = 10


class NetworkThread(ScriptedMqttClient):
    """Plays ``script`` on a thread that ``loop_stop`` joins, as paho does."""

    def __init__(self, script: Callable[[NetworkThread], None]) -> None:
        super().__init__(deliver=False)
        self._thread = threading.Thread(target=script, args=(self,), daemon=True)
        self.released = False

    def loop_start(self) -> None:
        super().loop_start()
        self._thread.start()

    def loop_stop(self) -> None:
        super().loop_stop()
        self._thread.join(WAIT_SECONDS)
        self.released = not self._thread.is_alive()

    def prints(self, percent: int) -> None:
        self.reports(gcode_state="RUNNING", mc_percent=percent)

    def reports(self, **values: object) -> None:
        self._deliver({"print": values})

    def drops(self) -> None:
        self.on_disconnect(self, None, None, 128, None)


class SlowReader:
    """Finishes its first report only when the gate opens."""

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.gate = asyncio.Event()
        self.begun = asyncio.Event()
        self.applied: list[object] = []

    def open_gate(self) -> None:
        self.loop.call_soon_threadsafe(self.gate.set)

    async def __call__(self, status: dict[str, Any]) -> None:
        self.begun.set()
        await self.gate.wait()
        if "virtual_sdcard" in status:
            self.applied.append(round(status["virtual_sdcard"]["progress"] * 100))
        else:
            self.applied.append(status["print_stats"]["state"])


async def _until_dropped(
    wire: NetworkThread, reader: Callable[..., Any], **options: Any
) -> None:
    client = make_client(mqtt_client_factory=lambda: wire, **options)
    async with asyncio.timeout(WAIT_SECONDS):
        with pytest.raises(ProviderError, match="bambu_mqtt_disconnected"):
            await client.subscribe_status(reader, stop_event=asyncio.Event())


class TestReportOrder:
    @pytest.mark.asyncio
    async def test_a_newer_report_waits_for_the_one_being_applied(self) -> None:
        stop = asyncio.Event()
        gate = asyncio.Event()
        finished: list[float] = []

        def script(wire: NetworkThread) -> None:
            wire.prints(10)
            wire.prints(50)
            asyncio.run_coroutine_threadsafe(open_gate(), loop)

        async def open_gate() -> None:
            gate.set()

        async def on_status(status: dict[str, Any]) -> None:
            progress = status["virtual_sdcard"]["progress"]
            if progress == 0.1:
                await gate.wait()
            finished.append(progress)
            if len(finished) == 2:
                stop.set()

        loop = asyncio.get_running_loop()
        client = make_client(mqtt_client_factory=lambda: NetworkThread(script))
        async with asyncio.timeout(WAIT_SECONDS):
            await client.subscribe_status(on_status, stop_event=stop)

        assert finished == [0.1, 0.5]

    @pytest.mark.asyncio
    async def test_a_failure_told_by_the_clock_waits_for_the_report_before_it(
        self,
    ) -> None:
        stop = asyncio.Event()
        states: list[str] = []
        long_after = asyncio.Event()

        def script(wire: NetworkThread) -> None:
            wire.prints(10)
            wire.reports(gcode_state="FAILED")

        async def on_status(status: dict[str, Any]) -> None:
            state = status["print_stats"]["state"]
            if state == "printing":
                asyncio.get_running_loop().call_later(0.3, long_after.set)
                await long_after.wait()
            states.append(state)
            if len(states) == 2:
                stop.set()

        client = make_client(
            mqtt_client_factory=lambda: NetworkThread(script), failure_grace=0.02
        )
        async with asyncio.timeout(WAIT_SECONDS):
            await client.subscribe_status(on_status, stop_event=stop)

        assert states == ["printing", "error"]

    @pytest.mark.asyncio
    async def test_a_report_that_cannot_be_applied_does_not_stop_the_next(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        applied: list[float] = []

        def script(wire: NetworkThread) -> None:
            wire.prints(10)
            wire.prints(50)
            wire.drops()

        async def on_status(status: dict[str, Any]) -> None:
            progress = status["virtual_sdcard"]["progress"]
            if progress == 0.1:
                raise RuntimeError("the hub could not write that row")
            applied.append(progress)

        await _until_dropped(NetworkThread(script), on_status)

        assert applied == [0.5]
        assert "the hub could not write that row" in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "unreadable",
        [
            pytest.param(b'{"print":' + b"[" * 200_000, id="nested-too-deep"),
            pytest.param({"print": {"print_error": "9" * 5000}}, id="endless-number"),
        ],
    )
    async def test_an_unreadable_report_does_not_silence_the_connection(
        self, unreadable: object
    ) -> None:
        """paho ends its network thread on an error, and tells nobody."""

        def script(wire: NetworkThread) -> None:
            wire.prints(10)
            for _ in range(WAITING_REPORTS + 1):
                wire._deliver(unreadable)
            wire.prints(50)
            wire.drops()

        reader = SlowReader()
        reader.open_gate()

        await _until_dropped(NetworkThread(script), reader)

        assert reader.applied == [10, 50]


class TestFallingBehind:
    @pytest.mark.asyncio
    async def test_the_printer_waits_while_the_reader_is_full(self) -> None:
        count = WAITING_REPORTS * 3
        heard: list[object] = []
        behind: list[int] = []

        def script(wire: NetworkThread) -> None:
            for percent in range(count):
                wire.prints(percent)
            wire.drops()

        def observe(message: object) -> None:
            heard.append(message)
            if len(heard) == WAITING_REPORTS + 1:
                reader.open_gate()

        async def on_status(status: dict[str, Any]) -> None:
            await reader(status)
            behind.append(len(heard) - len(reader.applied))

        reader = SlowReader()
        client = make_client(mqtt_client_factory=lambda: NetworkThread(script))
        client.observe_messages(observe)
        async with asyncio.timeout(WAIT_SECONDS):
            with pytest.raises(ProviderError, match="bambu_mqtt_disconnected"):
                await client.subscribe_status(on_status, stop_event=asyncio.Event())

        assert reader.applied == list(range(count))
        assert max(behind) <= WAITING_REPORTS + 1

    @pytest.mark.asyncio
    async def test_a_cancelled_session_ends_with_the_printer_still_waiting(
        self,
    ) -> None:
        def script(wire: NetworkThread) -> None:
            for percent in range(WAITING_REPORTS + 2):
                wire.prints(percent)

        reader = SlowReader()
        wire = NetworkThread(script)
        client = make_client(mqtt_client_factory=lambda: wire)
        full = asyncio.Event()
        heard: list[object] = []

        def observe(message: object) -> None:
            heard.append(message)
            if len(heard) == WAITING_REPORTS + 1:
                reader.loop.call_soon_threadsafe(full.set)

        client.observe_messages(observe)
        session = asyncio.create_task(
            client.subscribe_status(reader, stop_event=asyncio.Event())
        )
        async with asyncio.timeout(WAIT_SECONDS):
            await full.wait()
            await reader.begun.wait()
            session.cancel()
            await asyncio.wait({session})
        reader.gate.set()
        await asyncio.sleep(0)

        assert session.cancelled()
        assert wire.released
        assert reader.applied == []

    @pytest.mark.asyncio
    async def test_a_session_cancelled_again_still_waits_for_its_reader(self) -> None:
        begun, may_end = asyncio.Event(), asyncio.Event()

        async def writing(_status: dict[str, Any]) -> None:
            begun.set()
            write = asyncio.create_task(may_end.wait())
            try:
                await asyncio.shield(write)
            finally:
                await write

        client = make_client(
            mqtt_client_factory=lambda: NetworkThread(lambda wire: wire.prints(10))
        )
        session = asyncio.create_task(
            client.subscribe_status(writing, stop_event=asyncio.Event())
        )
        async with asyncio.timeout(WAIT_SECONDS):
            await begun.wait()
            waited = []
            for _ in range(3):
                session.cancel()
                for _ in range(10):
                    await asyncio.sleep(0)
                waited.append(not session.done())
            may_end.set()
            await asyncio.wait({session})

        assert waited == [True, True, True]
        assert session.cancelled()


class TestLostConnection:
    @pytest.mark.asyncio
    async def test_what_was_heard_is_applied_before_the_loss_is_told(self) -> None:
        def script(wire: NetworkThread) -> None:
            wire.prints(10)
            wire.reports(gcode_state="FINISH", mc_percent=100)
            wire.reports(gcode_state="IDLE", mc_percent=0)
            wire.drops()
            reader.open_gate()

        reader = SlowReader()

        await _until_dropped(NetworkThread(script), reader)

        assert reader.applied == [10, 100, 0]

    @pytest.mark.asyncio
    async def test_a_held_failure_comes_after_the_reports_before_it(self) -> None:
        def script(wire: NetworkThread) -> None:
            wire.prints(10)
            wire.prints(50)
            wire.reports(gcode_state="FAILED")
            wire.drops()
            reader.open_gate()

        reader = SlowReader()

        await _until_dropped(NetworkThread(script), reader, failure_grace=60)

        assert reader.applied == [10, 50, "error"]

    @pytest.mark.asyncio
    async def test_a_report_heard_after_the_loss_is_not_applied(self) -> None:
        def script(wire: NetworkThread) -> None:
            wire.prints(10)
            wire.drops()
            wire.prints(50)
            reader.open_gate()

        reader = SlowReader()

        await _until_dropped(NetworkThread(script), reader)

        assert reader.applied == [10]
