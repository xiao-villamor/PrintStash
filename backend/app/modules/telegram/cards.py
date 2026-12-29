"""The printers in a chat, one or all of them, kept up to date.

A message in a private chat follows its print by itself for a while, so that a person
can leave it open. What it follows is only in memory: after a restart the card
stays as it was, and its button brings it up to date.
"""

import asyncio
from collections import defaultdict
from collections.abc import (
    Awaitable,
    Callable,
    Collection,
    Iterable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, replace
from enum import Enum, auto
from functools import partial
from typing import TypeVar

import httpx
from sqlmodel import Session

from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import BotLocale, PrintJobState, TelegramAction, User
from app.db.session import get_session_factory
from app.modules.notifications.notification_renderers import NotificationPhoto
from app.modules.printing import cameras
from app.modules.telegram import boards, buttons, links, messages
from app.modules.telegram.api import BotClient, BotError
from app.modules.telegram.drawing import drawn, labelled, whole
from app.modules.telegram.frames import KEPT_SECONDS, Frames
from app.modules.telegram.links import Person
from app.modules.telegram.requests import AsPerson
from app.modules.telegram.rich import Page, Photo
from app.modules.telegram.screens import Place, Screen, Turn
from app.modules.telegram.texts import say
from app.schemas.fleet import FleetPrinterBoardRead, FleetSummary
from app.schemas.printer_cameras import CameraCatalog

logger = get_logger(__name__)

LIVE_EVERY_SECONDS = 60.0
LIVE_FOR_SECONDS = 3600.0
ALBUM = 10
_SETTLES_AFTER_SECONDS = 8.0
_PHOTO_WITHIN_SECONDS = 8.0
_FRAME_WITHIN_SECONDS = 2.5
_FRAME_IS_NEW_SECONDS = 30.0
_PHOTO_IS_NEW_SECONDS = 3.0
_T = TypeVar("_T")


async def in_session(work: Callable[[Session], _T]) -> _T:
    """Run database work off the event loop, in one session that ends with it."""

    def run() -> _T:
        with get_session_factory().scoped_session() as session:
            session.expire_on_commit = False
            return work(session)

    return await asyncio.to_thread(run)


def saved(session: Session, message: _T) -> _T:
    """Commit the buttons of ``message``, so that they exist before they are sent."""
    buttons.prune(session, utcnow())
    session.commit()
    return message


def drawn_photo(content: bytes) -> NotificationPhoto:
    return NotificationPhoto(content, "image/jpeg", "printstash.jpg")


@dataclass(frozen=True)
class Following:
    """A card that follows its print, or the list when it names no printer.

    ``frames`` are the photos of the list as they were sent, each with its name in
    Telegram, so that one that is still the last is not sent again. A press or a new
    card replaces the card.
    """

    place: Place
    printer_id: int | None
    job_id: int | None
    listed: list[int]
    frames: Mapping[int, tuple[NotificationPhoto, str]]
    shown: Page
    locale: BotLocale
    due: float
    until: float


@dataclass(frozen=True)
class _Asked:
    """What somebody told a printer to do from a chat, until it says so itself."""

    job_id: int | None
    state: PrintJobState
    until: float


class _Camera(Enum):
    """What a camera did for one card."""

    NONE = auto()
    SEEN = auto()
    WAITING = auto()
    SILENT = auto()


class LiveCards:
    """What each private chat shows and follows. Outlives a conversation.

    A chat follows at most one card. ``frames`` are the small photos of the lists
    and ``photos`` the whole ones of the cards.
    """

    def __init__(self) -> None:
        self.frames = Frames(lambda: self.now())
        self.photos = Frames(lambda: self.now())
        self.screens: defaultdict[int, Screen] = defaultdict(Screen)
        self._cards: dict[int, Following] = {}
        self._asked: dict[int, _Asked] = {}
        self._writing: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)

    @staticmethod
    def now() -> float:
        return asyncio.get_running_loop().time()

    def writing(self, chat_id: int) -> asyncio.Lock:
        """Held while a card is written, so that an old one never lands last."""
        return self._writing[chat_id]

    def asked(self, printer_id: int, job_id: int | None, state: PrintJobState) -> None:
        """Show a print in ``state`` until its printer reports it, or takes too long."""
        until = self.now() + messages.SETTLES_WITHIN.total_seconds()
        self._asked[printer_id] = _Asked(job_id, state, until)

    def as_asked(self, board: FleetPrinterBoardRead) -> FleetPrinterBoardRead:
        """A printer as it was just told to be, if it does not report it yet."""
        asked = self._asked.get(board.printer_id)
        if asked is None:
            return board
        if (
            self.now() < asked.until
            and boards.is_busy(board)
            and board.current_job_id == asked.job_id
            and not boards.reports(board, asked.state)
        ):
            return boards.as_asked(board, asked.state)
        del self._asked[board.printer_id]
        return board

    def is_cancelled(self, printer_id: int) -> bool:
        asked = self._asked.get(printer_id)
        return asked is not None and asked.state is PrintJobState.CANCELLED

    def again_in(self, printer_ids: Iterable[int]) -> float:
        """How long until the next look, short while a printer has yet to answer."""
        settling = any(printer_id in self._asked for printer_id in printer_ids)
        return _SETTLES_AFTER_SECONDS if settling else LIVE_EVERY_SECONDS

    def due(self) -> list[Following]:
        now = self.now()
        return [card for card in self._cards.values() if card.due <= now]

    def all(self) -> list[Following]:
        return list(self._cards.values())

    def is_current(self, card: Following) -> bool:
        return self._cards.get(card.place.chat_id) is card

    def follows(self, chat_id: int, message_id: int) -> bool:
        card = self._cards.get(chat_id)
        return card is not None and card.place.message_id == message_id

    def follow(self, card: Following) -> None:
        self._cards[card.place.chat_id] = card

    def hold(self, chat_id: int) -> None:
        """Leave a card alone while somebody uses it or answers its question."""
        card = self._cards.get(chat_id)
        if card is not None:
            wait = buttons.CONFIRMATION_LIFETIME.total_seconds()
            self.follow(replace(card, due=self.now() + wait))

    def hurry(self, chat_id: int) -> None:
        """Bring a card up to date soon after somebody used it."""
        card = self._cards.get(chat_id)
        if card is not None:
            self.follow(replace(card, due=self.now() + _SETTLES_AFTER_SECONDS))

    def drop(self, chat_id: int) -> Following | None:
        return self._cards.pop(chat_id, None)

    def forget(self) -> None:
        self._cards.clear()
        self._asked.clear()
        self.screens.clear()


@dataclass(frozen=True)
class _Seen:
    board: FleetPrinterBoardRead
    alone: bool
    camera: _Camera
    photo: NotificationPhoto | None


def _noted(locale: BotLocale, page: Page, *keys: str) -> Page:
    refresh = say(locale, "button.show_printer")
    notes = [say(locale, key, refresh=refresh) for key in keys]
    return replace(page, note=" ".join(notes)) if notes else page


def _finished(locale: BotLocale, page: Page, camera: _Camera, *, follows: bool) -> Page:
    """A card with what it says below: its camera, and that it follows its print.

    One that follows needs no Refresh button, which opens its last row.
    """
    notes = []
    if camera is _Camera.WAITING:
        notes.append("camera.waiting")
    elif camera is _Camera.SILENT:
        notes.append("camera.failed")
    if follows:
        *rows, (_refresh, *others) = page.keyboard
        page = replace(page, keyboard=[*rows, others] if others else rows)
        notes.append("live.on")
    return _noted(locale, page, *notes)


class Cards:
    def __init__(
        self, client: BotClient, as_person: AsPerson, followed: LiveCards
    ) -> None:
        self._client = client
        self._as_person = as_person
        self._live = followed

    async def printers(self, person: Person) -> list[FleetPrinterBoardRead]:
        response = await self._as_person(person, "GET", "fleet/summary")
        response.raise_for_status()
        found = FleetSummary.model_validate_json(response.content).printers
        return [self._live.as_asked(board) for board in found]

    async def show(
        self,
        person: Person,
        chat_id: int,
        locale: BotLocale,
        printer_id: int,
        *,
        turn: Turn | None = None,
        instead_of: Place | None = None,
        photograph: bool = True,
        needs_photo: bool = False,
        question: tuple[TelegramAction, int | None] | None = None,
        just: boards.Just | None = None,
    ) -> bool:
        """Write the card, in a new message or in one that is there.

        ``False`` when the person has no such printer, or when the card was only
        wanted for a photo and there is none. Nothing is written then. A slow camera
        does not hold a private chat: its photo comes a moment after the card.
        ``question`` is what to confirm, and the print that it is about.
        """
        alone = chat_id > 0
        seen = await self._look(
            person,
            chat_id,
            printer_id,
            photograph=photograph,
            within=_FRAME_WITHIN_SECONDS if alone else _PHOTO_WITHIN_SECONDS,
            announce=True,
        )
        if seen is None:
            return False
        waits = alone and seen.camera is _Camera.WAITING
        if not waits and seen.camera is _Camera.WAITING:
            seen = replace(seen, camera=_Camera.SILENT)
        if needs_photo and seen.camera in {_Camera.NONE, _Camera.SILENT}:
            return False
        kept: Sequence[Photo] = ()
        if instead_of is not None and (waits or not photograph):
            kept = instead_of.photos
        photos = kept if seen.photo is None else [seen.photo]
        message = await in_session(
            lambda session: saved(
                session,
                boards.card(
                    session,
                    chat_id,
                    locale,
                    session.get_one(User, person.user_id),
                    seen.board,
                    pictured=waits or bool(photos),
                    alone=seen.alone,
                    question=question,
                    just=just,
                    cancelled=self._live.is_cancelled(printer_id),
                ),
            )
        )
        page = Page.of(message, photos)
        busy = boards.is_busy(seen.board)
        follows = question is None and alone and (busy or waits)
        card = None
        async with self._live.writing(chat_id):
            if turn is not None:
                turn.check()
            earlier = self._live.drop(chat_id) if question is None else None
            place, gone = await self._land(
                chat_id,
                instead_of,
                _finished(locale, page, seen.camera, follows=follows and busy),
            )
            if follows:
                now = self._live.now()
                soon = self._live.again_in([printer_id])
                if just is not None:
                    soon = _SETTLES_AFTER_SECONDS
                card = Following(
                    place=place,
                    printer_id=printer_id,
                    job_id=seen.board.current_job_id,
                    listed=[printer_id],
                    frames={},
                    shown=page,
                    locale=locale,
                    due=now + soon,
                    until=now + LIVE_FOR_SECONDS,
                )
                self._live.follow(card)
        await self._leave(earlier, [place.message_id, *gone])
        if waits and card is not None:
            came = await self._photo_of(person, printer_id, _PHOTO_WITHIN_SECONDS)
            if self._live.is_current(card):
                await self._follow(card, silent=came is not _Camera.SEEN)
        return True

    async def put(
        self,
        chat_id: int,
        page: Page,
        *,
        turn: Turn | None = None,
        instead_of: Place | None = None,
    ) -> Place:
        """Write a page that follows nothing, in a new message or in one that is there."""
        async with self._live.writing(chat_id):
            if turn is not None:
                turn.check()
            earlier = None
            if instead_of is None or self._live.follows(chat_id, instead_of.message_id):
                earlier = self._live.drop(chat_id)
            place, gone = await self._land(chat_id, instead_of, page)
        await self._leave(earlier, [place.message_id, *gone])
        return place

    async def _land(
        self, chat_id: int, place: Place | None, page: Page
    ) -> tuple[Place, Collection[int]]:
        """Write a page. Returns where, and the messages that it took out of the chat."""
        written = await self.write(chat_id, place, page)
        if place is None:
            return written, await self._tidy(chat_id, [written.message_id])
        if chat_id > 0:
            self._live.screens[chat_id].keep(place.message_id)
        return written, ()

    async def clear(self, chat_id: int, turn: Turn) -> None:
        """Take the last answer out of a private chat."""
        async with self._live.writing(chat_id):
            turn.check()
            earlier = self._live.drop(chat_id)
            gone = await self._tidy(chat_id, [])
        await self._leave(earlier, gone)

    async def _tidy(self, chat_id: int, numbers: Sequence[int]) -> Collection[int]:
        """Leave only the last answer in a private chat. A group keeps them all."""
        if chat_id < 0:
            return ()
        self._live.screens[chat_id].wrote(numbers)
        gone = self._live.screens[chat_id].turned(numbers)
        if gone:
            await self._quietly(self._client.delete_all(chat_id, gone))
        return gone

    async def _leave(self, earlier: Following | None, used: Collection[int]) -> None:
        """Say on the card before that it follows no longer, if it is still there."""
        if earlier is not None and earlier.place.message_id not in used:
            await self._quietly(self._rest(earlier))

    async def show_all(
        self,
        person: Person,
        chat_id: int,
        locale: BotLocale,
        found: Sequence[FleetPrinterBoardRead],
        *,
        turn: Turn | None = None,
        instead_of: Place | None = None,
    ) -> None:
        """Write the list of the printers, which follows them while any prints.

        A camera that is slow does not hold it: the list is sent without that photo
        and written again a moment later.
        """
        page = await in_session(
            lambda session: saved(
                session, boards.printers(session, chat_id, locale, found)
            )
        )
        alone = chat_id > 0
        within = _FRAME_WITHIN_SECONDS if alone else _PHOTO_WITHIN_SECONDS
        photos, missing = await self._frames(
            person, chat_id, found, within=within, refreshed=False
        )
        page = replace(page, photos=list(photos.values()))
        busy = any(boards.is_busy(board) for board in found)
        async with self._live.writing(chat_id):
            if turn is not None:
                turn.check()
            earlier = self._live.drop(chat_id)
            place, gone = await self._land(
                chat_id,
                instead_of,
                _noted(locale, page, "live.on") if alone and busy else page,
            )
            if alone and (busy or missing):
                now = self._live.now()
                soon = self._live.again_in(_listed(found))
                if missing:
                    soon = _SETTLES_AFTER_SECONDS
                self._live.follow(
                    Following(
                        place=place,
                        printer_id=None,
                        job_id=None,
                        listed=_listed(found),
                        frames=_sent(photos, place),
                        shown=page,
                        locale=locale,
                        due=now + soon,
                        until=now + LIVE_FOR_SECONDS,
                    )
                )
        await self._leave(earlier, [place.message_id, *gone])

    async def _frames(
        self,
        person: Person,
        chat_id: int,
        found: Sequence[FleetPrinterBoardRead],
        *,
        within: float,
        refreshed: bool,
    ) -> tuple[Mapping[int, NotificationPhoto], bool]:
        """What the cameras of a list see, and whether any did not answer in time.

        A list that is brought up to date asks only the printers that print: nothing
        moves on the others.
        """
        visible = await in_session(
            lambda session: cameras.visible_camera_printers(
                session, session.get_one(User, person.user_id)
            )
        )
        wanted = [
            board
            for board in boards.pictured(boards.arranged(found))
            if board.printer_id in visible
        ]
        frames = self._live.frames
        old = [
            board
            for board in wanted
            if frames.recent(
                board.printer_id,
                KEPT_SECONDS
                if refreshed and not boards.is_busy(board)
                else _FRAME_IS_NEW_SECONDS,
            )
            is None
        ]

        async def take(board: FleetPrinterBoardRead) -> NotificationPhoto | None:
            taken = await self._photograph(person, board.printer_id)
            if taken is None:
                return None
            content = await drawn(partial(labelled, taken.content, board.name))
            return None if content is None else drawn_photo(content)

        if old and not refreshed:
            await self._quietly(self._client.taking_photo(chat_id))
        seen = await asyncio.gather(
            *(
                frames.look(board.printer_id, partial(take, board), within)
                for board in old
            )
        )
        photos = {
            board.printer_id: photo
            for board in wanted
            if (photo := frames.recent(board.printer_id)) is not None
        }
        return photos, not all(seen)

    async def album(
        self,
        person: Person,
        chat_id: int,
        locale: BotLocale,
        printer_ids: Collection[int],
        turn: Turn | None = None,
    ) -> bool:
        """A photo of each printer, those that print first. ``False`` without any."""
        await self._quietly(self._client.taking_photo(chat_id))
        found = [
            board
            for board in await self.printers(person)
            if board.printer_id in printer_ids
        ]
        found.sort(key=lambda board: (not boards.is_busy(board), board.name.casefold()))

        async def take(board: FleetPrinterBoardRead) -> NotificationPhoto | None:
            photo = await self._in_time(person, board.printer_id, _PHOTO_WITHIN_SECONDS)
            if photo is None:
                return None
            content = await drawn(partial(whole, photo.content, board.name))
            return None if content is None else drawn_photo(content)

        taken = await asyncio.gather(*(take(board) for board in found[:ALBUM]))
        photos = [
            (photo, boards.caption(locale, board))
            for board, photo in zip(found, taken, strict=False)
            if photo is not None
        ]
        if len(photos) < 2:
            for photo, words in photos:
                await self.put(chat_id, Page(words, photos=[photo]), turn=turn)
            return bool(photos)
        async with self._live.writing(chat_id):
            if turn is not None:
                turn.check()
            earlier = self._live.drop(chat_id)
            numbers = await self._client.send_album(chat_id, photos)
            gone = await self._tidy(chat_id, numbers)
        await self._leave(earlier, gone)
        return True

    async def _in_time(
        self, person: Person, printer_id: int, seconds: float
    ) -> NotificationPhoto | None:
        try:
            async with asyncio.timeout(seconds):
                return await self._photograph(person, printer_id)
        except TimeoutError, httpx.HTTPError:
            return None

    async def _photo_of(
        self, person: Person, printer_id: int, within: float
    ) -> _Camera:
        """Ask a camera for a photo of now, and wait at most ``within`` seconds."""
        photos = self._live.photos
        if photos.recent(printer_id, _PHOTO_IS_NEW_SECONDS) is not None:
            return _Camera.SEEN
        take = partial(self._in_time, person, printer_id, _PHOTO_WITHIN_SECONDS)
        if await photos.look(printer_id, take, within):
            return _Camera.SEEN
        return _Camera.WAITING if photos.is_looking(printer_id) else _Camera.SILENT

    async def keep_up(self) -> None:
        """Bring the cards that are due up to date."""
        await asyncio.gather(*(self._follow(card) for card in self._live.due()))

    async def rest(self) -> None:
        """Say on every followed card that it follows no longer."""
        cards = self._live.all()
        self._live.forget()
        await asyncio.gather(*(self._quietly(self._rest(card)) for card in cards))

    async def _look(
        self,
        person: Person,
        chat_id: int,
        printer_id: int,
        *,
        photograph: bool,
        within: float,
        announce: bool,
    ) -> _Seen | None:
        async def picture() -> _Camera:
            if not photograph or not await in_session(
                lambda session: (
                    printer_id
                    in cameras.visible_camera_printers(
                        session, session.get_one(User, person.user_id)
                    )
                )
            ):
                return _Camera.NONE
            if not announce:
                return await self._photo_of(person, printer_id, within)
            camera, _ = await asyncio.gather(
                self._photo_of(person, printer_id, within),
                self._quietly(self._client.taking_photo(chat_id)),
            )
            return camera

        found, camera = await asyncio.gather(self.printers(person), picture())
        board = next((each for each in found if each.printer_id == printer_id), None)
        if board is None:
            return None
        photo = self._live.photos.recent(printer_id) if camera is _Camera.SEEN else None
        return _Seen(board, len(found) == 1, camera, photo)

    async def _photograph(
        self, person: Person, printer_id: int
    ) -> NotificationPhoto | None:
        path = f"printers/{printer_id}/cameras"
        found = await self._as_person(person, "GET", path)
        if found.is_error:
            return None
        catalog = CameraCatalog.model_validate_json(found.content)
        usable = [camera for camera in catalog.cameras if camera.enabled]
        if not usable:
            return None
        camera = next((each for each in usable if each.is_primary), usable[0])
        taken = await self._as_person(person, "GET", f"{path}/{camera.id}/snapshot")
        if taken.is_error:
            return None
        return NotificationPhoto(
            taken.content, taken.headers["content-type"], "camera.jpg"
        )

    async def write(self, chat_id: int, place: Place | None, page: Page) -> Place:
        """Put ``page`` in a new message or in ``place``."""
        if place is None:
            number, photos = await self._client.send_page(chat_id, page)
            return Place(chat_id, number, photos)
        photos = await self._client.edit_page(chat_id, place.message_id, page)
        return place if photos is None else replace(place, photos=photos)

    async def _follow(self, card: Following, *, silent: bool = False) -> None:
        """Bring a card up to date. ``silent`` says that its camera just failed."""
        try:
            await self._bring_up_to_date(card, silent=silent)
        except BotError as exc:
            logger.info("telegram card not updated: %s", exc)
            if exc.status == httpx.codes.BAD_REQUEST and self._live.is_current(card):
                self._live.drop(card.place.chat_id)
            else:
                self._later(card, exc.retry_after)
        except httpx.HTTPError as exc:
            logger.info("telegram card not updated: %s", type(exc).__name__)
            self._later(card, None)

    def _later(self, card: Following, seconds: int | None) -> None:
        if self._live.is_current(card):
            wait = max(LIVE_EVERY_SECONDS, seconds or 0)
            self._live.follow(replace(card, due=self._live.now() + wait))

    async def _bring_up_to_date(self, card: Following, *, silent: bool) -> None:
        chat_id = card.place.chat_id
        if self._live.now() >= card.until:
            self._live.drop(chat_id)
            await self._rest(card)
            return
        person = await in_session(lambda session: links.person_of(session, chat_id))
        if card.printer_id is None:
            await self._bring_list_up_to_date(card, person)
            return
        seen = (
            None
            if person is None
            else await self._look(
                person,
                chat_id,
                card.printer_id,
                photograph=not silent,
                within=_PHOTO_WITHIN_SECONDS,
                announce=False,
            )
        )
        if person is None or seen is None:
            if self._live.is_current(card):
                self._live.drop(chat_id)
            return
        locale = person.locale
        photos = [] if seen.photo is None else [seen.photo]
        silent = silent or seen.camera in {_Camera.WAITING, _Camera.SILENT}
        camera = _Camera.SILENT if silent else seen.camera

        def composed(session: Session) -> Page:
            written = boards.card(
                session,
                chat_id,
                locale,
                session.get_one(User, person.user_id),
                seen.board,
                pictured=bool(photos),
                alone=seen.alone,
                cancelled=self._live.is_cancelled(seen.board.printer_id),
            )
            message = Page.of(written, photos)
            if seen.board.current_job_id == card.job_id and _labels(message) == _labels(
                card.shown
            ):
                session.rollback()
                return replace(message, keyboard=card.shown.keyboard)
            return saved(session, message)

        message = await in_session(composed)
        busy = boards.is_busy(seen.board)
        async with self._live.writing(chat_id):
            if not self._live.is_current(card):
                return
            place = await self.write(
                chat_id,
                card.place,
                _finished(locale, message, camera, follows=busy),
            )
            if not busy:
                self._live.drop(chat_id)
                return
            self._live.follow(
                replace(
                    card,
                    place=place,
                    job_id=seen.board.current_job_id,
                    shown=message,
                    locale=locale,
                    due=self._live.now() + self._live.again_in([seen.board.printer_id]),
                )
            )

    async def _bring_list_up_to_date(
        self, card: Following, person: Person | None
    ) -> None:
        chat_id = card.place.chat_id
        found = [] if person is None else await self.printers(person)
        if person is None or not found:
            if self._live.is_current(card):
                self._live.drop(chat_id)
            return

        locale = person.locale

        def composed(session: Session) -> Page:
            page = boards.printers(session, chat_id, locale, found)
            if _listed(found) != card.listed or _labels(page) != _labels(card.shown):
                return saved(session, page)
            session.rollback()
            rows = [
                replace(row, button=before.button)
                for row, before in zip(page.rows, card.shown.rows, strict=True)
            ]
            return replace(page, rows=rows)

        page = await in_session(composed)
        photos, _missing = await self._frames(
            person, chat_id, found, within=_PHOTO_WITHIN_SECONDS, refreshed=True
        )
        page = replace(page, photos=_still(photos, card.frames))
        busy = any(boards.is_busy(board) for board in found)
        async with self._live.writing(chat_id):
            if not self._live.is_current(card):
                return
            place = await self.write(
                chat_id,
                card.place,
                _noted(locale, page, "live.on") if busy else page,
            )
            if not busy:
                self._live.drop(chat_id)
                return
            self._live.follow(
                replace(
                    card,
                    place=place,
                    listed=_listed(found),
                    frames=_sent(photos, place),
                    shown=page,
                    locale=locale,
                    due=self._live.now() + self._live.again_in(_listed(found)),
                )
            )

    async def _rest(self, card: Following) -> None:
        key = "live.off" if card.printer_id is not None else "live.list_off"
        page = replace(card.shown, photos=card.place.photos)
        await self._client.edit_page(
            card.place.chat_id, card.place.message_id, _noted(card.locale, page, key)
        )

    @staticmethod
    async def _quietly(work: Awaitable[None]) -> None:
        try:
            await work
        except BotError as exc:
            logger.info("telegram did not take a detail: %s", exc)


def _listed(found: Sequence[FleetPrinterBoardRead]) -> list[int]:
    return [board.printer_id for board in boards.arranged(found).everyone]


def _labels(page: Page) -> list[str]:
    keys = [button["text"] for row in page.keyboard for button in row]
    return [*keys, *(row.name for row in page.rows)]


def _sent(
    photos: Mapping[int, NotificationPhoto], place: Place
) -> dict[int, tuple[NotificationPhoto, str]]:
    """The photos of a list with the names they have now, which come in order."""
    if len(photos) != len(place.photos):
        return {}
    pairs = zip(photos.items(), place.photos, strict=True)
    return {printer_id: (photo, name) for (printer_id, photo), name in pairs}


def _still(
    photos: Mapping[int, NotificationPhoto],
    sent: Mapping[int, tuple[NotificationPhoto, str]],
) -> list[Photo]:
    """The photos to write, those that Telegram has already by their names."""
    return [
        sent[printer_id][1]
        if printer_id in sent and sent[printer_id][0] is photo
        else photo
        for printer_id, photo in photos.items()
    ]
