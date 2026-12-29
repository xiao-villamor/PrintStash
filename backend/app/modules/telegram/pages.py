"""The pictures of the history and the statistics, for the person who asks."""

import asyncio
from dataclasses import replace
from functools import partial

import httpx
from pydantic import TypeAdapter

from app.core.time import utcnow
from app.db.models import TelegramPeriod, TelegramTopic
from app.modules.administration import runtime_config
from app.modules.notifications.notification_renderers import NotificationPhoto
from app.modules.telegram import charts, drawing, history, statistics
from app.modules.telegram.cards import drawn_photo, in_session, saved
from app.modules.telegram.drawing import drawn
from app.modules.telegram.figures import Figures, Span, Unavailable
from app.modules.telegram.links import Person
from app.modules.telegram.requests import AsPerson
from app.modules.telegram.rich import Page
from app.modules.telegram.texts import print_name
from app.schemas.printers import PrintJobRead

_JOBS = TypeAdapter(list[PrintJobRead])


class Pages:
    def __init__(self, as_person: AsPerson) -> None:
        self._as_person = as_person

    async def of_history(self, person: Person, chat_id: int, page: int) -> Page:
        """A page of ended prints. Asking for one more tells whether others follow."""
        response = await self._as_person(
            person,
            "GET",
            "fleet/queue",
            params={
                "history_limit": history.SHOWN + 1,
                "history_offset": page * history.SHOWN,
            },
        )
        response.raise_for_status()
        ended = [
            job
            for job in _JOBS.validate_json(response.content)
            if job.state in history.ENDED
        ]
        shown = await in_session(
            lambda session: history.entries(session, ended[: history.SHOWN])
        )
        more = len(ended) > history.SHOWN
        listed = await in_session(
            lambda session: saved(
                session,
                history.listing(
                    session, chat_id, person.locale, shown, page, more=more
                ),
            )
        )
        photos = await asyncio.gather(*(self._look(person, entry) for entry in shown))
        return replace(listed, photos=[photo for photo in photos if photo is not None])

    async def of_statistics(
        self,
        person: Person,
        chat_id: int,
        topic: TelegramTopic,
        period: TelegramPeriod,
    ) -> Page:
        asked = await self._asked(person, period)
        try:
            picture, remark = await statistics.read(asked, topic)
        except Unavailable as why:
            return Page(statistics.unavailable(person.locale, why))
        keyboard = await in_session(
            lambda session: saved(
                session,
                statistics.choices(session, chat_id, person.locale, topic, period),
            )
        )
        photo = drawn_photo(await drawn(partial(charts.draw, picture)))
        return Page(remark, photos=[photo], keyboard=keyboard)

    async def _asked(self, person: Person, period: TelegramPeriod) -> statistics.Asked:
        now = utcnow().replace(tzinfo=None, microsecond=0)
        return statistics.Asked(
            Figures(self._as_person, person, Span.of(period, now)),
            person.locale,
            period,
            await in_session(runtime_config.currency),
        )

    async def print_photo(
        self,
        person: Person,
        printer_id: int | None,
        job_id: int,
        file_id: int,
        photo_id: int | None,
    ) -> NotificationPhoto | None:
        """How a print ended, or the preview of its file. ``None`` without either."""
        if photo_id is not None:
            taken = await self._get(person, _end_of(printer_id, job_id, photo_id))
            if taken is not None:
                return NotificationPhoto(
                    taken.content, taken.headers["content-type"], "print.jpg"
                )
        preview = await self._get(person, _preview_of(file_id))
        if preview is None:
            return None
        content = await drawn(partial(drawing.portrait, preview.content))
        return None if content is None else drawn_photo(content)

    async def _look(
        self, person: Person, entry: history.Entry
    ) -> NotificationPhoto | None:
        """The same with the name of the print, small, for a collage."""
        job, taken = entry.job, None
        if entry.photo_id is not None:
            end = _end_of(job.printer_id, job.id, entry.photo_id)
            taken = await self._get(person, f"{end}?size=thumbnail")
        if taken is None:
            taken = await self._get(person, _preview_of(job.file_id))
        if taken is None:
            return None
        name = print_name(job.display_name)
        content = await drawn(partial(drawing.labelled, taken.content, name))
        return None if content is None else drawn_photo(content)

    async def _get(self, person: Person, path: str) -> httpx.Response | None:
        """A stored picture, from this process also when an object store has it."""
        taken = await self._as_person(
            person, "GET", path, headers={"X-PrintStash-Delivery": "proxy"}
        )
        return taken if taken.is_success else None


def _end_of(printer_id: int | None, job_id: int, photo_id: int) -> str:
    return f"printers/{printer_id}/jobs/{job_id}/photos/{photo_id}"


def _preview_of(file_id: int) -> str:
    return f"files/{file_id}/thumbnail"
