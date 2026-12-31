"""What Telegram answers, or does not, becomes one known problem of the bot.

A call that breaks before Telegram heard it is made again. One it may have heard is
not, because the message would arrive twice. The URL of a call holds the token, so no
error may repeat it.
"""

import json
from collections.abc import Callable

import httpx
import pytest

from app.db.models import TelegramBotProblem
from app.modules.telegram import api as bot_api
from app.modules.telegram.api import BotClient, BotError
from tests.fakes.telegram_bot import TOKEN

pytestmark = pytest.mark.asyncio

Answer = httpx.Response | Exception


class Wire:
    """Telegram's side of the connection, one scripted answer after another."""

    def __init__(self) -> None:
        self.answers: list[Answer] = []
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    @property
    def bodies(self) -> list[dict[str, object]]:
        return [json.loads(request.content) for request in self.requests]


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Wire:
    wire = Wire()
    monkeypatch.setattr(
        bot_api,
        "telegram_http",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(wire)),
    )
    monkeypatch.setattr(bot_api, "_TRY_AGAIN_AFTER", (0, 0))
    return wire


@pytest.fixture
def client() -> BotClient:
    return BotClient(TOKEN)


def _done(result: object) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": result})


def _refused(status: int, description: str = "", **parameters: int) -> httpx.Response:
    return httpx.Response(
        status,
        json={"ok": False, "description": description, "parameters": parameters},
    )


async def _problem(call: Callable) -> BotError:
    with pytest.raises(BotError) as refused:
        await call()
    return refused.value


class TestRefusal:
    @pytest.mark.parametrize(
        ("status", "description", "problem"),
        [
            pytest.param(
                401, "Unauthorized", TelegramBotProblem.UNAUTHORIZED, id="token"
            ),
            pytest.param(
                409,
                "Conflict: can't use getUpdates while webhook is active",
                TelegramBotProblem.WEBHOOK,
                id="webhook",
            ),
            pytest.param(
                409,
                "Conflict: terminated by other getUpdates request",
                TelegramBotProblem.ANOTHER_READER,
                id="another-reader",
            ),
            pytest.param(
                500, "Internal", TelegramBotProblem.UNREACHABLE, id="telegram-down"
            ),
        ],
    )
    async def test_says_what_is_wrong_with_the_bot(
        self,
        wire: Wire,
        client: BotClient,
        status: int,
        description: str,
        problem: TelegramBotProblem,
    ) -> None:
        wire.answers = [_refused(status, description)]

        assert (await _problem(client.identity)).problem is problem

    async def test_a_message_does_not_wait_longer_than_somebody_would(
        self, wire: Wire, client: BotClient
    ) -> None:
        wire.answers = [_refused(429, "Too Many Requests", retry_after=31)]

        error = await _problem(lambda: client.send(70, "Hello", []))

        assert (error.retry_after, len(wire.requests)) == (31, 1)

    @pytest.mark.parametrize(
        ("call", "result"),
        [
            pytest.param(lambda client: client.identity(), [], id="getMe"),
            pytest.param(
                lambda client: client.updates(None, wait=False), {}, id="getUpdates"
            ),
            pytest.param(
                lambda client: client.send(70, "Hello", []), True, id="sendMessage"
            ),
        ],
    )
    async def test_an_answer_of_another_shape_is_no_answer(
        self, wire: Wire, client: BotClient, call: Callable, result: object
    ) -> None:
        wire.answers = [_done(result)]

        error = await _problem(lambda: call(client))

        assert error.problem is TelegramBotProblem.UNREACHABLE

    async def test_a_page_instead_of_an_answer_is_no_answer(
        self, wire: Wire, client: BotClient
    ) -> None:
        wire.answers = [httpx.Response(502, text="<html>Bad gateway</html>")]

        error = await _problem(client.identity)

        assert error.problem is TelegramBotProblem.UNREACHABLE


class TestConnection:
    async def test_tries_again_until_telegram_hears_it(
        self, wire: Wire, client: BotClient
    ) -> None:
        wire.answers = [
            httpx.ConnectError("refused"),
            httpx.ConnectTimeout("slow"),
            _done({"message_id": 9}),
        ]

        assert await client.send(70, "Hello", []) == 9

    @pytest.mark.parametrize(
        ("answers", "asked"),
        [
            pytest.param([httpx.ConnectError(TOKEN)] * 3, 3, id="never-connected"),
            pytest.param([httpx.ReadTimeout(TOKEN)], 1, id="maybe-heard"),
        ],
    )
    async def test_gives_up_without_naming_the_token(
        self, wire: Wire, client: BotClient, answers: list[Answer], asked: int
    ) -> None:
        wire.answers = list(answers)

        error = await _problem(lambda: client.send(70, "Hello", []))

        assert error.problem is TelegramBotProblem.UNREACHABLE
        assert len(wire.requests) == asked
        assert TOKEN not in str(error)


class TestEdit:
    @staticmethod
    async def _edit(client: BotClient) -> None:
        await client.edit(70, 9, "Hello", [], is_photo=False)

    async def test_a_message_that_already_reads_so_stays(
        self, wire: Wire, client: BotClient
    ) -> None:
        wire.answers = [_refused(400, "Bad Request: message is not modified")]

        await self._edit(client)

        assert wire.bodies[0]["message_id"] == 9

    async def test_a_message_that_is_gone_is_said(
        self, wire: Wire, client: BotClient
    ) -> None:
        wire.answers = [_refused(400, "Bad Request: message to edit not found")]

        error = await _problem(lambda: self._edit(client))

        assert error.description == "Bad Request: message to edit not found"


class TestWithin:
    async def test_writes_in_that_topic_of_the_forum(
        self, wire: Wire, client: BotClient
    ) -> None:
        wire.answers = [_done({"message_id": 9})]

        await client.within(5).send(-70, "Hello", [])

        assert wire.bodies[0]["message_thread_id"] == 5
