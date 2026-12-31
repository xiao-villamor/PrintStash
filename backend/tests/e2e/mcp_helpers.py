"""Call Remote MCP tools over HTTP as a chosen user with chosen OAuth scopes."""

import time
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlmodel import Session

from app.bootstrap.mcp import MCPSettings, build_remote_mcp
from app.core.config import _overlay
from app.db.models import User
from app.main import app
from app.modules.identity.mcp_oauth import PrintStashOAuth

RESOURCE = "https://vault.example.test/mcp"
PROTOCOL = "2026-07-28"

ToolCall = Callable[..., Awaitable[dict[str, Any]]]


def mcp_caller(session: Session, monkeypatch: pytest.MonkeyPatch) -> ToolCall:
    """A function that connects, calls one tool, and returns its MCP result."""
    monkeypatch.setitem(_overlay, "mcp_public_url", RESOURCE)

    async def execute(
        tool: str, *, user: User, scopes: tuple[str, ...], **arguments: Any
    ) -> dict[str, Any]:
        token = (
            PrintStashOAuth(RESOURCE)
            ._issue(
                session,
                user,
                "test-client",
                [f"printstash:{scope}" for scope in scopes],
                uuid4().hex,
                int(time.time()) + 600,
            )
            .access_token
        )
        session.commit()
        mcp = build_remote_mcp(app, MCPSettings(RESOURCE))
        async with (
            mcp.router.lifespan_context(mcp),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=mcp),
                base_url=RESOURCE.removesuffix("/mcp"),
            ) as client,
        ):
            reply = await client.post(
                "/mcp",
                headers={
                    "Accept": "application/json, text/event-stream",
                    "MCP-Protocol-Version": PROTOCOL,
                    "MCP-Method": "tools/call",
                    "MCP-Name": tool,
                    "Authorization": f"Bearer {token}",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": tool,
                        "arguments": arguments,
                        "_meta": {
                            "io.modelcontextprotocol/protocolVersion": PROTOCOL,
                            "io.modelcontextprotocol/clientCapabilities": {},
                            "io.modelcontextprotocol/clientInfo": {
                                "name": "tests",
                                "version": "1",
                            },
                        },
                    },
                },
            )
        assert reply.status_code == 200, reply.text
        return reply.json()["result"]

    return execute
