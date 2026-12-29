"""Listen to the bot, from the API process, for as long as it runs.

Telegram holds each question for updates open until something happens, so this is
a live connection like a printer's, not a Job. The reasoning is in
docs/adr/0037-telegram-bot.md.
"""

import asyncio
from dataclasses import dataclass
from typing import IO

import httpx
from pydantic import ValidationError

from app.core.logging import get_logger
from app.core.topology import shared_runtime, try_lease
from app.db.models import TelegramBotProblem
from app.db.session import get_session_factory
from app.modules.telegram import links, setup
from app.modules.telegram.api import BotClient, BotError, close
from app.modules.telegram.cards import LiveCards
from app.modules.telegram.conversation import BotFacts, Conversation
from app.modules.telegram.requests import AsPerson
from app.modules.telegram.updates import Update
from app.runtime.maintenance import restore_in_progress

logger = get_logger(__name__)

LOOK_AGAIN_SECONDS = 10.0
AWAY_AFTER_SECONDS = 60.0
AT_ONCE = 8
_LONGEST_WAIT_SECONDS = 60.0
_LAST_WORDS_SECONDS = 10.0
_FAREWELL_SECONDS = 4.0
_CARDS_LOOK_SECONDS = 2.0
_KEEP_WARM_SECONDS = 120.0


@dataclass(frozen=True)
class _Bot:
    token: str
    facts: BotFacts
    problem: TelegramBotProblem | None


def _read_bot() -> _Bot | None:
    if restore_in_progress():
        return None
    with get_session_factory().scoped_session() as session:
        row = links.read_bot(session)
        if row is None:
            return None
        return _Bot(
            row.access_token,
            BotFacts(row.telegram_id, row.username, row.locale),
            row.problem,
        )


def _report(bot_id: int, problem: TelegramBotProblem | None) -> None:
    if restore_in_progress():
        return
    with get_session_factory().scoped_session() as session:
        links.report(session, bot_id, problem)


def _pause_after(error: BotError) -> float:
    if error.retry_after is not None:
        return min(float(error.retry_after), _LONGEST_WAIT_SECONDS)
    if error.problem is TelegramBotProblem.UNREACHABLE:
        return LOOK_AGAIN_SECONDS
    return _LONGEST_WAIT_SECONDS


class BotReader:
    """Reads the updates of the configured bot, one reader for the installation."""

    def __init__(self, as_person: AsPerson) -> None:
        self._as_person = as_person
        self._changed = asyncio.Event()
        self._stopping = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None
        self._lease: IO[str] | None = None
        self._slots = asyncio.Semaphore(AT_ONCE)
        self._heard_at: float | None = None
        self._offset: int | None = None
        self._bot_id: int | None = None
        self._client: BotClient | None = None
        self._followed = LiveCards()
        self._conversation: Conversation | None = None

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._task = asyncio.create_task(self._run(), name="telegram-reader")

    def wake(self) -> None:
        """Look at the configuration now, from any thread: the bot changed."""
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._changed.set)

    async def stop(self) -> None:
        """Stop listening and let the actions already pressed end."""
        self._stopping = True
        self._loop = None
        self._changed.set()
        task, self._task = self._task, None
        if task is not None:
            try:
                await asyncio.wait_for(task, _LAST_WORDS_SECONDS)
            except TimeoutError:
                logger.warning("telegram reader stopped with answers unfinished")
            await self._as_person.settle(_LAST_WORDS_SECONDS)
        if self._lease is not None:
            self._lease.close()
            self._lease = None

    async def _run(self) -> None:
        async with asyncio.TaskGroup() as answers:
            aside = [
                answers.create_task(self._keep_cards()),
                answers.create_task(self._keep_warm()),
            ]
            while not self._stopping:
                try:
                    pause = await self._listen(answers)
                except Exception as exc:  # noqa: BLE001 — the reader outlives a bad turn
                    logger.error("telegram reader failed: %s", type(exc).__name__)
                    pause = LOOK_AGAIN_SECONDS
                if pause:
                    await self._rest(pause)
            for task in aside:
                task.cancel()
            await self._acknowledge()
            await self._rest_cards()
        await close()

    async def _keep_warm(self) -> None:
        """Use a second connection now and then, so that an answer finds it open."""
        while True:
            await asyncio.sleep(_KEEP_WARM_SECONDS)
            if self._client is not None and self._conversation is not None:
                try:
                    await self._client.identity()
                except BotError as exc:
                    logger.info("telegram connection not kept: %s", exc)

    async def _keep_cards(self) -> None:
        """Bring the cards people left open up to date, next to the listening."""
        while True:
            await asyncio.sleep(_CARDS_LOOK_SECONDS)
            if self._conversation is None or restore_in_progress():
                continue
            try:
                await self._conversation.cards.keep_up()
            except Exception:  # noqa: BLE001 — one bad card must not end the rest
                logger.exception("telegram cards could not be updated")

    async def _rest_cards(self) -> None:
        if self._conversation is None:
            return
        try:
            async with asyncio.timeout(_FAREWELL_SECONDS):
                await self._conversation.cards.rest()
        except TimeoutError:
            logger.info("telegram cards were left as they were")

    async def _acknowledge(self) -> None:
        """Tell Telegram what was heard, or it says it again to the next process."""
        if self._offset is None or self._client is None:
            return
        try:
            await self._client.updates(self._offset, wait=False)
        except BotError as exc:
            logger.info("telegram was not told what was heard: %s", exc.problem.value)

    async def _rest(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._changed.wait(), seconds)
        except TimeoutError:
            return

    def _is_the_reader(self) -> bool:
        """Only one process may ask Telegram for updates at a time."""
        if self._lease is None and shared_runtime():
            self._lease = try_lease("telegram")
            return self._lease is not None
        return True

    async def _listen(self, answers: asyncio.TaskGroup) -> float:
        """One question to Telegram. Returns how long to wait before the next."""
        self._changed.clear()
        bot = await asyncio.to_thread(_read_bot)
        if bot is None or not self._is_the_reader():
            self._heard_at = self._conversation = None
            self._followed.forget()
            return LOOK_AGAIN_SECONDS
        if bot.facts.telegram_id != self._bot_id:
            self._followed.forget()
            self._bot_id = bot.facts.telegram_id
            self._offset = self._heard_at = None
            answers.create_task(setup.introduce(bot.token))
        client = self._client = BotClient(bot.token)
        now = asyncio.get_running_loop().time()
        away = self._heard_at is None or now - self._heard_at > AWAY_AFTER_SECONDS
        try:
            found = await self._unless_changed(
                client.updates(self._offset, wait=not away)
            )
        except BotError as exc:
            if bot.problem is not exc.problem:
                await asyncio.to_thread(_report, bot.facts.telegram_id, exc.problem)
            return _pause_after(exc)
        if found is None:
            return 0
        if bot.problem is not None:
            await asyncio.to_thread(_report, bot.facts.telegram_id, None)
        if not away or not found:
            self._heard_at = asyncio.get_running_loop().time()
        conversation = self._conversation = Conversation(
            client, bot.facts, self._as_person, self._followed
        )
        for raw in found:
            update_id = raw.get("update_id")
            if not isinstance(update_id, int):
                continue
            self._offset = update_id + 1
            await self._slots.acquire()
            answers.create_task(self._answer(conversation, raw, late=away))
        return 0

    async def _unless_changed(self, question):
        """The answer, or ``None`` when the bot changed or the reader stops first."""
        asked = asyncio.ensure_future(question)
        changed = asyncio.ensure_future(self._changed.wait())
        try:
            await asyncio.wait({asked, changed}, return_when=asyncio.FIRST_COMPLETED)
            return asked.result() if asked.done() else None
        finally:
            for task in (asked, changed):
                task.cancel()
            await asyncio.gather(asked, changed, return_exceptions=True)

    async def _answer(
        self, conversation: Conversation, raw: dict[str, object], *, late: bool
    ) -> None:
        try:
            await conversation.hear(Update.model_validate(raw), late=late)
        except ValidationError:
            logger.info("telegram sent an update of an unknown shape")
        except BotError as exc:
            logger.warning("telegram answer failed: %s", exc)
        except httpx.HTTPError as exc:
            logger.warning("telegram answer failed: %s", type(exc).__name__)
        except Exception:  # noqa: BLE001 — one bad message must not end the reader
            logger.exception("telegram update could not be answered")
        finally:
            self._slots.release()
