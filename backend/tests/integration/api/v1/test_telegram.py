"""The Telegram settings: who may change them, and what they never tell."""

from collections.abc import Iterator

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.db.models import BotLocale, TelegramBot, TelegramChat
from app.modules.telegram import api as bot_api
from tests.factories import (
    build_telegram_bot,
    build_telegram_chat,
    build_user,
)
from tests.factories.identity import bearer
from tests.fakes.telegram_bot import TOKEN, USERNAME, TelegramWorld, build_bot_app

BASE = "/api/v1/telegram"
BOT = {"token": TOKEN, "locale": "es"}


class _Reader:
    def __init__(self) -> None:
        self.woken = 0

    def wake(self) -> None:
        self.woken += 1


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> TelegramWorld:
    world = TelegramWorld()
    transport = httpx.ASGITransport(app=build_bot_app(world))
    monkeypatch.setattr(
        bot_api, "telegram_http", lambda: httpx.AsyncClient(transport=transport)
    )
    return world


@pytest.fixture(autouse=True)
def reader(app: FastAPI) -> Iterator[_Reader]:
    app.state.telegram_reader = _Reader()
    yield app.state.telegram_reader
    del app.state.telegram_reader


@pytest.fixture
def person(db_session: Session) -> dict[str, str]:
    return bearer(build_user(db_session, "ana"))


class TestBot:
    def test_saving_one_wakes_the_reader(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        world: TelegramWorld,
        reader: _Reader,
    ) -> None:
        saved = client.put(f"{BASE}/bot", json=BOT, headers=auth_headers)
        assert saved.status_code == 200
        assert saved.json()["bot"]["username"] == USERNAME
        assert TOKEN not in saved.text
        assert TOKEN not in client.get(f"{BASE}/bot", headers=auth_headers).text
        assert reader.woken == 1

    def test_the_token_is_encrypted_at_rest(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        world: TelegramWorld,
        db_session: Session,
    ) -> None:
        client.put(f"{BASE}/bot", json=BOT, headers=auth_headers)
        stored = db_session.connection().exec_driver_sql(
            "SELECT access_token FROM telegram_bot"
        )
        assert TOKEN not in stored.scalar_one()

    @pytest.mark.parametrize(
        "token", ["", "nonsense", "123456789:short", f"{TOKEN}/../getMe", f"{TOKEN}?x"]
    )
    def test_a_token_that_is_not_one_never_reaches_telegram(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        world: TelegramWorld,
        monkeypatch: pytest.MonkeyPatch,
        token: str,
    ) -> None:
        def no_request() -> None:
            raise AssertionError("asked Telegram")

        monkeypatch.setattr(bot_api, "telegram_http", no_request)
        refused = client.put(
            f"{BASE}/bot", json={**BOT, "token": token}, headers=auth_headers
        )
        assert (refused.status_code, refused.json()["detail"]) == (
            422,
            "telegram_token_refused",
        )

    @pytest.mark.parametrize(
        ("prepare", "status", "code"),
        [
            (lambda w: setattr(w, "token", "other"), 422, "telegram_token_refused"),
            (lambda w: setattr(w, "webhook", "https://x"), 409, "telegram_bot_in_use"),
            (lambda w: w.refuse.update(getMe=(500, "x")), 502, "telegram_unreachable"),
        ],
        ids=["revoked", "webhook", "down"],
    )
    def test_a_bot_that_cannot_work_is_not_saved(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        world: TelegramWorld,
        db_session: Session,
        prepare,
        status: int,
        code: str,
    ) -> None:
        prepare(world)
        refused = client.put(f"{BASE}/bot", json=BOT, headers=auth_headers)
        assert (refused.status_code, refused.json()["detail"]) == (status, code)
        assert db_session.exec(select(TelegramBot)).all() == []

    def test_a_menu_telegram_refuses_does_not_lose_the_bot(
        self, client: TestClient, auth_headers: dict[str, str], world: TelegramWorld
    ) -> None:
        world.refuse["setMyCommands"] = (500, "x")
        saved = client.put(f"{BASE}/bot", json=BOT, headers=auth_headers)
        assert saved.status_code == 200

    def test_removing_it_wakes_the_reader(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        db_session: Session,
        reader: _Reader,
    ) -> None:
        build_telegram_bot(db_session)
        removed = client.delete(f"{BASE}/bot", headers=auth_headers)
        assert removed.status_code == 204 and reader.woken == 1
        state = client.get(f"{BASE}/bot", headers=auth_headers)
        assert state.json() == {"bot": None}

    @pytest.mark.parametrize("method", ["GET", "PUT", "DELETE"])
    def test_only_administrators_reach_it(
        self,
        client: TestClient,
        person: dict[str, str],
        method: str,
        world: TelegramWorld,
    ) -> None:
        body = BOT if method == "PUT" else None
        for headers, status in ((person, 403), ({}, 401)):
            answer = client.request(method, f"{BASE}/bot", json=body, headers=headers)
            assert answer.status_code == status


class TestMine:
    def test_a_person_links_their_own_chat(
        self, client: TestClient, db_session: Session
    ) -> None:
        build_telegram_bot(db_session)
        ana, ben = build_user(db_session, "ana"), build_user(db_session, "ben")
        mine = bearer(ana)
        assert client.get(f"{BASE}/me", headers=mine).json() == {
            "bot_username": USERNAME,
            "linked_at": None,
        }
        created = client.post(
            f"{BASE}/pairings", json={"kind": "person", "locale": "fr"}, headers=mine
        )
        path = f"{BASE}/pairings/{created.json()['id']}"
        assert created.status_code == 201
        assert client.get(path, headers=mine).json() == {"state": "waiting"}
        assert client.get(path, headers=bearer(ben)).json() == {"state": "expired"}

        build_telegram_chat(db_session, ana)
        kept = build_telegram_chat(db_session, ben)
        assert client.get(f"{BASE}/me", headers=mine).json()["linked_at"]
        assert client.delete(f"{BASE}/me", headers=mine).status_code == 204
        assert db_session.exec(select(TelegramChat.id)).all() == [kept.id]

    def test_a_group_is_for_administrators(
        self,
        client: TestClient,
        db_session: Session,
        person: dict[str, str],
        auth_headers: dict[str, str],
    ) -> None:
        build_telegram_bot(db_session)
        body = {"kind": "group", "locale": BotLocale.ENGLISH.value}
        refused = client.post(f"{BASE}/pairings", json=body, headers=person)
        assert refused.status_code == 403
        made = client.post(f"{BASE}/pairings", json=body, headers=auth_headers)
        assert "?startgroup=" in made.json()["url"]

    def test_a_person_learns_that_there_is_no_bot(
        self, client: TestClient, person: dict[str, str]
    ) -> None:
        assert client.get(f"{BASE}/me", headers=person).json()["bot_username"] is None
        body = {"kind": "person", "locale": "en"}
        refused = client.post(f"{BASE}/pairings", json=body, headers=person)
        assert refused.json()["detail"] == "telegram_bot_not_configured"

    def test_needs_an_account(self, client: TestClient) -> None:
        assert client.get(f"{BASE}/me").status_code == 401
