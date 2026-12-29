"""A camera is asked once, and a slow one does not lose what it saw."""

import asyncio

import pytest

from app.modules.notifications.notification_renderers import NotificationPhoto
from app.modules.telegram.frames import KEPT_SECONDS, Frames

pytestmark = pytest.mark.asyncio
PHOTO = NotificationPhoto(b"x", "image/jpeg", "x.jpg")


class Camera:
    def __init__(self, photo: NotificationPhoto | None = PHOTO) -> None:
        self.photo = photo
        self.asked = 0
        self.ready = asyncio.Event()

    async def take(self) -> NotificationPhoto | None:
        self.asked += 1
        await self.ready.wait()
        return self.photo


class TestLook:
    async def test_two_people_at_once_ask_it_once(self) -> None:
        frames, camera = Frames(lambda: 0.0), Camera()
        looks = [asyncio.create_task(frames.look(1, camera.take, 5)) for _ in range(2)]
        await asyncio.sleep(0)
        camera.ready.set()
        assert await asyncio.gather(*looks) == [True, True] and camera.asked == 1

    async def test_a_slow_one_goes_on_after_nobody_waits(self) -> None:
        frames, camera = Frames(lambda: 0.0), Camera()
        assert not await frames.look(1, camera.take, 0.01)
        assert frames.recent(1) is None
        camera.ready.set()
        await asyncio.sleep(0.01)
        assert frames.recent(1) is PHOTO

    async def test_one_that_says_nothing_can_be_asked_again(self) -> None:
        frames, camera = Frames(lambda: 0.0), Camera(photo=None)
        camera.ready.set()
        assert not await frames.look(1, camera.take, 5)
        assert not await frames.look(1, camera.take, 5)
        assert camera.asked == 2 and frames.recent(1) is None


class TestRecent:
    async def test_is_only_as_old_as_asked(self) -> None:
        clock = [0.0]
        frames, camera = Frames(lambda: clock[0]), Camera()
        camera.ready.set()
        await frames.look(1, camera.take, 5)
        clock[0] = 31
        assert frames.recent(1, 30) is None and frames.recent(1) is PHOTO
        clock[0] = KEPT_SECONDS + 1
        assert frames.recent(1) is None

    async def test_old_ones_leave_the_memory(self) -> None:
        clock = [0.0]
        frames, camera = Frames(lambda: clock[0]), Camera()
        camera.ready.set()
        await frames.look(1, camera.take, 5)
        clock[0] = KEPT_SECONDS + 1
        await frames.look(2, camera.take, 5)
        assert list(frames._kept) == [2]
