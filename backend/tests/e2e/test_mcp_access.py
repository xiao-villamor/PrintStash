"""Turning assistants on or off in Settings opens or closes MCP without a restart."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Iterator
from uuid import uuid4

import httpx
import pytest

from app.core.config import _overlay
from app.main import remote_mcp
from app.modules.identity.mcp_oauth import PrintStashOAuth
from tests.factories import build_user

_ACCESS = "/api/v1/config/mcp/access"
_DISCOVERY = "/.well-known/oauth-authorization-server"
_FIRST = "https://vault.example.test"
_SECOND = "https://new.example.test:8443"


@pytest.fixture(autouse=True)
def restored_overlay() -> Iterator[None]:
    previous = dict(_overlay)
    _overlay.pop("mcp_public_url", None)
    yield
    _overlay.clear()
    _overlay.update(previous)


async def _choose(api, headers, **choice) -> httpx.Response:
    current = await api.get(_ACCESS, headers=headers)
    return await api.put(
        _ACCESS, headers={**headers, "If-Match": current.headers["ETag"]}, json=choice
    )


async def _initialize(api, address: str) -> httpx.Response:
    return await api.post(
        "/mcp",
        headers={
            "Host": address.removeprefix("https://"),
            "Accept": "application/json, text/event-stream",
        },
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
    )


def _assistant_token(session) -> str:
    owner = build_user(session, "assistant-owner")
    token = PrintStashOAuth(f"{_FIRST}/mcp")._issue(
        session,
        owner,
        "test-client",
        ["printstash:read"],
        uuid4().hex,
        int(time.time()) + 600,
    )
    session.commit()
    return token.access_token


@pytest.mark.asyncio
class TestMcpAccessE2E:
    async def test_is_closed_until_an_administrator_turns_it_on(self, api):
        async with remote_mcp.run():
            assert (await api.get(_DISCOVERY)).status_code == 404
            assert (await _initialize(api, _FIRST)).status_code == 404

    async def test_turning_it_on_serves_sign_in_at_the_address(
        self, api, superuser_headers
    ):
        async with remote_mcp.run():
            saved = await _choose(api, superuser_headers, enabled=True, address=_FIRST)
            assert saved.status_code == 200, saved.text

            discovery = await api.get(_DISCOVERY)
            assert discovery.json()["issuer"].rstrip("/") == _FIRST
            refused = await _initialize(api, _FIRST)
            assert refused.status_code == 401
            assert "resource_metadata" in refused.headers["www-authenticate"]

    async def test_turning_it_off_closes_every_mcp_path(self, api, superuser_headers):
        async with remote_mcp.run():
            await _choose(api, superuser_headers, enabled=True, address=_FIRST)
            await _choose(api, superuser_headers, enabled=False)

            assert (await api.get(_DISCOVERY)).status_code == 404
            assert (await _initialize(api, _FIRST)).status_code == 404

    async def test_turning_it_on_again_serves_the_same_address(
        self, api, superuser_headers
    ):
        async with remote_mcp.run():
            await _choose(api, superuser_headers, enabled=True, address=_FIRST)
            await api.get(_DISCOVERY)
            await _choose(api, superuser_headers, enabled=False)
            await _choose(api, superuser_headers, enabled=True, address=_FIRST)

            assert (await _initialize(api, _FIRST)).status_code == 401

    async def test_a_new_address_replaces_the_old_one(self, api, superuser_headers):
        async with remote_mcp.run():
            await _choose(api, superuser_headers, enabled=True, address=_FIRST)
            await api.get(_DISCOVERY)
            await _choose(api, superuser_headers, enabled=True, address=_SECOND)

            discovery = await api.get(_DISCOVERY)
            assert discovery.json()["issuer"].rstrip("/") == _SECOND

    async def test_a_tool_request_in_progress_finishes_when_the_address_changes(
        self, api, superuser_headers, e2e_db
    ):
        async with remote_mcp.run():
            await _choose(api, superuser_headers, enabled=True, address=_FIRST)
            token = _assistant_token(e2e_db)
            reading, finish = asyncio.Event(), asyncio.Event()

            async def slow_body() -> AsyncIterator[bytes]:
                reading.set()
                await finish.wait()
                yield json.dumps(
                    {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
                ).encode()

            listing = asyncio.create_task(
                api.post(
                    "/mcp",
                    headers={
                        "Host": _FIRST.removeprefix("https://"),
                        "Origin": _FIRST,
                        "Accept": "application/json, text/event-stream",
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {token}",
                    },
                    content=slow_body(),
                )
            )
            await reading.wait()
            await _choose(api, superuser_headers, enabled=True, address=_SECOND)
            await api.get(_DISCOVERY)
            finish.set()

            answered = await listing
            assert answered.status_code == 200, answered.text
            assert answered.json()["result"]["tools"]

    async def test_the_api_keeps_its_own_answers_while_it_is_on(
        self, api, superuser_headers
    ):
        async with remote_mcp.run():
            await _choose(api, superuser_headers, enabled=True, address=_FIRST)

            assert (await api.delete("/api/v1/health")).status_code == 405
            assert (await api.get("/api/v1/not-a-route")).json() == {
                "detail": "Not Found"
            }
