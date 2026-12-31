"""One reader hears everything once, in order, and says when it hears nothing."""

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlmodel import Session

from app.core import topology
from app.db.models import (
    PrinterRole,
    PrinterStatus,
    TelegramBot,
    TelegramBotProblem,
    TelegramChat,
    User,
)
from app.modules.telegram import links
from app.modules.telegram import reader as reader_module
from app.modules.telegram.api import BotClient, BotError
from app.modules.telegram.cards import Cards
from app.modules.telegram.reader import BotReader
from tests.factories import (
    build_printer,
    build_telegram_bot,
    build_telegram_chat,
    build_user,
    grant_printer_role,
)
from tests.fakes.telegram_bot import TelegramWorld
from tests.integration.modules.telegram.conftest import Api

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(reader_module, "LOOK_AGAIN_SECONDS", 0.05)
    monkeypatch.setattr(reader_module, "_LONGEST_WAIT_SECONDS", 0.05)
    monkeypatch.setattr("app.modules.telegram.api.POLL_SECONDS", 0.2)
    yield


@pytest.fixture
def chat(db_session: Session, bot: TelegramBot) -> TelegramChat:
    ana: User = build_user(db_session, "ana")
    return build_telegram_chat(db_session, ana, chat_id=70)


@pytest_asyncio.fixture
async def reader(printstash: Api) -> AsyncIterator[BotReader]:
    reader = BotReader(printstash)
    yield reader
    await reader.stop()


async def until(look: Callable[[], object]) -> None:
    for _ in range(300):
        if look():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the reader never got there")


class TestHearing:
    async def test_tells_telegram_what_it_heard(
        self, world: TelegramWorld, chat: TelegramChat, reader: BotReader
    ) -> None:
        reader.start()
        await until(lambda: len(world.polls) > 1)
        world.write("/help", sender=70)
        await until(lambda: world.messages)
        await reader.stop()
        assert world.unread == 0

    async def test_what_waited_while_it_was_away_is_late(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        reader: BotReader,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        heard: list[bool] = []

        async def hear(_self: object, _update: object, *, late: bool) -> None:
            heard.append(late)

        monkeypatch.setattr(reader_module.Conversation, "hear", hear)
        world.write("/help", sender=70)
        reader.start()
        await until(lambda: len(heard) == 1 and len(world.polls) > 2)
        world.write("/help", sender=70)
        await until(lambda: len(heard) == 2)
        assert heard == [True, False]

    async def test_a_message_it_cannot_answer_does_not_stop_it(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        reader: BotReader,
        printstash: Api,
    ) -> None:
        printstash.answers["fleet/summary"] = RuntimeError("broken")
        world.write("/status", sender=70)
        world.write("/help", sender=70)
        reader.start()
        await until(lambda: world.messages)
        assert "Camera" in world.last.text

    async def test_a_broken_connection_does_not_lose_an_answer(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        reader: BotReader,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        post, broken = httpx.AsyncClient.post, []

        async def once(self: httpx.AsyncClient, url: str, **sent: object):
            if url.endswith("/sendMessage") and not broken:
                broken.append(url)
                raise httpx.RemoteProtocolError("gone")
            return await post(self, url, **sent)

        monkeypatch.setattr(httpx.AsyncClient, "post", once)
        world.write("/help", sender=70)
        reader.start()
        await until(lambda: world.messages)
        assert broken and "Queue" in world.last.text

    async def test_a_card_left_open_says_goodbye(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        reader: BotReader,
    ) -> None:
        printer = build_printer(db_session, status=PrinterStatus.PRINTING)
        ana = db_session.get_one(User, chat.user_id)
        grant_printer_role(db_session, ana, printer, PrinterRole.VIEW)
        world.write("/status", sender=70)
        reader.start()
        await until(lambda: world.messages)
        await reader.stop()
        assert "No longer updates by itself" in world.last.text

    async def test_an_update_of_an_unknown_shape_does_not_stop_it(
        self, world: TelegramWorld, chat: TelegramChat, reader: BotReader
    ) -> None:
        world._arrive(message={"something": "new"})
        world.write("/help", sender=70)
        reader.start()
        await until(lambda: world.messages)
        assert "Queue" in world.last.text

    async def test_a_bad_turn_does_not_end_it(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        reader: BotReader,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        read, failed = reader_module._read_bot, []

        def once():
            if not failed:
                failed.append(True)
                raise RuntimeError("database is locked")
            return read()

        monkeypatch.setattr(reader_module, "_read_bot", once)
        world.write("/help", sender=70)
        reader.start()
        await until(lambda: world.messages)
        assert failed

    async def test_a_card_that_fails_does_not_stop_it(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        reader: BotReader,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        failed = []

        async def broken(_self: Cards) -> None:
            failed.append(True)
            raise RuntimeError("broken")

        monkeypatch.setattr(reader_module, "_CARDS_LOOK_SECONDS", 0.01)
        monkeypatch.setattr(Cards, "keep_up", broken)
        reader.start()
        await until(lambda: len(failed) > 1)
        world.write("/help", sender=70)
        await until(lambda: world.messages)

    async def test_keeps_a_second_connection_open(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        reader: BotReader,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        used = []

        async def identity(_self: BotClient) -> None:
            used.append(True)
            raise BotError(TelegramBotProblem.UNREACHABLE)

        monkeypatch.setattr(reader_module, "_KEEP_WARM_SECONDS", 0.01)
        monkeypatch.setattr(BotClient, "identity", identity)
        reader.start()
        await until(lambda: len(used) > 2)


class TestStop:
    async def test_does_not_wait_for_a_silent_telegram(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        reader: BotReader,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def silent(_self: Cards) -> None:
            await asyncio.sleep(60)

        monkeypatch.setattr(reader_module, "_FAREWELL_SECONDS", 0.01)
        monkeypatch.setattr(Cards, "rest", silent)
        world.write("/help", sender=70)
        reader.start()
        await until(lambda: world.messages)
        world.refuse["getUpdates"] = (500, "Internal Server Error")

        async with asyncio.timeout(5):
            await reader.stop()


class TestBot:
    async def test_offers_its_commands_in_each_language(
        self, world: TelegramWorld, bot: TelegramBot, reader: BotReader
    ) -> None:
        reader.start()
        await until(lambda: len(world.commands) == 6)
        assert world.commands["es"] == [
            "estado",
            "camara",
            "cola",
            "historial",
            "estadisticas",
            "ayuda",
        ]

    async def test_starts_when_told_of_a_bot(
        self,
        db_session: Session,
        world: TelegramWorld,
        reader: BotReader,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(reader_module, "LOOK_AGAIN_SECONDS", 60)
        reader.start()
        await asyncio.sleep(0.05)
        assert world.polls == []
        build_telegram_bot(db_session)
        reader.wake()
        await until(lambda: world.polls)

    async def test_a_change_after_the_server_stopped_is_harmless(
        self, printstash: Api
    ) -> None:
        reader = BotReader(printstash)

        async def served() -> None:
            reader.start()
            await reader.stop()

        await asyncio.to_thread(asyncio.run, served())

        reader.wake()

    async def test_a_removed_bot_is_no_longer_listened_to(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        reader: BotReader,
    ) -> None:
        reader.start()
        await until(lambda: world.polls)
        links.remove_bot(db_session)
        reader.wake()
        await asyncio.sleep(0.3)
        polls = len(world.polls)
        await asyncio.sleep(0.3)
        assert len(world.polls) == polls

    async def test_says_what_is_wrong_until_it_is_right_again(
        self,
        db_session: Session,
        world: TelegramWorld,
        bot: TelegramBot,
        reader: BotReader,
    ) -> None:
        def problem() -> TelegramBotProblem | None:
            db_session.expire_all()
            return db_session.get_one(TelegramBot, bot.id).problem

        world.refuse["getUpdates"] = (
            409,
            "Conflict: terminated by other getUpdates request",
        )
        reader.start()
        await until(lambda: problem() is TelegramBotProblem.ANOTHER_READER)
        world.refuse.clear()
        world.token = "another"
        await until(lambda: problem() is TelegramBotProblem.UNAUTHORIZED)
        world.token = bot.access_token
        await until(lambda: problem() is None)

    async def test_the_token_never_reaches_the_log(
        self,
        world: TelegramWorld,
        bot: TelegramBot,
        chat: TelegramChat,
        reader: BotReader,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level("DEBUG", logger="app")
        world.refuse["sendMessage"] = (403, "Forbidden: bot was blocked by the user")
        world.write("/help", sender=70)
        reader.start()
        await until(lambda: "telegram answer failed" in caplog.text)
        assert bot.access_token not in caplog.text


class TestOneReader:
    async def test_only_one_process_of_a_shared_vault_listens(
        self,
        world: TelegramWorld,
        bot: TelegramBot,
        printstash: Api,
        reader: BotReader,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(reader_module, "shared_runtime", lambda: True)
        held = topology.try_lease("telegram")
        assert held is not None
        reader.start()
        await asyncio.sleep(0.2)
        assert world.polls == []
        held.close()
        await until(lambda: world.polls)

    async def test_a_restore_silences_it(
        self,
        world: TelegramWorld,
        bot: TelegramBot,
        reader: BotReader,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(reader_module, "restore_in_progress", lambda: True)
        reader.start()
        await asyncio.sleep(0.2)
        assert world.polls == []
