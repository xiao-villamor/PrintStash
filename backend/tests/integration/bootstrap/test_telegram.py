"""The bot asks PrintStash as a person, and never cuts a question short."""

import asyncio

import pytest
from fastapi import FastAPI

from app.bootstrap.telegram import ActingAs
from app.db.models import BotLocale
from app.modules.telegram.links import Person

ANA = Person(
    user_id=1,
    username="ana",
    is_superuser=False,
    auth_version=0,
    locale=BotLocale.ENGLISH,
)


@pytest.mark.asyncio
class TestActingAs:
    async def test_a_request_nobody_waits_for_runs_to_its_end(self) -> None:
        api, began, may_end = FastAPI(), asyncio.Event(), asyncio.Event()
        ended: list[str] = []

        @api.get("/api/v1/slow")
        async def slow() -> None:
            began.set()
            await may_end.wait()
            ended.append("slow")

        ask = ActingAs(api)
        waiting = asyncio.create_task(ask(ANA, "GET", "slow"))
        await began.wait()
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert ended == []

        may_end.set()
        await ask.settle(5)
        assert ended == ["slow"]
