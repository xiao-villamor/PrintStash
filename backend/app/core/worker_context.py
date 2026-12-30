"""Run blocking work from a coroutine while its event loop runs on."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from concurrent.futures import CancelledError, Future
from contextlib import AbstractContextManager, suppress
from contextvars import copy_context
from types import TracebackType


async def finish_in_thread[**P, T](
    work: Callable[P, T], *args: P.args, **kwargs: P.kwargs
) -> T:
    """Run ``work`` in a worker thread and return only when it has ended.

    A thread cannot be stopped. With ``asyncio.to_thread`` a cancelled caller goes
    on while its write is still on the way, and that write lands on top of
    whatever comes next. Here the cancellation is raised after the work, however
    often it is asked for. Work that no thread has begun is dropped instead, so
    one stuck write does not hold back every caller queued behind it.
    """
    context = copy_context()
    begun: Future[None] = Future()

    def run() -> T:
        if not begun.set_running_or_notify_cancel():
            raise CancelledError
        return context.run(work, *args, **kwargs)

    running = asyncio.get_running_loop().run_in_executor(None, run)
    try:
        return await asyncio.shield(running)
    except asyncio.CancelledError:
        if begun.cancel():
            running.cancel()
        while not running.done():
            with suppress(asyncio.CancelledError):
                await asyncio.wait({running})
        raise


class WorkerThreadContext[T]:
    """Enter and leave ``manager`` in worker threads of the running loop.

    A thread cannot be stopped, so a cancelled wait abandons the entry: the
    caller is told at once, and the thread leaves the manager as soon as it has
    entered it. Leaving always runs to the end, even if its wait is cancelled.
    Both steps share one copy of the caller's context variables.
    """

    def __init__(self, manager: AbstractContextManager[T]) -> None:
        self._manager = manager
        self._context = copy_context()
        self._handover = threading.Lock()
        self._entered = False
        self._abandoned = False

    async def __aenter__(self) -> T:
        try:
            return await asyncio.get_running_loop().run_in_executor(None, self._enter)
        except BaseException as exc:
            with self._handover:
                self._abandoned = True
                undelivered = self._entered
            if undelivered:
                await self.__aexit__(type(exc), exc, exc.__traceback__)
            raise

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None:
        if kind is GeneratorExit:
            return self._leave(kind, error, traceback)
        leaving = asyncio.get_running_loop().run_in_executor(
            None, self._leave, kind, error, traceback
        )
        return await asyncio.shield(leaving)

    def _enter(self) -> T:
        value = self._context.run(self._manager.__enter__)
        with self._handover:
            self._entered = not self._abandoned
        if not self._entered:
            self._leave(None, None, None)
        return value

    def _leave(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None:
        return self._context.run(self._manager.__exit__, kind, error, traceback)
