"""The last look of each camera, small and only in memory.

A list of printers is asked for often and drawn again every minute, and a camera
takes a second or more to answer. Two people who look at once ask it once.
"""

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass

from app.modules.notifications.notification_renderers import NotificationPhoto

KEPT_SECONDS = 600.0


@dataclass(frozen=True)
class _Frame:
    at: float
    photo: NotificationPhoto


class Frames:
    def __init__(self, clock: Callable[[], float]) -> None:
        self._now = clock
        self._kept: dict[int, _Frame] = {}
        self._looking: dict[int, asyncio.Task[NotificationPhoto | None]] = {}

    def recent(
        self, printer_id: int, within: float = KEPT_SECONDS
    ) -> NotificationPhoto | None:
        """What the camera saw at most ``within`` seconds ago."""
        frame = self._kept.get(printer_id)
        if frame is None or self._now() - frame.at > within:
            return None
        return frame.photo

    def is_looking(self, printer_id: int) -> bool:
        """Whether a camera was asked and has not answered yet."""
        return printer_id in self._looking

    async def look(
        self,
        printer_id: int,
        take: Callable[[], Coroutine[None, None, NotificationPhoto | None]],
        within: float,
    ) -> bool:
        """Wait for a new frame. A slower camera goes on, and its frame is kept."""
        looking = self._looking.get(printer_id)
        if looking is None:

            async def kept() -> NotificationPhoto | None:
                try:
                    photo = await take()
                    if photo is not None:
                        self._keep(printer_id, photo)
                    return photo
                finally:
                    del self._looking[printer_id]

            looking = self._looking[printer_id] = asyncio.create_task(kept())
        done, _waiting = await asyncio.wait({looking}, timeout=within)
        return bool(done) and looking.result() is not None

    def _keep(self, printer_id: int, photo: NotificationPhoto) -> None:
        now = self._now()
        self._kept[printer_id] = _Frame(now, photo)
        self._kept = {
            each: frame
            for each, frame in self._kept.items()
            if now - frame.at <= KEPT_SECONDS
        }
