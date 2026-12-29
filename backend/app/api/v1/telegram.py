"""The Telegram bot, and the chats that people and groups link to it."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request, Response
from sqlmodel import Session

from app.core.security import require_auth, require_superuser, require_user
from app.db.models import User
from app.db.session import get_session
from app.modules.printing.expenses.money import INT64_MAX
from app.modules.telegram import links, setup
from app.schemas.telegram import (
    TelegramBotRead,
    TelegramBotState,
    TelegramBotWrite,
    TelegramLanguageWrite,
    TelegramLinkRead,
    TelegramPairingCreated,
    TelegramPairingRead,
    TelegramPairingWrite,
)

router = APIRouter(prefix="/telegram", tags=["telegram"])
Admin = Annotated[User, Depends(require_superuser)]
Person = Annotated[User, Depends(require_user)]
Database = Annotated[Session, Depends(get_session)]
Writes = [Depends(require_auth)]


@router.get("/bot")
def read_telegram_bot(session: Database, _admin: Admin) -> TelegramBotState:
    bot = links.read_bot(session)
    return TelegramBotState(
        bot=None if bot is None else TelegramBotRead.model_validate(bot)
    )


@router.put("/bot", dependencies=Writes)
async def save_telegram_bot(
    request: Request, session: Database, admin: Admin, payload: TelegramBotWrite
) -> TelegramBotState:
    """Ask Telegram who the token belongs to, then use that bot."""
    token = payload.token.get_secret_value().strip()
    identity = await setup.identify(token)
    bot = await asyncio.to_thread(
        links.save_bot, session, admin, token, identity, payload.locale
    )
    read = TelegramBotRead.model_validate(bot)
    request.app.state.telegram_reader.wake()
    return TelegramBotState(bot=read)


@router.delete("/bot", status_code=204, dependencies=Writes)
def remove_telegram_bot(request: Request, session: Database, _admin: Admin) -> Response:
    """Forget the bot and every chat linked to it."""
    links.remove_bot(session)
    request.app.state.telegram_reader.wake()
    return Response(status_code=204)


@router.get("/me")
def read_my_telegram(session: Database, user: Person) -> TelegramLinkRead:
    bot = links.read_bot(session)
    chat = links.chat_of_user(session, user)
    return TelegramLinkRead(
        bot_username=None if bot is None else bot.username,
        linked_at=None if chat is None else chat.linked_at,
    )


@router.delete("/me", status_code=204, dependencies=Writes)
def unlink_my_telegram(session: Database, user: Person) -> Response:
    links.unlink_user(session, user)
    return Response(status_code=204)


@router.put("/language", status_code=204, dependencies=Writes)
def choose_telegram_language(
    request: Request, session: Database, user: Person, payload: TelegramLanguageWrite
) -> Response:
    """Write to the caller in the language they now use PrintStash in.

    Groups follow the administrator who set the bot up. Without a bot or a linked
    chat, nothing changes.
    """
    links.speak(session, user, payload.locale)
    request.app.state.telegram_reader.wake()
    return Response(status_code=204)


@router.post("/pairings", status_code=201, dependencies=Writes)
def create_telegram_pairing(
    session: Database, user: Person, payload: TelegramPairingWrite
) -> TelegramPairingCreated:
    """A link that connects the caller's own chat or, for administrators, a group."""
    invitation = links.invite(session, user, payload.kind, payload.locale)
    return TelegramPairingCreated(
        id=invitation.pairing_id, url=invitation.url, expires_at=invitation.expires_at
    )


@router.get("/pairings/{pairing_id}")
def read_telegram_pairing(
    session: Database,
    user: Person,
    pairing_id: Annotated[int, Path(gt=0, le=INT64_MAX)],
) -> TelegramPairingRead:
    return TelegramPairingRead(state=links.pairing_state(session, user, pairing_id))
