"""The Bot API calls the bot makes. Its URLs hold the token, so none is logged."""

import asyncio
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import httpx

from app.core.http_client import HttpClientPool
from app.db.models import TelegramBotProblem
from app.modules.notifications import notification_renderers as renderers
from app.modules.notifications.bot_chats import Keyboard
from app.modules.notifications.notification_renderers import NotificationPhoto
from app.modules.telegram.rich import Page, code, kept_photos, photo_id

POLL_SECONDS = 25
CAPTION_LIMIT = 1024
_TIMEOUT = httpx.Timeout(15, connect=10)
_POLL_TIMEOUT = httpx.Timeout(POLL_SECONDS + 15, connect=10)
_pool = HttpClientPool(
    lambda: httpx.AsyncClient(
        limits=httpx.Limits(
            max_connections=20, max_keepalive_connections=10, keepalive_expiry=300
        )
    )
)
_TOKEN = re.compile(r"[0-9]{5,20}:[A-Za-z0-9_-]{30,64}")
_UNCHANGED = "message is not modified"
_HEARD = json.dumps(["message", "callback_query"])


_BROKEN = (httpx.NetworkError, httpx.RemoteProtocolError, httpx.ConnectTimeout)
_TRY_AGAIN_AFTER = (0.3, 1.0)
_LONGEST_WAIT_SECONDS = 30
_WAITS_ITS_TURN = frozenset(
    {
        "sendMessage",
        "sendRichMessage",
        "sendMediaGroup",
        "editMessageText",
        "editMessageCaption",
    }
)


def telegram_http() -> httpx.AsyncClient:
    """Connections kept open: a new one can cost seconds, a kept one does not."""
    return _pool.get()


async def close() -> None:
    await _pool.close()


class BotError(Exception):
    """A call Telegram refused, or that never got an answer."""

    def __init__(
        self,
        problem: TelegramBotProblem,
        *,
        status: int | None = None,
        description: str = "",
        retry_after: int | None = None,
        cause: str | None = None,
    ) -> None:
        super().__init__(f"{problem.value} status={status} cause={cause}")
        self.problem = problem
        self.status = status
        self.description = description
        self.retry_after = retry_after


def _silence(exc: Exception) -> BotError:
    """No answer. Only the kind of failure is kept, its text holds the URL."""
    return BotError(TelegramBotProblem.UNREACHABLE, cause=type(exc).__name__)


@dataclass(frozen=True)
class BotIdentity:
    telegram_id: int
    username: str


def is_token(value: str) -> bool:
    """Whether ``value`` has the shape BotFather gives. It becomes part of a URL."""
    return _TOKEN.fullmatch(value) is not None


def _refusal(status: int, answer: Mapping[str, object]) -> BotError:
    description = str(answer.get("description", ""))
    if status in {401, 404}:
        problem = TelegramBotProblem.UNAUTHORIZED
    elif status == 409 and "webhook" in description.casefold():
        problem = TelegramBotProblem.WEBHOOK
    elif status == 409:
        problem = TelegramBotProblem.ANOTHER_READER
    else:
        problem = TelegramBotProblem.UNREACHABLE
    parameters = answer.get("parameters")
    wait = parameters.get("retry_after") if isinstance(parameters, dict) else None
    return BotError(
        problem,
        status=status,
        description=description,
        retry_after=wait if isinstance(wait, int) else None,
    )


def _number(sent: object) -> int:
    if not isinstance(sent, dict) or not isinstance(sent.get("message_id"), int):
        raise BotError(TelegramBotProblem.UNREACHABLE)
    return sent["message_id"]


def _photos_of(sent: object) -> tuple[str, ...]:
    return kept_photos(sent.get("rich_message")) if isinstance(sent, dict) else ()


def _keys(menu: Keyboard) -> dict[str, object]:
    """Keys that stay under the chat. A press sends their words.

    Telegram never lets a message that brought keys be edited.
    """
    return {"keyboard": menu, "resize_keyboard": True, "is_persistent": True}


class BotClient:
    """Calls the Bot API. ``topic_id`` is the topic of a forum it writes in."""

    def __init__(self, token: str, topic_id: int | None = None) -> None:
        self._token = token
        self._topic_id = topic_id

    def within(self, topic_id: int) -> "BotClient":
        return BotClient(self._token, topic_id)

    async def _call(
        self,
        method: str,
        fields: Mapping[str, object] | None = None,
        *,
        photos: Mapping[str, NotificationPhoto] | None = None,
        timeout: httpx.Timeout = _TIMEOUT,
    ) -> object:
        """Call a method. A message waits once for as long as Telegram asks."""
        given = dict(fields or {})
        if self._topic_id is not None and method.startswith("send"):
            given["message_thread_id"] = self._topic_id
        try:
            return await self._ask(method, given, photos=photos, timeout=timeout)
        except BotError as exc:
            wait = exc.retry_after
            if method not in _WAITS_ITS_TURN or wait is None:
                raise
            if wait > _LONGEST_WAIT_SECONDS:
                raise
        await asyncio.sleep(wait)
        return await self._ask(method, given, photos=photos, timeout=timeout)

    async def _ask(
        self,
        method: str,
        fields: Mapping[str, object],
        *,
        photos: Mapping[str, NotificationPhoto] | None,
        timeout: httpx.Timeout,
    ) -> object:
        payload = {k: v for k, v in fields.items() if v is not None}
        for pause in _TRY_AGAIN_AFTER:
            try:
                response = await self._post(method, payload, photos, timeout)
                break
            except _BROKEN:
                await asyncio.sleep(pause)
            except httpx.HTTPError as exc:
                raise _silence(exc) from None
        else:
            try:
                response = await self._post(method, payload, photos, timeout)
            except httpx.HTTPError as exc:
                raise _silence(exc) from None
        try:
            answer = response.json()
        except ValueError as exc:
            raise _silence(exc) from None
        if not isinstance(answer, dict) or not answer.get("ok"):
            raise _refusal(
                response.status_code, answer if isinstance(answer, dict) else {}
            )
        return answer.get("result")

    async def _post(
        self,
        method: str,
        payload: Mapping[str, object],
        photos: Mapping[str, NotificationPhoto] | None,
        timeout: httpx.Timeout,
    ) -> httpx.Response:
        url = f"{renderers.TELEGRAM_API_BASE}/bot{self._token}/{method}"
        if photos is None:
            return await telegram_http().post(url, json=payload, timeout=timeout)
        return await telegram_http().post(
            url,
            data={
                key: value if isinstance(value, str) else json.dumps(value)
                for key, value in payload.items()
            },
            files={
                name: (photo.filename, photo.content, photo.content_type)
                for name, photo in photos.items()
            },
            timeout=timeout,
        )

    async def identity(self) -> BotIdentity:
        me = await self._call("getMe")
        if not isinstance(me, dict) or "username" not in me:
            raise BotError(TelegramBotProblem.UNREACHABLE)
        return BotIdentity(int(me["id"]), str(me["username"]))

    async def has_webhook(self) -> bool:
        info = await self._call("getWebhookInfo")
        return isinstance(info, dict) and bool(info.get("url"))

    async def updates(
        self, offset: int | None, *, wait: bool
    ) -> Sequence[dict[str, object]]:
        found = await self._call(
            "getUpdates",
            {
                "offset": offset,
                "timeout": POLL_SECONDS if wait else 0,
                "allowed_updates": _HEARD,
            },
            timeout=_POLL_TIMEOUT,
        )
        if not isinstance(found, list):
            raise BotError(TelegramBotProblem.UNREACHABLE)
        return found

    async def send(
        self,
        chat_id: int,
        text: str,
        keyboard: Keyboard,
        *,
        menu: Keyboard | None = None,
    ) -> int:
        """Send a message and return its number.

        ``menu`` are keys that stay under the chat, for a message without buttons of
        its own. A press sends their words.
        """
        markup: dict[str, object] | None = None
        if keyboard:
            markup = {"inline_keyboard": keyboard}
        elif menu:
            markup = _keys(menu)
        return _number(
            await self._call(
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": text,
                    "parse_mode": "HTML",
                    "link_preview_options": {"is_disabled": True},
                    "reply_markup": markup,
                },
            )
        )

    async def send_page(self, chat_id: int, page: Page) -> tuple[int, tuple[str, ...]]:
        """Send a page. Returns its number and the names Telegram gave its photos."""
        sent = await self._write_page(
            "sendRichMessage", {"chat_id": str(chat_id)}, page
        )
        return _number(sent), _photos_of(sent)

    async def edit_page(
        self, chat_id: int, message_id: int, page: Page
    ) -> tuple[str, ...] | None:
        """Write a page over another. ``None`` when it already reads so."""
        place = {"chat_id": str(chat_id), "message_id": str(message_id)}
        try:
            return _photos_of(await self._write_page("editMessageText", place, page))
        except BotError as exc:
            if _UNCHANGED not in exc.description:
                raise
            return None

    async def _write_page(
        self, method: str, fields: Mapping[str, object], page: Page
    ) -> object:
        named = {photo_id(n): photo for n, photo in enumerate(page.photos)}
        new = {
            name: photo for name, photo in named.items() if not isinstance(photo, str)
        }
        media = [
            {
                "id": name,
                "media": {
                    "type": "photo",
                    "media": photo if isinstance(photo, str) else f"attach://{name}",
                },
            }
            for name, photo in named.items()
        ]
        body = {"html": code(page), "media": media, "skip_entity_detection": True}
        return await self._call(
            method, {**fields, "rich_message": body}, photos=new or None
        )

    async def send_album(
        self, chat_id: int, photos: Sequence[tuple[NotificationPhoto, str]]
    ) -> list[int]:
        """Send two to ten photos together, each with its caption."""
        media = [
            {
                "type": "photo",
                "media": f"attach://photo{number}",
                "caption": caption,
                "parse_mode": "HTML",
            }
            for number, (_photo, caption) in enumerate(photos)
        ]
        sent = await self._call(
            "sendMediaGroup",
            {"chat_id": str(chat_id), "media": media},
            photos={f"photo{n}": photo for n, (photo, _) in enumerate(photos)},
        )
        return [_number(each) for each in sent] if isinstance(sent, list) else []

    async def delete(self, chat_id: int, message_id: int) -> None:
        await self._call(
            "deleteMessage", {"chat_id": chat_id, "message_id": message_id}
        )

    async def delete_all(self, chat_id: int, message_ids: Sequence[int]) -> None:
        """Take messages out of a chat. Those that are gone already do not matter."""
        await self._call(
            "deleteMessages", {"chat_id": chat_id, "message_ids": list(message_ids)}
        )

    async def taking_photo(self, chat_id: int) -> None:
        """Show under the chat's name that a photo is on its way."""
        await self._call(
            "sendChatAction", {"chat_id": chat_id, "action": "upload_photo"}
        )

    async def edit(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        keyboard: Keyboard,
        *,
        is_photo: bool,
    ) -> None:
        """Replace a message of the bot. One that already reads so stays."""
        try:
            await self._call(
                "editMessageCaption" if is_photo else "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "caption" if is_photo else "text": text,
                    "parse_mode": "HTML",
                    "reply_markup": {"inline_keyboard": keyboard},
                },
            )
        except BotError as exc:
            if _UNCHANGED not in exc.description:
                raise

    async def answer(self, press_id: str, text: str, *, alert: bool) -> None:
        await self._call(
            "answerCallbackQuery",
            {
                "callback_query_id": press_id,
                "text": text[:200] if text else None,
                "show_alert": alert,
            },
        )

    async def set_group_commands(
        self, language: str | None, commands: Sequence[tuple[str, str]]
    ) -> None:
        await self._call(
            "setMyCommands",
            {
                "commands": [
                    {"command": name, "description": says} for name, says in commands
                ],
                "language_code": language,
                "scope": {"type": "all_group_chats"},
            },
        )

    async def clear_commands(self, language: str | None) -> None:
        """Leave a private chat without Telegram's list, which has the keys instead."""
        await self._call("deleteMyCommands", {"language_code": language})
