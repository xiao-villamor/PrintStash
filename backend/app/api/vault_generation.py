"""ASGI request boundary for matching catalog rows and storage adapters."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.topology import try_lease
from app.modules.storage.storage_backend import generations
from app.modules.storage.storage_backend.runtime import StorageBackendNotBound
from app.runtime.maintenance import (
    begin_mutating_operation,
    end_mutating_operation,
    restore_in_progress,
)


async def _acquire[T](enter: Callable[[], T], release: Callable[[T], None]) -> T:
    """Never block the event loop on SQL or volume access.

    Cancellation cannot stop a running thread. Release its eventual result
    even if the request has already gone away.
    """
    admission = asyncio.create_task(asyncio.to_thread(enter))
    try:
        return await asyncio.shield(admission)
    except asyncio.CancelledError:

        def finish(task: asyncio.Task[T]) -> None:
            if not task.cancelled() and task.exception() is None:
                release(task.result())

        admission.add_done_callback(finish)
        raise


def _release_write(admitted: bool) -> None:
    if admitted:
        end_mutating_operation(foreground=True)


def _restores_vault(path: str) -> bool:
    match path.strip("/").split("/"):
        case ["api", "v1", "backups", _, "restore"]:
            return True
        case ["api", "v1", "snapshots", "exports", _, "restore"]:
            return True
        case _:
            return False


class VaultGenerationMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        refresh = (
            getattr(scope["app"].state, "refresh_vault", None)
            if "app" in scope and scope["type"] in {"http", "websocket"}
            else None
        )
        if refresh is None:
            await self._admit(scope, receive, send)
            return
        path = scope["path"].rstrip("/")
        # Keep a read lease through streaming. Database replacement and
        # storage activation may not run under a response on another host.
        exclusive = scope.get("method") == "POST" and (
            _restores_vault(path)
            or (
                path.startswith("/api/v1/storage/migrations/")
                and path.endswith(("/cutover", "/recover", "/cleanup"))
            )
            or path in ("/api/v1/setup", "/api/v1/setup/prepare-storage")
        )

        def prepare():
            handle = try_lease("generation", shared=not exclusive)
            if handle is not None:
                try:
                    refresh()
                except BaseException:
                    handle.close()
                    raise
            return handle

        lease = await _acquire(
            prepare, lambda handle: handle.close() if handle else None
        )
        if lease is None:
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1013})
            else:
                await JSONResponse(
                    {"detail": "vault_busy"},
                    status_code=503,
                    headers={"Retry-After": "5"},
                )(scope, receive, send)
            return
        with lease:

            async def accepted(message: Message) -> None:
                if message["type"] == "websocket.accept":
                    lease.close()
                await send(message)

            await self._admit(scope, receive, accepted)

    async def _admit(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "").rstrip("/")
        if path == "/api/v1/storage/migrations" or path.startswith(
            "/api/v1/storage/migrations/"
        ):
            if (
                await asyncio.to_thread(restore_in_progress)
                and scope.get("method") not in {"GET", "HEAD", "OPTIONS"}
                and not path.endswith("/recover")
            ):
                await JSONResponse(
                    {"detail": "restore_in_progress"},
                    status_code=503,
                    headers={"Retry-After": "5"},
                )(scope, receive, send)
                return
            await self.app(scope, receive, send)
            return
        is_restore = _restores_vault(path)
        is_recovery_login = path == "/api/v1/auth/login" and await asyncio.to_thread(
            restore_in_progress
        )
        if is_recovery_login:
            scope.setdefault("state", {})["restore_recovery_login"] = True
        mutating = (
            scope.get("method") not in {"GET", "HEAD", "OPTIONS"}
            and not is_restore
            and not is_recovery_login
        )
        if mutating and not await _acquire(
            lambda: begin_mutating_operation(foreground=True), _release_write
        ):
            await JSONResponse(
                {"detail": "restore_in_progress"},
                status_code=503,
                headers={"Retry-After": "5"},
            )(scope, receive, send)
            return
        try:
            await self._pinned_request(scope, receive, send)
        finally:
            if mutating:
                end_mutating_operation(foreground=True)

    async def _pinned_request(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            pinned = await _acquire(generations.pin, lambda handle: handle.close())
        except StorageBackendNotBound:
            await self.app(scope, receive, send)
            return
        with generations.use(pinned):

            async def planned_send(message: Message) -> None:
                if message["type"] == "http.response.start":
                    pinned.planned()
                await send(message)

            await self.app(scope, receive, planned_send)
