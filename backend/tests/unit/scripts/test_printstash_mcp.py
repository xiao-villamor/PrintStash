"""Expired MCP sessions may replay reads, while streamed writes require a new call."""

import importlib.util
from types import ModuleType

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from tests.paths import REPO_ROOT


@pytest.fixture
def mcp_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "printstash_mcp", REPO_ROOT / "scripts" / "printstash_mcp.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def expired_session() -> httpx.MockTransport:
    issued_tokens = iter(("expired", "renewed"))

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auth/login":
            return httpx.Response(200, json={"access_token": next(issued_tokens)})
        if request.headers["Authorization"] == "Bearer expired":
            return httpx.Response(401)
        return httpx.Response(200, json={"accepted": True})

    return httpx.MockTransport(handle)


@pytest.mark.asyncio
class TestPrintStashClientRequest:
    async def test_read_retries_with_a_renewed_session(
        self, mcp_script, expired_session
    ):
        async with httpx.AsyncClient(
            base_url="http://fixture", transport=expired_session
        ) as http:
            connector = mcp_script.PrintStashClient(http, "owner", "fixture-key")
            response = await connector.request("GET", "models/page")

        assert response.json() == {"accepted": True}

    async def test_write_requires_a_new_call_after_session_renewal(
        self, mcp_script, expired_session
    ):
        async with httpx.AsyncClient(
            base_url="http://fixture", transport=expired_session
        ) as http:
            connector = mcp_script.PrintStashClient(http, "owner", "fixture-key")
            with pytest.raises(ToolError, match="Session renewed"):
                await connector.request("POST", "ingest/model")
