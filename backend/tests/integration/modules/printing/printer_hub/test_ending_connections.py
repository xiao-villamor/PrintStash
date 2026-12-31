"""A printer's connection has ended only when its last write has.

A shutdown, a restore and a new connection to the same printer all go on once the
old connection is over. A write that is still running then lands on their work,
and a write that is stuck must not hold the other printers back.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable

import pytest

from app.core.time import utcnow
from app.modules.printing import history_sync, history_wait
from app.runtime.maintenance import active_mutations

WAIT_SECONDS = 5


class Gate:
    """A write that runs until the test lets it go."""

    def __init__(self) -> None:
        self.begun = threading.Event()
        self.may_end = threading.Event()

    def __call__(self, *_args: object) -> None:
        self.begun.set()
        self.may_end.wait(WAIT_SECONDS)


class QuietPrinter:
    """Answers once and then says nothing."""

    def __init__(self, connected: Callable[[], None]) -> None:
        self._connected = connected

    async def query_status(self) -> dict[str, object]:
        self._connected()
        return {"result": {"status": {"webhooks": {"state": "ready"}}}}

    async def subscribe_status(self, _on_status, *, stop_event) -> None:
        await stop_event.wait()


async def _until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(WAIT_SECONDS):
        while not condition():
            await asyncio.sleep(0.001)


async def _loop_runs() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


@pytest.fixture
def connections(hub) -> list[int]:
    """The printers the hub connected to, in order."""
    made: list[int] = []
    hub._provider_builder = lambda printer: QuietPrinter(
        lambda: made.append(printer.id)
    )
    return made


@pytest.fixture
def status_writes(hub, monkeypatch) -> dict[int, Gate]:
    """Holds the status writes of the printers a test puts in here."""
    held: dict[int, Gate] = {}
    monkeypatch.setattr(
        hub,
        "_mark_status_db",
        lambda printer_id, *_args: held[printer_id]() if printer_id in held else None,
    )
    return held


@pytest.mark.usefixtures("threaded_hub_db", "connections")
@pytest.mark.asyncio
class TestEndingConnections:
    async def test_a_shutdown_ends_every_connection_at_once(
        self, hub, make_printer, status_writes
    ):
        """One after another, a stuck database costs its timeout per printer."""
        printers = [make_printer().id for _ in range(3)]
        status_writes.update((printer_id, Gate()) for printer_id in printers)
        for printer_id in printers:
            await hub.add_printer(printer_id)
        await _until(
            lambda: all(gate.begun.is_set() for gate in status_writes.values())
        )
        workers = list(hub.tasks.values())

        stopping = asyncio.create_task(hub.stop_all())
        await _loop_runs()
        asked = [worker.cancelling() > 0 for worker in workers]
        for gate in status_writes.values():
            gate.may_end.set()
        await stopping

        assert asked == [True, True, True]

    async def test_a_shutdown_waits_for_a_removal_under_way(
        self, hub, make_printer, status_writes
    ):
        printer_id = make_printer().id
        gate = status_writes[printer_id] = Gate()
        await hub.add_printer(printer_id)
        await _until(gate.begun.is_set)
        removal = asyncio.create_task(hub.remove_printer(printer_id))
        await _loop_runs()

        stopping = asyncio.create_task(hub.stop_all())
        await _loop_runs()
        waited = not stopping.done()
        gate.may_end.set()
        await asyncio.gather(stopping, removal)

        assert waited

    async def test_a_refresh_cut_short_by_the_shutdown_connects_nobody(
        self, hub, make_printer, status_writes, connections, db_session
    ):
        gone, kept = make_printer(), make_printer()
        gate = status_writes[gone.id] = Gate()
        await hub.start_all()
        await _until(lambda: gate.begun.is_set() and kept.id in connections)
        with hub._session_factory.session() as session:
            session.merge(gone).deleted_at = utcnow()
            session.commit()
        hub.refresh_subscriptions()
        await _until(lambda: gone.id not in hub.tasks)

        stopping = asyncio.create_task(hub.stop_all())
        await _loop_runs()
        gate.may_end.set()
        await stopping
        await _loop_runs()
        left = dict(hub.tasks)
        await hub.stop_all()

        assert left == {}

    async def test_a_second_restart_waits_for_the_first_connection(
        self, hub, make_printer, status_writes, connections
    ):
        printer_id = make_printer().id
        gate = status_writes[printer_id] = Gate()
        await hub.add_printer(printer_id)
        await _until(gate.begun.is_set)

        restarts = [
            asyncio.create_task(hub.restart_printer(printer_id)) for _ in range(2)
        ]
        await _loop_runs()
        before = list(connections)
        gate.may_end.set()
        await asyncio.gather(*restarts)
        await _until(lambda: len(connections) > 1)
        await hub.stop_all()

        assert before == [printer_id]

    @pytest.mark.parametrize(
        ("owner", "write"),
        [
            pytest.param(history_wait, "mark_unread", id="the-wait-for-the-history"),
            pytest.param(history_sync, "request_for", id="the-request-for-the-history"),
        ],
    )
    async def test_a_restore_waits_for_what_a_removed_printer_still_writes(
        self, hub, make_printer, monkeypatch, owner, write
    ):
        gate = Gate()
        monkeypatch.setattr(owner, write, gate)
        printer_id = make_printer().id
        await hub.add_printer(printer_id)
        await _until(gate.begun.is_set)

        removal = asyncio.create_task(hub.remove_printer(printer_id))
        await _loop_runs()
        writing = (removal.done(), active_mutations())
        gate.may_end.set()
        await removal

        assert writing == (False, 1)
        assert active_mutations() == 0

    async def test_a_printer_is_dialled_again_after_its_end_could_not_be_written(
        self, hub, make_printer, connections, monkeypatch
    ):
        """Nothing else starts its worker again before the next restart."""
        printer_id = make_printer().id
        stop = asyncio.Event()

        class Unreachable(QuietPrinter):
            async def query_status(self) -> dict[str, object]:
                await super().query_status()
                if len(connections) == 2:
                    stop.set()
                raise ConnectionError("unplugged")

        def locked(_printer_id: int) -> None:
            raise RuntimeError("database is locked")

        async def no_backoff(_seconds: float) -> None:
            return None

        hub._provider_builder = lambda printer: Unreachable(
            lambda: connections.append(printer.id)
        )
        monkeypatch.setattr(hub, "_forget_snapshot", locked)
        monkeypatch.setattr(
            "app.modules.printing.printer_hub.asyncio.sleep", no_backoff
        )

        await asyncio.wait({asyncio.create_task(hub._run_printer(printer_id, stop))})

        assert connections == [printer_id, printer_id]
