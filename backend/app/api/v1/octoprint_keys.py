"""Get an OctoPrint key by pressing Allow in OctoPrint, for whoever adds the printer."""

from __future__ import annotations

import asyncio
from functools import partial

from fastapi import APIRouter, Depends, Request, status
from printstash_core.printers.octoprint_keys import grants_keys
from sqlmodel import Session

from app.core.security import require_superuser
from app.db.models import User
from app.db.session import get_session
from app.db.stored_ids import stored_id
from app.modules.printing import octoprint_keys
from app.schemas.octoprint_keys import (
    OctoPrintKeyDecision,
    OctoPrintKeyRequestRead,
    OctoPrintKeySupport,
    OctoPrintKeyTarget,
)

router = APIRouter(
    prefix="/octoprint-key-requests",
    tags=["printers"],
    dependencies=[Depends(require_superuser)],
)


@router.post(
    "/support",
    response_model=OctoPrintKeySupport,
    summary="Check whether an OctoPrint can be asked for a key",
)
async def read_support(body: OctoPrintKeyTarget) -> OctoPrintKeySupport:
    return OctoPrintKeySupport(supported=await grants_keys(body.address))


@router.post(
    "",
    response_model=OctoPrintKeyRequestRead,
    status_code=status.HTTP_201_CREATED,
    summary="Ask OctoPrint for a key",
)
async def ask_for_key(
    body: OctoPrintKeyTarget, current_user: User = Depends(require_superuser)
) -> OctoPrintKeyRequestRead:
    request_id = await octoprint_keys.ask(stored_id(current_user), body.address)
    return OctoPrintKeyRequestRead(id=request_id)


async def _leaves(request: Request, seconds: float) -> bool:
    """Whether the browser closes the request within ``seconds``.

    ``Request.is_disconnected`` never sees it behind the application's middleware.
    """
    try:
        async with asyncio.timeout(seconds):
            while (await request.receive())["type"] != "http.disconnect":
                pass
    except TimeoutError:
        return False
    return True


@router.post(
    "/{request_id}/wait",
    response_model=OctoPrintKeyDecision,
    summary="Wait up to 20 seconds for the decision in OctoPrint",
)
async def wait_for_key(
    request_id: str,
    request: Request,
    current_user: User = Depends(require_superuser),
) -> OctoPrintKeyDecision:
    state = await octoprint_keys.wait(
        stored_id(current_user), request_id, leaves=partial(_leaves, request)
    )
    return OctoPrintKeyDecision(state=state)


@router.delete(
    "/{request_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Forget a key request",
)
def forget_key_request(
    request_id: str,
    current_user: User = Depends(require_superuser),
    session: Session = Depends(get_session),
) -> None:
    octoprint_keys.forget(session, stored_id(current_user), request_id)
    session.commit()
