"""Serve remote MCP at the configured address, following a change without a restart."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import anyio
from anyio.abc import TaskGroup, TaskStatus
from fastapi import FastAPI
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Match
from starlette.types import Receive, Scope, Send

from app.bootstrap.mcp import MCPSettings, build_remote_mcp
from app.core.config import settings
from app.modules.identity.mcp_oauth import CONSENT_PATH

MCP_PATHS = frozenset(
    {
        "/mcp",
        "/authorize",
        "/token",
        "/register",
        "/revoke",
        "/.well-known/oauth-authorization-server",
        "/.well-known/oauth-protected-resource/mcp",
    }
)


class _Endpoint:
    """One MCP server bound to one address, stopped once its last request ends."""

    def __init__(self, api: FastAPI, config: MCPSettings) -> None:
        self.config = config
        self.app = build_remote_mcp(api, config)
        self._active = 0
        self._retired = False
        self._stop = anyio.Event()

    async def run(self, *, task_status: TaskStatus[None]) -> None:
        async with self.app.router.lifespan_context(self.app):
            task_status.started()
            await self._stop.wait()

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        self._active += 1
        try:
            await self.app(scope, receive, send)
        finally:
            self._active -= 1
            self._stop_when_idle()

    def retire(self) -> None:
        self._retired = True
        self._stop_when_idle()

    def _stop_when_idle(self) -> None:
        if self._retired and self._active == 0:
            self._stop.set()


class RemoteMcpRoute(BaseRoute):
    """Claims the MCP and OAuth paths only while assistants are allowed in.

    The SDK binds an app to one resource URL and its session manager runs once,
    so a new address gets a new app. Any other path keeps the API's own answer.
    """

    def __init__(self, api: FastAPI) -> None:
        self._api = api
        self._endpoint: _Endpoint | None = None
        self._tasks: TaskGroup | None = None
        self._change = anyio.Lock()

    @asynccontextmanager
    async def run(self) -> AsyncIterator[None]:
        MCPSettings.load()
        async with anyio.create_task_group() as tasks:
            self._tasks = tasks
            self._change = anyio.Lock()
            try:
                await self._current()
                yield
            finally:
                self._tasks = None
                self._endpoint = None
                tasks.cancel_scope.cancel()

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        if (
            scope["type"] == "http"
            and settings.mcp_public_url
            and (
                scope["path"] in MCP_PATHS
                or scope["path"].startswith(f"{CONSENT_PATH}/")
            )
        ):
            return Match.FULL, {}
        return Match.NONE, {}

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        endpoint = await self._current()
        if endpoint is None:
            await JSONResponse({"detail": "Not Found"}, status_code=404)(
                scope, receive, send
            )
            return
        await endpoint.handle(scope, receive, send)

    async def _current(self) -> _Endpoint | None:
        if self._tasks is None:
            raise RuntimeError("remote MCP is served only while the app is running")
        async with self._change:
            config = MCPSettings.load()
            if config is None:
                return None
            if self._endpoint is None or self._endpoint.config != config:
                replacement = _Endpoint(self._api, config)
                await self._tasks.start(replacement.run)
                if self._endpoint is not None:
                    self._endpoint.retire()
                self._endpoint = replacement
            return self._endpoint
