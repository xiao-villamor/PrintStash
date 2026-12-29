"""Wire the Telegram bot: who it acts as, what it photographs, how it writes."""

from collections.abc import Mapping
from datetime import timedelta

import httpx
from fastapi import FastAPI

from app.modules.identity.auth import create_access_token
from app.modules.notifications.notification_renderers import NotificationPhoto
from app.modules.printing import camera_frames
from app.modules.telegram.links import Person
from app.modules.telegram.reader import BotReader
from app.modules.telegram.requests import AsPerson
from app.modules.work.async_steps import run_async

_ACTS_FOR = timedelta(minutes=2)
_LONGEST_ANSWER = httpx.Timeout(90)


def acting_as(api: FastAPI) -> AsPerson:
    """Reach PrintStash through its own HTTP API, signed in as one person."""

    async def as_person(
        person: Person,
        method: str,
        path: str,
        *,
        json: object = None,
        params: Mapping[str, int | str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        token = create_access_token(
            person.user_id,
            person.username,
            "admin" if person.is_superuser else "write",
            expires_delta=_ACTS_FOR,
            auth_version=person.auth_version,
        )
        transport = httpx.ASGITransport(
            app=api, client=("telegram", 0), raise_app_exceptions=False
        )
        async with httpx.AsyncClient(
            transport=transport, base_url="http://localhost", timeout=_LONGEST_ANSWER
        ) as client:
            return await client.request(
                method,
                f"/api/v1/{path}",
                json=json,
                params=params,
                headers={"Authorization": f"Bearer {token}", **(headers or {})},
            )

    return as_person


def build_reader(api: FastAPI) -> BotReader:
    return BotReader(acting_as(api))


def photograph(printer_id: int) -> NotificationPhoto | None:
    """One new frame of the printer, for a Job that sends a notification."""
    frame = run_async(camera_frames.capture_primary_frame(printer_id))
    if frame is None:
        return None
    return NotificationPhoto(frame.data, frame.media_type, "camera.jpg")
