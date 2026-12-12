"""Protect replica requests until their final database effect or WS upgrade."""

from contextlib import AsyncExitStack

from fastapi import APIRouter
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.runtime.maintenance import replica_admission

router = APIRouter()


@router.get("/health")
def readiness() -> dict[str, str]:
    """Admission has verified the database epoch and restore fence."""
    return {"status": "ok", "surface": "stateless"}


class ReplicaAdmission:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        async with AsyncExitStack() as stack:
            admitted = await stack.enter_async_context(
                replica_admission(scope["app"].state.replica_epoch)
            )
            if not admitted:
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1013})
                else:
                    await JSONResponse(
                        {"detail": "vault_unavailable"},
                        status_code=503,
                        headers={"Retry-After": "5"},
                    )(scope, receive, send)
                return

            async def accepted(message: Message) -> None:
                # The single-use ticket was consumed before accept. A socket
                # carrying notices must not pin a connection for its lifetime.
                if message["type"] == "websocket.accept":
                    await stack.aclose()
                await send(message)

            await self.app(scope, receive, accepted)
