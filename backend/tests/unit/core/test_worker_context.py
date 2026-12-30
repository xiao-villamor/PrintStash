"""Blocking work runs off the event loop and is never lost track of.

A send holds a temporary copy of the file this way. If entering it blocks the
loop, every user's requests stop. If a cancelled wait forgets the thread that is
still copying, the copy stays on the disk.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar

import pytest

from app.core.worker_context import WorkerThreadContext, finish_in_thread

WAIT_SECONDS = 10


class Held:
    """A resource whose entry or exit can wait for the test."""

    def __init__(self, *, enter: bool = False, leave: bool = False) -> None:
        self.entering = threading.Event()
        self.leaving = threading.Event()
        self.may_enter = threading.Event()
        self.may_leave = threading.Event()
        self.log: list[str] = []
        if not enter:
            self.may_enter.set()
        if not leave:
            self.may_leave.set()

    @contextmanager
    def hold(self) -> Iterator[str]:
        self.entering.set()
        if not self.may_enter.wait(WAIT_SECONDS):
            raise TimeoutError("the event loop never ran while entering")
        self.log.append("entered")
        try:
            yield "resource"
        finally:
            self.leaving.set()
            released = self.may_leave.wait(WAIT_SECONDS)
            self.log.append("left" if released else "blocked the event loop")


async def _until(event: threading.Event) -> None:
    async with asyncio.timeout(WAIT_SECONDS):
        while not event.is_set():
            await asyncio.sleep(0.001)


async def _hold(held: Held, inside: asyncio.Event | None = None) -> None:
    async with WorkerThreadContext(held.hold()):
        if inside is not None:
            inside.set()
            await asyncio.Event().wait()


async def _loop_runs() -> None:
    """Let everything that is ready on the loop take its turn."""
    for _ in range(10):
        await asyncio.sleep(0)


async def _threads_finish() -> None:
    await asyncio.get_running_loop().shutdown_default_executor()


@pytest.mark.asyncio
class TestFinishInThread:
    async def test_returns_what_the_work_returns(self) -> None:
        assert await finish_in_thread("{}-{}".format, 1, 2) == "1-2"

    async def test_raises_what_the_work_raises(self) -> None:
        with pytest.raises(ValueError, match="invalid literal"):
            await finish_in_thread(int, "x")

    async def test_a_cancelled_caller_goes_on_only_after_the_work(self) -> None:
        begun = threading.Event()
        cancelled = threading.Event()
        log: list[str] = []

        def work() -> None:
            begun.set()
            cancelled.wait(0.2)
            log.append("work ended")

        async def call() -> None:
            try:
                await finish_in_thread(work)
            finally:
                log.append("caller went on")
                cancelled.set()

        task = asyncio.create_task(call())
        await _until(begun)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert log == ["work ended", "caller went on"]

    async def test_a_caller_cancelled_again_still_waits_for_the_work(self) -> None:
        begun, may_end = threading.Event(), threading.Event()

        def work() -> None:
            begun.set()
            may_end.wait(WAIT_SECONDS)

        task = asyncio.create_task(finish_in_thread(work))
        await _until(begun)
        waited = []
        for _ in range(3):
            task.cancel()
            await _loop_runs()
            waited.append(not task.done())
        may_end.set()
        await asyncio.wait({task})

        assert waited == [True, True, True]
        assert task.cancelled()

    async def test_a_cancelled_caller_drops_work_that_no_thread_began(self) -> None:
        """Else a single stuck write holds back everybody queued behind it."""
        begun, may_end = threading.Event(), threading.Event()
        log: list[str] = []

        def stuck() -> None:
            begun.set()
            may_end.wait(WAIT_SECONDS)

        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
        occupant = asyncio.create_task(finish_in_thread(stuck))
        await _until(begun)
        queued = asyncio.create_task(finish_in_thread(log.append, "written"))
        await _loop_runs()

        queued.cancel()
        await _loop_runs()
        ended_early = queued.cancelled()
        may_end.set()
        await asyncio.wait({occupant, queued})
        await _threads_finish()

        assert ended_early
        assert log == []


@pytest.mark.asyncio
class TestWorkerThreadContext:
    async def test_yields_what_the_manager_yields(self) -> None:
        async with WorkerThreadContext(Held().hold()) as value:
            assert value == "resource"

    async def test_runs_the_loop_while_entering(self) -> None:
        held = Held(enter=True)

        async def answer_another_request() -> None:
            await _until(held.entering)
            held.may_enter.set()

        await asyncio.gather(_hold(held), answer_another_request())

        assert held.log == ["entered", "left"]

    async def test_runs_the_loop_while_leaving(self) -> None:
        held = Held(leave=True)

        async def answer_another_request() -> None:
            await _until(held.leaving)
            held.may_leave.set()

        await asyncio.gather(_hold(held), answer_another_request())

        assert held.log == ["entered", "left"]

    async def test_leaves_with_the_context_variables_it_entered_with(self) -> None:
        variable: ContextVar[str] = ContextVar("variable", default="unset")
        seen: list[str] = []

        @contextmanager
        def scoped() -> Iterator[None]:
            seen.append(variable.get())
            token = variable.set("manager")
            yield
            seen.append(variable.get())
            variable.reset(token)

        variable.set("caller")
        async with WorkerThreadContext(scoped()):
            pass

        assert seen == ["caller", "manager"]

    async def test_lets_the_manager_suppress_an_error(self) -> None:
        @contextmanager
        def forgiving() -> Iterator[None]:
            try:
                yield
            except LookupError:
                pass

        reached = False
        async with WorkerThreadContext(forgiving()):
            reached = True
            raise LookupError("expected")

        assert reached

    async def test_leaves_after_cancellation_while_entering(self) -> None:
        held = Held(enter=True)
        task = asyncio.create_task(_hold(held))
        await _until(held.entering)

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        log_when_told = list(held.log)
        held.may_enter.set()
        await _threads_finish()

        assert (log_when_told, held.log) == ([], ["entered", "left"])

    async def test_leaves_after_cancellation_before_the_value_arrives(self) -> None:
        held = Held(enter=True)
        with ThreadPoolExecutor(max_workers=1) as pool:
            asyncio.get_running_loop().set_default_executor(pool)
            task = asyncio.create_task(_hold(held))
            await _until(held.entering)
            held.may_enter.set()
            pool.submit(lambda: None).result(WAIT_SECONDS)
            log_when_cancelled = list(held.log)

            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        assert (log_when_cancelled, held.log) == (["entered"], ["entered", "left"])

    async def test_never_enters_when_cancelled_before_a_thread_is_free(self) -> None:
        held = Held()
        busy = threading.Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            asyncio.get_running_loop().set_default_executor(pool)
            pool.submit(busy.wait, WAIT_SECONDS)
            task = asyncio.create_task(_hold(held))
            await asyncio.sleep(0)

            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            busy.set()

        assert held.log == []

    async def test_leaves_after_cancellation_inside_the_block(self) -> None:
        held = Held()
        inside = asyncio.Event()
        task = asyncio.create_task(_hold(held, inside))
        await inside.wait()

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert held.log == ["entered", "left"]

    async def test_finishes_leaving_after_cancellation_while_leaving(self) -> None:
        held = Held(leave=True)
        task = asyncio.create_task(_hold(held))
        await _until(held.leaving)

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        held.may_leave.set()
        await _threads_finish()

        assert held.log == ["entered", "left"]

    async def test_leaves_when_the_coroutine_is_discarded(self) -> None:
        held = Held()
        inside = asyncio.Event()
        task = asyncio.create_task(_hold(held, inside))
        await inside.wait()

        task.get_coro().close()

        assert held.log == ["entered", "left"]
        task.cancel()
        await asyncio.wait({task})

    async def test_raises_the_entry_error_unchanged(self) -> None:
        failure = OSError("disk full")

        @contextmanager
        def broken() -> Iterator[None]:
            raise failure
            yield

        with pytest.raises(OSError) as raised:
            async with WorkerThreadContext(broken()):
                pytest.fail("entered a manager that refused")

        assert raised.value is failure

    async def test_raises_the_body_error_unchanged(self) -> None:
        held = Held()
        failure = RuntimeError("upload refused")

        with pytest.raises(RuntimeError) as raised:
            async with WorkerThreadContext(held.hold()):
                raise failure

        assert (raised.value is failure, held.log) == (True, ["entered", "left"])
