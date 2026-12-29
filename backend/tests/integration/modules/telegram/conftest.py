"""A Telegram in memory, and the shipped conversation talking to it."""

from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlmodel import Session

from app.bootstrap.telegram import ActingAs
from app.db.models import BotLocale, TelegramBot
from app.modules.telegram import api as bot_api
from app.modules.telegram.api import BotClient
from app.modules.telegram.cards import LiveCards
from app.modules.telegram.conversation import BotFacts, Conversation
from app.modules.telegram.links import Person
from app.modules.telegram.updates import Update
from tests.factories import build_telegram_bot
from tests.fakes.telegram_bot import (
    BOT_ID,
    TOKEN,
    USERNAME,
    TelegramWorld,
    build_bot_app,
)

Hear = Callable[..., Awaitable[None]]


@pytest.fixture(autouse=True)
def _use_threaded_db(threaded_hub_db: None) -> None:
    """The bot asks for several things at once, each on its own connection."""


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[TelegramWorld]:
    world = TelegramWorld()
    transport = httpx.ASGITransport(app=build_bot_app(world))
    monkeypatch.setattr(
        bot_api, "telegram_http", lambda: httpx.AsyncClient(transport=transport)
    )
    yield world


@pytest.fixture
def bot(db_session: Session) -> TelegramBot:
    return build_telegram_bot(db_session)


@dataclass
class Api:
    """The real API as one person, with chosen answers for chosen paths."""

    app: FastAPI
    calls: list[tuple[str, str, int]] = field(default_factory=list)
    answers: dict[str, httpx.Response | Exception] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._api = ActingAs(self.app)

    async def __call__(
        self,
        person: Person,
        method: str,
        path: str,
        *,
        json: object = None,
        params: Mapping[str, int | str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        self.calls.append((method, path, person.user_id))
        for ending, answer in self.answers.items():
            if path.endswith(ending):
                if isinstance(answer, Exception):
                    raise answer
                return answer
        return await self._api(
            person, method, path, json=json, params=params, headers=headers
        )

    async def settle(self, seconds: float) -> None:
        await self._api.settle(seconds)

    @property
    def writes(self) -> list[str]:
        return [path for method, path, _ in self.calls if method != "GET"]


@pytest_asyncio.fixture
async def printstash(app: FastAPI) -> AsyncIterator[Api]:
    api = Api(app)
    yield api
    await api.settle(10)


@pytest.fixture
def conversation(
    bot: TelegramBot, world: TelegramWorld, printstash: Api
) -> Conversation:
    return Conversation(
        BotClient(TOKEN),
        BotFacts(BOT_ID, USERNAME, BotLocale.ENGLISH),
        printstash,
        LiveCards(),
    )


@pytest.fixture
def hear(world: TelegramWorld, conversation: Conversation) -> Hear:
    """Let the bot answer everything people did in Telegram so far."""

    async def run(*, late: bool = False) -> None:
        for raw in await world.updates(None, 0):
            offset = int(str(raw["update_id"])) + 1
            await conversation.hear(Update.model_validate(raw), late=late)
            await world.updates(offset, 0)

    return run
