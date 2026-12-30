"""One open connection per Elegoo printer, lent to the questions and commands about it.

A Centauri refuses clients beyond a handful. The connection that follows the status
is always one of them, so it also carries what does not need a connection of its own.

Both protocols allow it: every request has an identifier of its own that its reply
repeats, and a status is told apart from a reply before any request is looked up.
A borrower never touches what the follower knows. It gets a view with a memory of its
own, and only the requests travel over the shared connection.

A connection is lent only while the printer is heard on it. Whoever finds none gets
:class:`NotLent`, which proves that nothing was sent.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Awaitable, Callable, Generator, Hashable
from contextlib import contextmanager
from typing import Any, Protocol
from weakref import WeakValueDictionary

from pycentauri import sdcp
from pycentauri.client import Printer
from pycentauri.models import Status
from websockets.protocol import State

_HEARD_WITHIN_S = 10.0
_STATUS_WITHIN_S = 15.0


class NotLent(Exception):
    """No open connection could take this, and nothing was sent."""


class Lendable(Protocol):
    @property
    def usable(self) -> bool:
        """Whether the printer would answer a request sent now."""
        ...

    def borrowed(self, *, enable_control: bool) -> Any:
        """A view for one borrower."""
        ...


class Heard:
    """When the printer last said something of its own on a connection."""

    def __init__(self) -> None:
        self._at: float | None = None

    def now(self) -> None:
        self._at = time.monotonic()

    @property
    def recently(self) -> bool:
        return self._at is not None and time.monotonic() - self._at < _HEARD_WITHIN_S


class SharedConnection:
    """The connection that follows one printer, for as long as it is followed.

    The follower's event loop owns it. A borrower on another loop, such as a job,
    has its request carried out there and waits on its own.
    """

    def __init__(self) -> None:
        self._lent: tuple[asyncio.AbstractEventLoop, Lendable] | None = None

    @contextmanager
    def lend(self, connection: Lendable) -> Generator[None]:
        lent = (asyncio.get_running_loop(), connection)
        self._lent = lent
        try:
            yield
        finally:
            if self._lent is lent:
                self._lent = None

    async def use[Result](
        self, enable_control: bool, action: Callable[[Any], Awaitable[Result]]
    ) -> Result:
        lent = self._lent
        if lent is None:
            raise NotLent
        owner, connection = lent

        async def carry_out() -> Result:
            if self._lent is not lent or not connection.usable:
                raise NotLent
            return await action(connection.borrowed(enable_control=enable_control))

        if owner is asyncio.get_running_loop():
            return await carry_out()
        if owner.is_closed():
            raise NotLent
        return await asyncio.wrap_future(
            asyncio.run_coroutine_threadsafe(carry_out(), owner)
        )


class SharedConnections:
    """The shared connection of each printer with the settings it was opened with.

    New settings are another key, so a client built from them never borrows a
    connection to the old address. An entry lasts as long as a client that uses it.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._connections: WeakValueDictionary[Hashable, SharedConnection] = (
            WeakValueDictionary()
        )

    def of(self, printer_id: int, config: Hashable) -> SharedConnection:
        with self._lock:
            return self._connections.setdefault(
                (printer_id, config), SharedConnection()
            )


class CarbonPrinter(Printer):
    """The first Carbon, whose open connection can be borrowed."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._heard = Heard()

    @property
    def usable(self) -> bool:
        return (
            not self._closed
            and self._ws is not None
            and self._ws.state is State.OPEN
            and self._heard.recently
        )

    def borrowed(self, *, enable_control: bool) -> _BorrowedCarbon:
        return _BorrowedCarbon(self, enable_control=enable_control)

    def _handle_frame(self, raw: str | bytes) -> None:
        before = self._latest_status
        super()._handle_frame(raw)
        if self._latest_status is not before:
            self._heard.now()

    async def answered_status(self) -> Status:
        """The first status after the printer's reply to a question asked now.

        A status that was already on its way when it was asked is not an answer.
        pycentauri fails every pending future when the connection closes, so the
        status waits there too.
        """
        packet = sdcp.build_request(
            sdcp.Cmd.GET_PRINTER_STATUS, None, await self.wait_for_mainboard()
        )
        request_id = packet["Data"]["RequestID"]
        loop = asyncio.get_running_loop()
        reply: asyncio.Future[Any] = loop.create_future()
        answer: asyncio.Future[Any] = loop.create_future()
        reply.add_done_callback(lambda done: done.cancelled() or done.exception())
        waiting = {request_id: reply, f"{request_id}/status": answer}
        after_reply = _StatusAfter(reply, answer)
        self._pending.update(waiting)
        self._status_queues.add(after_reply)
        try:
            async with asyncio.timeout(_STATUS_WITHIN_S):
                await self._send_raw(sdcp.encode(packet))
                return await answer
        finally:
            self._status_queues.discard(after_reply)
            for key in waiting:
                self._pending.pop(key, None)


class _StatusAfter(asyncio.Queue[Status]):
    """Takes the first status that arrives once the reply is there."""

    def __init__(self, reply: asyncio.Future[Any], answer: asyncio.Future[Any]) -> None:
        super().__init__()
        self._reply = reply
        self._answer = answer

    def put_nowait(self, item: Status) -> None:
        if self._reply.done() and not self._answer.done():
            self._answer.set_result(item)


class _BorrowedCarbon(Printer):
    """pycentauri's questions and commands, sent over somebody else's connection."""

    def __init__(self, lender: CarbonPrinter, *, enable_control: bool) -> None:
        super().__init__(
            lender.host,
            enable_control=enable_control,
            mainboard_id=lender.mainboard_id,
        )
        self._lender = lender

    async def status(self, timeout: float = _STATUS_WITHIN_S) -> Status:
        async with asyncio.timeout(timeout):
            return await self._lender.answered_status()

    async def _request(self, *args: Any, **kwargs: Any) -> sdcp.ParsedMessage:
        return await self._lender._request(*args, **kwargs)
