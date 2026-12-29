"""Apply what a Bambu's network thread hears one report at a time, in order."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

WAITING_REPORTS = 32

type Step = Callable[[], Awaitable[None]]


@dataclass(frozen=True)
class _Report:
    steps: tuple[Step, ...]
    takes_room: bool


class OrderedReports:
    """Carry the reports of one connection from its network thread to the loop.

    No report is merged or dropped to catch up, because a state that lasts one
    report can decide how a job ended. When ``WAITING_REPORTS`` of them wait,
    the network thread waits too, which slows the printer's connection instead
    of filling the memory.

    ``wait_for_room`` belongs to the network thread and ``close`` to either.
    ``put`` keeps the order of its calls, whichever thread they come from.
    """

    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger
        self._loop = asyncio.get_running_loop()
        self._waiting: asyncio.Queue[_Report | None] = asyncio.Queue()
        self._room = threading.Semaphore(WAITING_REPORTS)
        self._closed = threading.Event()

    def outlive_errors[**P](self, hear: Callable[P, None]) -> Callable[P, None]:
        """Keep the network thread, which paho ends unseen when ``hear`` raises."""

        def guarded(*args: P.args, **kwargs: P.kwargs) -> None:
            try:
                hear(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001 - a printer can send anything
                self._logger.warning("bambu report unreadable: %s", type(exc).__name__)

        return guarded

    def wait_for_room(self) -> bool:
        """Take the place of one heard report. False when nobody wants it now."""
        self._room.acquire()
        if self._closed.is_set():
            self._room.release()
            return False
        return True

    def put(self, *steps: Step, takes_room: bool = True) -> None:
        """Queue one report. Only one the network thread heard takes room."""
        report = _Report(steps, takes_room)
        self._loop.call_soon_threadsafe(self._waiting.put_nowait, report)

    def close(self) -> None:
        """Refuse what is heard from now on and let the network thread go."""
        self._closed.set()
        self._room.release()

    def finish(self) -> None:
        """Let ``run`` return once it has applied what is already queued."""
        self._loop.call_soon_threadsafe(self._waiting.put_nowait, None)

    async def run(self) -> None:
        while (report := await self._waiting.get()) is not None:
            for step in report.steps:
                try:
                    await step()
                except Exception as exc:  # noqa: BLE001 - the reader's own failures
                    self._logger.warning("bambu status callback failed: %s", exc)
            if report.takes_room:
                self._room.release()

    @staticmethod
    async def stop(running: asyncio.Task[None]) -> None:
        """Cancel ``run`` and return when it has ended, however often cancelled."""
        running.cancel()
        interrupted: asyncio.CancelledError | None = None
        while not running.done():
            try:
                await asyncio.wait({running})
            except asyncio.CancelledError as exc:
                interrupted = exc
        if interrupted is not None:
            raise interrupted
