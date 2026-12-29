"""Asking OctoPrint for a key, against the emulator over a real socket."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from datetime import timedelta

import httpx
import pytest
from fastapi import FastAPI
from printstash_core_testkit import mock_octoprint
from sqlmodel import Session, select
from starlette.types import Message

from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.models import OctoPrintKeyRequest, User
from app.db.stored_ids import stored_id
from app.modules.printing import octoprint_keys
from app.modules.printing.octoprint_keys import KeyRequestState
from tests.factories import bearer, build_user
from tests.fakes.server import start_server

LONG_AGO = timedelta(seconds=30)


async def _stays(_seconds: float) -> bool:
    return False


async def _leaves(_seconds: float) -> bool:
    return True


@pytest.fixture
def octoprint() -> Iterator[str]:
    server = start_server(mock_octoprint.create_app(api_key="other")[0])
    yield server.base_url
    server.stop()


@pytest.fixture
def admin(db_session: Session) -> User:
    return build_user(db_session, "admin", superuser=True)


def decide(octoprint: str, decision: str) -> None:
    httpx.post(f"{octoprint}/emulator/keys/{decision}").raise_for_status()


def waiting_at(octoprint: str) -> list[str]:
    return httpx.get(f"{octoprint}/emulator/keys").json()


def stored(session: Session) -> list[OctoPrintKeyRequest]:
    session.expire_all()
    return list(session.exec(select(OctoPrintKeyRequest)).all())


class TestAsk:
    @pytest.mark.asyncio
    async def test_shows_the_request_in_octoprint(self, db_session, admin, octoprint):
        request_id = await octoprint_keys.ask(stored_id(admin), f"{octoprint}/")

        assert waiting_at(octoprint) == ["PrintStash"]
        (row,) = stored(db_session)
        assert (row.id, row.address) == (request_id, octoprint)

    @pytest.mark.asyncio
    async def test_replaces_the_request_the_administrator_had(
        self, db_session, admin, octoprint
    ):
        other = build_user(db_session, "other", superuser=True)
        await octoprint_keys.ask(stored_id(admin), octoprint)
        kept = await octoprint_keys.ask(stored_id(other), octoprint)

        latest = await octoprint_keys.ask(stored_id(admin), octoprint)

        assert {row.id for row in stored(db_session)} == {kept, latest}

    @pytest.mark.asyncio
    async def test_reports_an_octoprint_without_the_feature(self, db_session, admin):
        server = start_server(mock_octoprint.create_app(application_keys=False)[0])
        try:
            with pytest.raises(OperationError) as refused:
                await octoprint_keys.ask(stored_id(admin), server.base_url)
        finally:
            server.stop()

        assert refused.value.code == "provider_invalid_response"
        assert stored(db_session) == []


class TestWait:
    @pytest.mark.asyncio
    async def test_keeps_the_key_once_allowed(
        self, db_session, admin, octoprint, caplog
    ):
        caplog.set_level(logging.INFO)
        request_id = await octoprint_keys.ask(stored_id(admin), octoprint)
        decide(octoprint, "allow")

        state = await octoprint_keys.wait(stored_id(admin), request_id, leaves=_stays)

        assert state is KeyRequestState.ALLOWED
        (row,) = stored(db_session)
        key = octoprint_keys.key_for(
            db_session, stored_id(admin), request_id, octoprint
        )
        accepted = httpx.get(f"{octoprint}/api/version", headers={"X-Api-Key": key})
        assert accepted.status_code == 200
        logged = [r.getMessage() for r in caplog.records if "uvicorn" not in r.name]
        assert not any(secret in repr((logged, row)) for secret in (key, row.app_token))

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("decision", "silence", "state"),
        [
            pytest.param("deny", timedelta(0), KeyRequestState.REFUSED, id="denied"),
            pytest.param("expire", LONG_AGO, KeyRequestState.EXPIRED, id="forgotten"),
        ],
    )
    async def test_ends_when_octoprint_ends_it(
        self, db_session, admin, octoprint, decision, silence, state
    ):
        request_id = await octoprint_keys.ask(stored_id(admin), octoprint)
        (row,) = stored(db_session)
        row.answered_at = utcnow() - silence
        db_session.add(row)
        db_session.commit()
        decide(octoprint, decision)

        assert (
            await octoprint_keys.wait(stored_id(admin), request_id, leaves=_stays)
            is state
        )

        assert stored(db_session) == []

    @pytest.mark.asyncio
    async def test_ends_when_its_time_is_over(self, db_session, admin, octoprint):
        request_id = await octoprint_keys.ask(stored_id(admin), octoprint)
        (row,) = stored(db_session)
        row.expires_at = utcnow()
        db_session.add(row)
        db_session.commit()

        state = await octoprint_keys.wait(stored_id(admin), request_id, leaves=_stays)

        assert state is KeyRequestState.EXPIRED
        assert stored(db_session) == []

    @pytest.mark.asyncio
    async def test_stops_asking_when_nobody_waits(self, db_session, admin, octoprint):
        request_id = await octoprint_keys.ask(stored_id(admin), octoprint)

        state = await octoprint_keys.wait(stored_id(admin), request_id, leaves=_leaves)

        assert state is KeyRequestState.WAITING
        assert [row.id for row in stored(db_session)] == [request_id]

    @pytest.mark.asyncio
    async def test_keeps_waiting_through_an_answer_that_fails(
        self, db_session, admin, octoprint
    ):
        request_id = await octoprint_keys.ask(stored_id(admin), octoprint)
        (row,) = stored(db_session)
        row.address = "http://127.0.0.1:1"
        db_session.add(row)
        db_session.commit()

        state = await octoprint_keys.wait(stored_id(admin), request_id, leaves=_leaves)

        assert state is KeyRequestState.WAITING

    @pytest.mark.asyncio
    async def test_stops_asking_when_the_browser_closes(
        self, db_session, admin, octoprint, app: FastAPI
    ):
        request_id = await octoprint_keys.ask(stored_id(admin), octoprint)
        path = f"/api/v1/octoprint-key-requests/{request_id}/wait"
        closed = asyncio.Event()
        messages = iter([{"type": "http.request", "body": b"", "more_body": False}])

        async def receive() -> Message:
            if message := next(messages, None):
                return message
            await closed.wait()
            return {"type": "http.disconnect"}

        async def send(message: Message) -> None:
            pass

        scope = {
            "type": "http",
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [
                (name.lower().encode(), value.encode())
                for name, value in {"Host": "testserver", **bearer(admin)}.items()
            ],
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
        }
        waiting = asyncio.create_task(app(scope, receive, send))
        await asyncio.sleep(2.5)
        assert not waiting.done()

        closed.set()

        await asyncio.wait_for(waiting, timeout=0.8)
        assert [row.id for row in stored(db_session)] == [request_id]
