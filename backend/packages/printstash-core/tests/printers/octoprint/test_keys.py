"""Collecting a key from OctoPrint without trusting what answers.

The exchanges run over real sockets against the emulator. Hostile answers come from a
server that returns exactly what each test gives it.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request, Response

from printstash_core.printers.octoprint import OctoPrintError
from printstash_core.printers.octoprint_keys import (
    KeyGranted,
    KeyWithheld,
    collect_key,
    grants_keys,
    request_key,
)
from printstash_core_testkit import mock_octoprint
from printstash_core_testkit.server import start_server

TOKEN = "0123456789abcdef"


@pytest.fixture
def octoprint() -> Iterator[str]:
    server = start_server(mock_octoprint.create_app(api_key="other")[0])
    yield server.base_url
    server.stop()


@pytest.fixture
def answering() -> Iterator:
    """Serve one fixed answer to every request and record the requests."""
    servers = []

    def serve(**answer: Any) -> tuple[str, list[Request]]:
        seen: list[Request] = []
        app = FastAPI()

        @app.api_route("/{path:path}", methods=["GET", "POST"])
        async def fixed(request: Request) -> Response:
            seen.append(request)
            return Response(**answer)

        servers.append(start_server(app))
        return servers[-1].base_url, seen

    yield serve
    for server in servers:
        server.stop()


def decide(base_url: str, decision: str) -> None:
    httpx.post(f"{base_url}/emulator/keys/{decision}").raise_for_status()


class TestKeyRequest:
    @pytest.mark.asyncio
    async def test_collects_the_key_once_allowed(self, octoprint, caplog):
        caplog.set_level(logging.INFO)
        token = await request_key(octoprint, "PrintStash")
        assert await collect_key(octoprint, token) is KeyWithheld.PENDING

        decide(octoprint, "allow")
        granted = await collect_key(octoprint, token)

        assert isinstance(granted, KeyGranted)
        accepted = httpx.get(
            f"{octoprint}/api/version", headers={"X-Api-Key": granted.api_key}
        )
        assert accepted.status_code == 200
        logged = " ".join(
            record.getMessage()
            for record in caplog.records
            if not record.name.startswith("uvicorn")
        )
        assert granted.api_key not in logged + repr(granted)
        assert token not in logged

    @pytest.mark.asyncio
    @pytest.mark.parametrize("decision", ["deny", "expire"])
    async def test_ends_when_the_request_is_gone(self, octoprint, decision):
        token = await request_key(octoprint, "PrintStash")

        decide(octoprint, decision)

        assert await collect_key(octoprint, token) is KeyWithheld.CLOSED

    @pytest.mark.asyncio
    async def test_keeps_the_base_path(self, answering):
        base_url, seen = answering(status_code=204)

        assert await grants_keys(f"{base_url}/octo/")

        assert [request.url.path for request in seen] == ["/octo/plugin/appkeys/probe"]


class TestSupport:
    @pytest.mark.asyncio
    async def test_recognises_the_plugin(self, octoprint):
        assert await grants_keys(octoprint)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [200, 302, 401, 404, 500])
    async def test_recognises_its_absence(self, answering, status):
        base_url, _ = answering(status_code=status)

        assert not await grants_keys(base_url)

    @pytest.mark.asyncio
    async def test_survives_an_address_where_nothing_listens(self):
        assert not await grants_keys("http://127.0.0.1:1")


class TestHostileAnswers:
    @pytest.mark.asyncio
    async def test_does_not_follow_a_redirect(self, answering):
        target, reached = answering(status_code=200, content=b'{"api_key": "stolen00"}')
        base_url, _ = answering(status_code=302, headers={"Location": target})

        with pytest.raises(OctoPrintError):
            await collect_key(base_url, TOKEN)

        assert reached == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "content",
        [
            pytest.param(b"<html>", id="not json"),
            pytest.param(b"{}", id="no key"),
            pytest.param(b'{"api_key": 12345678}', id="not text"),
            pytest.param(b'{"api_key": "abcd\\r\\nX-Evil: 1"}', id="header injection"),
            pytest.param(b'{"api_key": "%s"}' % (b"a" * 300), id="too long"),
            pytest.param(b" " * 20_000 + b'{"api_key": "abcdefgh"}', id="oversized"),
        ],
    )
    async def test_refuses_a_key_that_is_not_one(self, answering, content):
        base_url, _ = answering(status_code=200, content=content)

        with pytest.raises(OctoPrintError) as raised:
            await collect_key(base_url, TOKEN)

        assert raised.value.code == "provider_invalid_response"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("token", ["../../api/users", "a?b=12345", ""])
    async def test_never_asks_with_a_token_that_leaves_the_path(self, answering, token):
        base_url, seen = answering(status_code=200)

        with pytest.raises(OctoPrintError):
            await collect_key(base_url, token)

        assert seen == []

    @pytest.mark.asyncio
    async def test_refuses_a_request_that_was_not_created(self, answering):
        base_url, _ = answering(
            status_code=200, content=b'{"app_token": "%s"}' % TOKEN.encode()
        )

        with pytest.raises(OctoPrintError) as refused:
            await request_key(base_url, "PrintStash")

        assert refused.value.code == "provider_invalid_response"
