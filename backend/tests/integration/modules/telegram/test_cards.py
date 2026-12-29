"""A card left open follows its print, and never fights the person who uses it."""

import asyncio
from collections.abc import Callable, Iterator

import httpx
import pytest
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    BotLocale,
    Printer,
    PrinterRole,
    PrinterStatus,
    PrintJob,
    PrintJobState,
    TelegramBot,
    TelegramButton,
    TelegramChat,
    User,
)
from app.modules.notifications.notification_renderers import NotificationPhoto
from app.modules.telegram import cards
from app.modules.telegram import conversation as conversations
from app.modules.telegram.cards import LiveCards
from app.modules.telegram.conversation import Conversation
from app.modules.telegram.links import Person
from app.modules.telegram.updates import Update
from tests.factories import (
    a_gcode_artifact,
    build_print_job,
    build_printer,
    build_telegram_chat,
    build_user,
    grant_camera_role,
    grant_printer_role,
    jpeg_bytes,
)
from tests.factories.credentials import build_printer_camera
from tests.fakes.telegram_bot import TelegramWorld
from tests.integration.modules.telegram.conftest import Api, Hear

pytestmark = pytest.mark.asyncio
OK = httpx.Response(200, json={"ok": True})
LATER = cards.LIVE_EVERY_SECONDS + 1


@pytest.fixture
def wait(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[float], None]]:
    clock = [1000.0]
    monkeypatch.setattr(LiveCards, "now", staticmethod(lambda: clock[0]))

    def advance(seconds: float) -> None:
        clock[0] += seconds

    yield advance


@pytest.fixture
def ana(db_session: Session) -> User:
    return build_user(db_session, "ana")


@pytest.fixture
def printer(db_session: Session, ana: User, printstash: Api) -> Printer:
    printer = build_printer(db_session, name="Voron", status=PrinterStatus.PRINTING)
    grant_printer_role(db_session, ana, printer, PrinterRole.CONTROL)
    build_printer_camera(db_session, printer.id)
    grant_camera_role(db_session, ana, printer)
    printstash.answers["/snapshot"] = _photo(b"")
    return printer


@pytest.fixture
def chat(db_session: Session, bot: TelegramBot, ana: User) -> TelegramChat:
    return build_telegram_chat(db_session, ana, chat_id=70)


@pytest.fixture(autouse=True)
def job(db_session: Session, printer: Printer) -> PrintJob:
    return build_print_job(
        db_session,
        a_gcode_artifact(db_session, "Vase"),
        printer=printer,
        state=PrintJobState.PRINTING,
        started_at=utcnow(),
    )


def _photo(more: bytes) -> httpx.Response:
    return httpx.Response(
        200, content=jpeg_bytes() + more, headers={"content-type": "image/jpeg"}
    )


async def _open(world: TelegramWorld, hear: Hear) -> None:
    world.write("/status", sender=70)
    await hear()


class TestOpenCard:
    async def test_follows_the_print_with_new_photos(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        conversation: Conversation,
        printstash: Api,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        await _open(world, hear)
        card = world.last
        assert world.actions == ["upload_photo"] and "Updates by itself" in card.text
        before = list(card.buttons)
        made = db_session.exec(select(TelegramButton.token)).all()
        printstash.answers["/snapshot"] = _photo(b"later")
        await conversation.cards.keep_up()
        assert card.edits == 0
        wait(LATER)
        await conversation.cards.keep_up()
        assert card.photo is not None and card.photo.endswith(b"later")
        assert card.buttons == before and world.messages == [card]
        assert db_session.exec(select(TelegramButton.token)).all() == made

    async def test_ends_with_the_print(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        printer: Printer,
        job: PrintJob,
        conversation: Conversation,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        await _open(world, hear)
        printer.status, job.state = PrinterStatus.READY, PrintJobState.COMPLETED
        db_session.commit()
        wait(LATER)
        await conversation.cards.keep_up()
        assert "Ready" in world.last.text and "by itself" not in world.last.text
        assert "Pause" not in world.last.labels
        wait(LATER)
        await conversation.cards.keep_up()
        assert world.last.edits == 1

    async def test_says_when_it_stops_after_a_while(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        conversation: Conversation,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        await _open(world, hear)
        wait(cards.LIVE_FOR_SECONDS + 1)
        await conversation.cards.keep_up()
        assert "No longer updates by itself. Press Refresh." in world.last.text

    async def test_a_new_card_takes_the_place_of_the_last(
        self, world: TelegramWorld, chat: TelegramChat, hear: Hear
    ) -> None:
        await _open(world, hear)
        first = world.last
        await _open(world, hear)
        assert len(world.messages) == 1 and world.last is not first
        assert "Updates by itself" in world.last.text and first.edits == 0

    async def test_one_that_cannot_be_deleted_says_that_it_stops(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        conversation: Conversation,
        hear: Hear,
    ) -> None:
        await _open(world, hear)
        first = world.last
        conversation._live.screens[70].pages = ()
        await _open(world, hear)
        assert "No longer updates" in first.text

    async def test_a_group_gets_a_card_that_stays_still(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        conversation: Conversation,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        group = build_telegram_chat(db_session)
        world.write("/status", sender=70, chat=group.chat_id)
        await hear()
        wait(LATER)
        await conversation.cards.keep_up()
        assert "by itself" not in world.last.text and world.last.edits == 0

    async def test_shows_nothing_more_once_access_ends(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        ana: User,
        conversation: Conversation,
        printstash: Api,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        await _open(world, hear)
        ana.is_active = False
        db_session.commit()
        printstash.calls.clear()
        for _ in range(2):
            wait(LATER)
            await conversation.cards.keep_up()
        assert printstash.calls == [] and world.last.edits == 0

    async def test_a_deleted_card_is_left_alone(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        conversation: Conversation,
        printstash: Api,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        await _open(world, hear)
        world.messages.clear()
        wait(LATER)
        await conversation.cards.keep_up()
        printstash.calls.clear()
        wait(LATER)
        await conversation.cards.keep_up()
        assert printstash.calls == [] and world.messages == []

    async def test_a_silent_camera_takes_its_old_photo_away(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        conversation: Conversation,
        printstash: Api,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        await _open(world, hear)
        printstash.answers["/snapshot"] = httpx.Response(502)
        wait(LATER)
        await conversation.cards.keep_up()
        assert world.last.photo is None
        assert "The camera did not answer. Updates by itself" in world.last.text

    async def test_speaks_the_language_chosen_since(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        conversation: Conversation,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        await _open(world, hear)
        chat.locale = BotLocale.SPANISH
        db_session.commit()
        wait(LATER)
        await conversation.cards.keep_up()
        assert "Pausar" in world.last.labels


class TestSlowCamera:
    @pytest.fixture
    def slow(
        self, conversation: Conversation, monkeypatch: pytest.MonkeyPatch
    ) -> asyncio.Event:
        """A camera that answers once this is set."""
        answer = asyncio.Event()
        monkeypatch.setattr(cards, "_FRAME_WITHIN_SECONDS", 0.05)
        real = conversation.cards._photograph

        async def take(person: Person, printer_id: int) -> NotificationPhoto | None:
            await answer.wait()
            return await real(person, printer_id)

        monkeypatch.setattr(conversation.cards, "_photograph", take)
        return answer

    async def _until(self, world: TelegramWorld, words: str) -> None:
        async with asyncio.timeout(5):
            while not world.messages or words not in world.last.text:
                await asyncio.sleep(0.01)

    async def test_does_not_hold_the_card(
        self, world: TelegramWorld, chat: TelegramChat, hear: Hear, slow: asyncio.Event
    ) -> None:
        opening = asyncio.create_task(_open(world, hear))
        await self._until(world, "Waiting for the camera")
        assert world.last.photo is None and "Pause" in world.last.labels
        slow.set()
        await opening
        assert world.last.photo == jpeg_bytes() and len(world.messages) == 1
        assert "Waiting" not in world.last.text

    async def test_that_never_answers_is_said_on_the_card(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        hear: Hear,
        slow: asyncio.Event,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(cards, "_PHOTO_WITHIN_SECONDS", 0.3)
        await _open(world, hear)
        assert "The camera did not answer." in world.last.text
        assert "See camera" in world.last.labels

    @pytest.mark.parametrize("answers", [True, False])
    async def test_does_not_keep_the_button_waiting(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        hear: Hear,
        slow: asyncio.Event,
        printstash: Api,
        monkeypatch: pytest.MonkeyPatch,
        answers: bool,
    ) -> None:
        monkeypatch.setattr(conversations, "_ACKNOWLEDGED_WITHIN_SECONDS", 0.05)
        monkeypatch.setattr(cards, "_FRAME_WITHIN_SECONDS", 5)
        photo, printstash.answers["/snapshot"] = (
            printstash.answers["/snapshot"],
            httpx.Response(502),
        )
        slow.set()
        await _open(world, hear)
        slow.clear()
        if answers:
            printstash.answers["/snapshot"] = photo
        world.press(world.last, "See camera", sender=70)
        pressed = asyncio.create_task(hear())
        async with asyncio.timeout(5):
            while not world.toasts:
                await asyncio.sleep(0.01)
        assert world.toasts[-1].text == ""
        slow.set()
        await pressed
        if answers:
            assert world.last.photo == jpeg_bytes()
        else:
            assert world.last.text == "The camera did not answer."

    async def test_does_not_write_over_a_question(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        conversation: Conversation,
        hear: Hear,
        slow: asyncio.Event,
    ) -> None:
        opening = asyncio.create_task(_open(world, hear))
        await self._until(world, "Waiting for the camera")
        world.press(world.last, "Cancel print", sender=70)
        *_, press = await world.updates(None, 0)
        await conversation.hear(Update.model_validate(press), late=False)
        slow.set()
        await opening
        assert "Yes, cancel it" in world.last.labels


class TestUsedCard:
    async def test_a_question_waits_for_its_answer(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        conversation: Conversation,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        await _open(world, hear)
        wait(LATER - 5)
        world.press(world.last, "Cancel print", sender=70)
        await hear()
        wait(10)
        await conversation.cards.keep_up()
        assert "Yes, cancel it" in world.last.labels
        wait(LATER)
        await conversation.cards.keep_up()
        assert "Pause" in world.last.labels

    async def test_a_press_soon_brings_a_new_photo(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        conversation: Conversation,
        printstash: Api,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        printstash.answers["/pause"] = OK
        await _open(world, hear)
        world.press(world.last, "Pause", sender=70)
        await hear()
        assert "Paused by ana." in world.last.text and "Resume" in world.last.labels
        printstash.answers["/snapshot"] = _photo(b"paused")
        wait(10)
        await conversation.cards.keep_up()
        assert world.last.photo is not None and world.last.photo.endswith(b"paused")

    async def test_a_double_tap_leaves_what_was_done(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        conversation: Conversation,
        printstash: Api,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        printstash.answers["/pause"] = OK
        await _open(world, hear)
        card = world.last
        data = card.buttons[0]["callback_data"]
        for _ in range(2):
            world.press_data(card, data, sender=70)
        await hear()
        assert len(printstash.writes) == 1
        assert "Paused by ana." in card.text and "Resume" in card.labels
        wait(10)
        await conversation.cards.keep_up()
        assert "Voron</b> · Paused" in card.text and "Resume" in card.labels

    @pytest.mark.parametrize("look", ["Voron", "/status"])
    async def test_every_view_shows_what_the_printer_was_told(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        ana: User,
        printstash: Api,
        hear: Hear,
        look: str,
    ) -> None:
        prusa = build_printer(db_session, name="Prusa")
        grant_printer_role(db_session, ana, prusa, PrinterRole.VIEW)
        printstash.answers["/pause"] = OK
        world.write("Voron", sender=70)
        await hear()
        world.press(world.last, "Pause", sender=70)
        await hear()
        world.write(look, sender=70)
        await hear()
        assert "Paused" in world.last.text

    async def test_a_cancelled_print_offers_nothing_more(
        self, world: TelegramWorld, chat: TelegramChat, printstash: Api, hear: Hear
    ) -> None:
        printstash.answers["/cancel"] = OK
        await _open(world, hear)
        for label in ("Cancel print", "Yes, cancel it"):
            world.press(world.last, label, sender=70)
            await hear()
        world.write("/status", sender=70)
        await hear()
        assert "Cancelled" in world.last.text
        assert not {"Pause", "Cancel print"} & set(world.last.labels)

    async def test_a_printer_that_never_does_it_is_shown_as_it_is(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        conversation: Conversation,
        printstash: Api,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        printstash.answers["/pause"] = OK
        await _open(world, hear)
        world.press(world.last, "Pause", sender=70)
        await hear()
        for _ in range(4):
            wait(10)
            await conversation.cards.keep_up()
        assert "Pause" in world.last.labels

    async def test_what_the_printer_does_later_is_shown(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        printer: Printer,
        conversation: Conversation,
        printstash: Api,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        printstash.answers["/pause"] = OK
        await _open(world, hear)
        world.press(world.last, "Pause", sender=70)
        await hear()
        for status in (PrinterStatus.PAUSED, PrinterStatus.PRINTING):
            printer.status = status
            db_session.commit()
            world.write("/status", sender=70)
            await hear()
        assert "Pause" in world.last.labels

    async def test_the_list_takes_the_place_of_the_photo(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        ana: User,
        conversation: Conversation,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        prusa = build_printer(db_session, name="Prusa")
        grant_printer_role(db_session, ana, prusa, PrinterRole.VIEW)
        await _open(world, hear)
        world.press(world.last, "Voron", sender=70)
        await hear()
        assert len(world.messages) == 1 and world.last.photo is not None
        world.press(world.last, "All printers", sender=70)
        await hear()
        assert len(world.messages) == 1
        assert world.last.labels == ["Voron", "Prusa"]
        assert "Updates by itself" in world.last.text


class TestOpenList:
    @pytest.fixture(autouse=True)
    def prusa(self, db_session: Session, ana: User, printer: Printer) -> Printer:
        prusa = build_printer(db_session, name="Prusa")
        grant_printer_role(db_session, ana, prusa, PrinterRole.VIEW)
        return prusa

    async def test_follows_the_printers_with_the_same_buttons(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        conversation: Conversation,
        job: PrintJob,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        await _open(world, hear)
        listed, before = world.last, list(world.last.buttons)
        job.progress = 0.75
        db_session.commit()
        wait(LATER)
        await conversation.cards.keep_up()
        assert "75%" in listed.text and "Updates by itself" in listed.text
        assert listed.buttons == before and world.messages == [listed]
        assert len(db_session.exec(select(TelegramButton.token)).all()) == len(before)

    async def test_each_button_opens_the_printer_it_names_after_a_change(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        conversation: Conversation,
        prusa: Printer,
        printer: Printer,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        prusa.name = printer.name
        db_session.commit()
        await _open(world, hear)
        prusa.status = PrinterStatus.ERROR
        db_session.commit()
        wait(LATER)
        await conversation.cards.keep_up()
        first = db_session.get_one(
            TelegramButton, world.last.buttons[0]["callback_data"]
        )
        assert first.printer_id == prusa.id

    async def test_a_photo_that_is_still_the_last_is_not_sent_again(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        ana: User,
        prusa: Printer,
        conversation: Conversation,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        build_printer_camera(db_session, prusa.id)
        grant_camera_role(db_session, ana, prusa)
        await _open(world, hear)
        voron, still = world.last.photos
        assert world.uploads == 2
        wait(LATER)
        await conversation.cards.keep_up()
        assert world.uploads == 3
        assert world.last.photos[1] == still and world.last.photos[0] != voron

    async def test_does_not_wait_for_a_slow_camera(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        conversation: Conversation,
        printstash: Api,
        hear: Hear,
        wait: Callable[[float], None],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        answer, photo = asyncio.Event(), printstash.answers.pop("/snapshot")
        monkeypatch.setattr(cards, "_FRAME_WITHIN_SECONDS", 0.05)
        real = conversation.cards._photograph

        async def slow(person: Person, printer_id: int) -> NotificationPhoto | None:
            await answer.wait()
            return await real(person, printer_id)

        monkeypatch.setattr(conversation.cards, "_photograph", slow)
        await _open(world, hear)
        assert world.last.photos == [] and "Voron" in world.last.labels
        assert isinstance(photo, httpx.Response)
        printstash.answers["/snapshot"] = photo
        answer.set()
        wait(10)
        await conversation.cards.keep_up()
        assert len(world.last.photos) == 1

    async def test_shows_only_the_cameras_the_person_may_see(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        prusa: Printer,
        hear: Hear,
    ) -> None:
        build_printer_camera(db_session, prusa.id)
        await _open(world, hear)
        assert len(world.last.photos) == 1

    async def test_ends_with_the_last_print(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        conversation: Conversation,
        printer: Printer,
        job: PrintJob,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        await _open(world, hear)
        printer.status, job.state = PrinterStatus.READY, PrintJobState.COMPLETED
        db_session.commit()
        for _ in range(2):
            wait(LATER)
            await conversation.cards.keep_up()
        assert "by itself" not in world.last.text and world.last.edits == 1

    async def test_says_when_it_stops_after_a_while(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        conversation: Conversation,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        await _open(world, hear)
        wait(cards.LIVE_FOR_SECONDS + 1)
        await conversation.cards.keep_up()
        assert "Press Printers to see it now." in world.last.text

    async def test_shows_nothing_more_once_access_ends(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        ana: User,
        conversation: Conversation,
        printstash: Api,
        hear: Hear,
        wait: Callable[[float], None],
    ) -> None:
        await _open(world, hear)
        ana.is_active = False
        db_session.commit()
        printstash.calls.clear()
        wait(LATER)
        await conversation.cards.keep_up()
        assert printstash.calls == [] and world.last.edits == 0
