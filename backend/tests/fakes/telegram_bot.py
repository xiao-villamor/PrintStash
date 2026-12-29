"""The Telegram Bot API and the people on the other side of it.

It enforces what the real one does to a message with buttons: at most 64 bytes of
callback data, HTML it can parse, a caption of at most 1024 characters, one
reader at a time, and an error for an edit that changes nothing. A rich message
has its photos and buttons among its text, and one that came with keys is never
edited. Written from the public documentation, never from a real conversation.
"""

import asyncio
import html
import json
import re
import time
from collections import deque
from dataclasses import dataclass, field
from html.parser import HTMLParser

from printstash_core_testkit.provider_targets import telegram_parse_error
from starlette.applications import Starlette
from starlette.datastructures import UploadFile
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

TOKEN = "123456789:not-a-real-telegram-bot-token-000000"
BOT_ID = 123456789
USERNAME = "workshop_test_bot"
_TAG = re.compile(r"<[^>]+>")
_INLINE = {"b", "i", "a", "code", "tg-time"}
_BLOCKS = {
    "h3",
    "p",
    "footer",
    "table",
    "tr",
    "td",
    "tg-collage",
    "tg-button-row",
    "tg-button",
}
_EMPTY = {"br", "img"}
_LONGEST_RICH = 32768


@dataclass
class Sent:
    """One message of the bot as its chat shows it now."""

    message_id: int
    chat_id: int
    text: str
    buttons: list[dict[str, str]] = field(default_factory=list)
    photo: bytes | None = None
    edits: int = 0
    menu: list[str] = field(default_factory=list)
    photos: list[str] = field(default_factory=list)
    is_rich: bool = False
    topic_id: int | None = None

    @property
    def labels(self) -> list[str]:
        return [button["text"] for button in self.buttons]

    @property
    def blue(self) -> list[str]:
        """The buttons that Telegram paints in its main colour."""
        return [each["text"] for each in self.buttons if each.get("style") == "primary"]

    @property
    def plain(self) -> str:
        return _TAG.sub("", self.text)


@dataclass
class Toast:
    text: str
    alert: bool


class TelegramWorld:
    """What the bot sent, and what people do. Safe to use from another thread."""

    def __init__(self) -> None:
        self.messages: list[Sent] = []
        self.toasts: list[Toast] = []
        self.commands: dict[str | None, list[str]] = {}
        self.actions: list[str] = []
        self.files: dict[str, bytes] = {}
        self.uploads = 0
        self.forgotten: list[str] = []
        self.token = TOKEN
        self.webhook = ""
        self.refuse: dict[str, tuple[int, str]] = {}
        self.retry_after: int | None = None
        self.polls: list[int | None] = []
        self._updates: deque[dict[str, object]] = deque()
        self._next = 1000
        self._heard = 0
        self._written: dict[int, str | None] = {}

    def number(self) -> int:
        self._next += 1
        return self._next

    @property
    def last(self) -> Sent:
        return self.messages[-1]

    @property
    def unread(self) -> int:
        return len(self._updates)

    def _arrive(self, **update: object) -> None:
        self._heard += 1
        self._updates.append({"update_id": self._heard, **update})

    def write(
        self,
        text: str | None,
        *,
        sender: int,
        chat: int | None = None,
        title: str | None = None,
        minutes_ago: float = 0,
        **extra: object,
    ) -> None:
        chat_id = sender if chat is None else chat
        kind = "private" if chat_id > 0 else "group"
        number = self.number()
        self._written[number] = text
        self._arrive(
            message={
                "message_id": number,
                "from": {"id": sender, "is_bot": False, "first_name": "Test"},
                "chat": {"id": chat_id, "type": kind, "title": title},
                "date": int(time.time() - minutes_ago * 60),
                "text": text,
                **extra,
            }
        )

    def press(self, sent: Sent, label: str, *, sender: int) -> None:
        button = next(each for each in sent.buttons if each["text"] == label)
        self.press_data(sent, button["callback_data"], sender=sender)

    def press_data(self, sent: Sent, data: str, *, sender: int) -> None:
        classic = sent.photo is not None and not sent.is_rich
        photo = [{"file_id": "p"}] if classic else None
        self._arrive(
            callback_query={
                "id": f"press-{self._heard + 1}",
                "from": {"id": sender, "is_bot": False, "first_name": "Test"},
                "message": {
                    "message_id": sent.message_id,
                    "chat": {
                        "id": sent.chat_id,
                        "type": "private" if sent.chat_id > 0 else "group",
                    },
                    "date": int(time.time()),
                    "photo": photo,
                    "rich_message": blocks_of(sent) if sent.is_rich else None,
                },
                "data": data,
            }
        )

    async def updates(self, offset: int | None, wait: float) -> list[dict[str, object]]:
        self.polls.append(offset)
        deadline = time.monotonic() + wait
        while True:
            while (
                offset is not None
                and self._updates
                and int(str(self._updates[0]["update_id"])) < offset
            ):
                self._updates.popleft()
            if self._updates or time.monotonic() >= deadline:
                return list(self._updates)
            await asyncio.sleep(0.01)

    def show(
        self,
        chat_id: int,
        text: str,
        buttons: list[dict[str, str]],
        photo: bytes | None,
    ) -> Sent:
        sent = Sent(self.number(), chat_id, text, buttons, photo)
        self.messages.append(sent)
        return sent

    def keep(self, photo: bytes) -> str:
        """A photo that was uploaded, by the name it has from now on."""
        self.uploads += 1
        name = f"file-{self.uploads}"
        self.files[name] = photo
        return name

    def forget(self, number: int) -> bool:
        """Take a message out of its chat, of the bot or of the person."""
        if number in self._written:
            self.forgotten.append(self._written.pop(number) or "")
            return True
        sent = next((m for m in self.messages if m.message_id == number), None)
        if sent is not None:
            self.messages.remove(sent)
        return sent is not None


def blocks_of(sent: Sent) -> dict[str, object]:
    """The photos of a rich message as Telegram tells them, small sizes first."""
    photos = [
        {"type": "photo", "photo": [{"file_id": f"{name}-small"}, {"file_id": name}]}
        for name in sent.photos
    ]
    text = {"type": "paragraph", "text": sent.plain}
    return {"blocks": [{"type": "collage", "blocks": photos}, text]}


class _Rich(HTMLParser):
    """The text, buttons and photos of a rich message, in the order of its HTML."""

    def __init__(self, code: str) -> None:
        super().__init__(convert_charrefs=False)
        self.text = ""
        self.buttons: list[dict[str, str]] = []
        self.images: list[str] = []
        self._open: list[str] = []
        self.feed(code)
        self.close()
        if self._open:
            raise _Refused(400, f"Bad Request: can't find end tag for {self._open[-1]}")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        if tag in _EMPTY:
            if tag == "br":
                self.text += "\n"
            else:
                self.images.append(given["src"].removeprefix("tg://photo?id="))
            return
        if tag not in _INLINE | _BLOCKS:
            raise _Refused(400, f'Bad Request: unsupported start tag "{tag}"')
        self._open.append(tag)
        if tag == "tg-button":
            button = {"text": "", "callback_data": given["data"]}
            if "style" in given:
                button["style"] = given["style"]
            self.buttons.append(button)
        elif tag in _INLINE:
            self.text += self.get_starttag_text() or ""

    def handle_endtag(self, tag: str) -> None:
        if tag in _EMPTY:
            return
        if not self._open or self._open.pop() != tag:
            raise _Refused(400, f'Bad Request: unexpected end tag "{tag}"')
        if tag in _INLINE:
            self.text += f"</{tag}>"
        elif tag in _BLOCKS:
            self.text = f"{self.text.rstrip()}{' ' if tag == 'td' else chr(10)}"

    def handle_data(self, data: str) -> None:
        if self._open[-1:] == ["tg-button"]:
            self.buttons[-1]["text"] += data
            if "td" not in self._open:
                return
        self.text += data

    def handle_entityref(self, name: str) -> None:
        self.handle_data(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.handle_data(f"&#{name};")


class _Refused(Exception):
    def __init__(self, status: int, description: str) -> None:
        super().__init__(description)
        self.status = status
        self.description = description


def _keyboard(body: dict[str, object]) -> list[dict[str, str]]:
    markup = body.get("reply_markup")
    if isinstance(markup, str):
        markup = json.loads(markup)
    if not isinstance(markup, dict) or "keyboard" in markup:
        return []
    return _checked([button for row in markup["inline_keyboard"] for button in row])


def _checked(buttons: list[dict[str, str]]) -> list[dict[str, str]]:
    for button in buttons:
        if not 1 <= len(button["callback_data"].encode()) <= 64:
            raise _Refused(400, "Bad Request: BUTTON_DATA_INVALID")
        if not button["text"]:
            raise _Refused(400, "Bad Request: button text must be non-empty")
    return buttons


def _menu(body: dict[str, object]) -> list[str]:
    markup = body.get("reply_markup")
    if not isinstance(markup, dict) or "keyboard" not in markup:
        return []
    return [key["text"] for row in markup["keyboard"] for key in row]


def _text(body: dict[str, object], key: str, limit: int) -> str:
    text = str(body.get(key) or "")
    if key == "text" and not text:
        raise _Refused(400, "Bad Request: message text is empty")
    if len(_TAG.sub("", text)) > limit:
        raise _Refused(400, "Bad Request: message is too long")
    mode = body.get("parse_mode")
    error = telegram_parse_error(text, mode if isinstance(mode, str) else None)
    if error:
        raise _Refused(400, error)
    return text


def _write_rich(
    world: TelegramWorld,
    sent: Sent,
    body: dict[str, object],
    files: dict[str, bytes],
) -> dict[str, object]:
    message = body["rich_message"]
    if isinstance(message, str):
        message = json.loads(message)
    assert isinstance(message, dict)
    rich = _Rich(message["html"])
    if len(_TAG.sub("", rich.text)) > _LONGEST_RICH:
        raise _Refused(400, "Bad Request: message is too long")
    if not rich.text and not rich.images:
        raise _Refused(400, "Bad Request: message text is empty")
    given = {each["id"]: each["media"]["media"] for each in message["media"]}
    if sorted(given) != sorted(rich.images):
        raise _Refused(400, "Bad Request: wrong photo identifier specified")
    for button in _checked(rich.buttons):
        button["text"] = html.unescape(button["text"])
    names = []
    for image in rich.images:
        media = given[image]
        if media.startswith("attach://"):
            names.append(world.keep(files[media.removeprefix("attach://")]))
        elif media in world.files:
            names.append(media)
        else:
            raise _Refused(400, "Bad Request: wrong file identifier specified")
    text = rich.text.strip()
    if (text, rich.buttons, names) == (sent.text, sent.buttons, sent.photos):
        raise _Refused(400, "Bad Request: message is not modified")
    sent.text, sent.buttons, sent.photos = text, rich.buttons, names
    sent.photo, sent.is_rich = world.files[names[0]] if names else None, True
    return {"message_id": sent.message_id, "rich_message": blocks_of(sent)}


def build_bot_app(world: TelegramWorld) -> Starlette:
    async def body_of(request: Request) -> tuple[dict[str, object], dict[str, bytes]]:
        if "multipart/form-data" not in request.headers.get("content-type", ""):
            return await request.json(), {}
        form = await request.form()
        files, body = {}, {}
        for name, value in form.items():
            if isinstance(value, UploadFile):
                files[name] = await value.read()
            else:
                body[name] = value
        return body, files

    def album(chat_id: int, body: dict[str, object], files: dict[str, bytes]):
        media = json.loads(str(body["media"]))
        if not 2 <= len(media) <= 10:
            raise _Refused(400, "Bad Request: wrong number of messages in album")
        shown = []
        for each in media:
            photo = files.get(each["media"].removeprefix("attach://"))
            if photo is None:
                raise _Refused(400, "Bad Request: wrong file identifier specified")
            sent = world.show(chat_id, _text(each, "caption", 1024), [], photo)
            shown.append({"message_id": sent.message_id})
        return shown

    async def answer(method: str, body: dict[str, object], files: dict[str, bytes]):
        photo = files.get("photo")
        if method == "getMe":
            return {"id": BOT_ID, "is_bot": True, "username": USERNAME}
        if method == "getWebhookInfo":
            return {"url": world.webhook}
        if method == "getUpdates":
            if world.webhook:
                raise _Refused(
                    409, "Conflict: can't use getUpdates while webhook is active"
                )
            offset = body.get("offset")
            return await world.updates(
                offset if isinstance(offset, int) else None,
                float(str(body.get("timeout", 0))),
            )
        if method == "setMyCommands":
            assert body["scope"] == {"type": "all_group_chats"}
            language = body.get("language_code")
            commands = body["commands"]
            assert isinstance(commands, list)
            world.commands[str(language) if language else None] = [
                each["command"] for each in commands
            ]
            return True
        if method == "deleteMyCommands":
            return True
        if method == "answerCallbackQuery":
            text = str(body.get("text") or "")
            if len(text) > 200:
                raise _Refused(400, "Bad Request: MESSAGE_TOO_LONG")
            world.toasts.append(Toast(text, bool(body.get("show_alert"))))
            return True
        chat_id = int(str(body["chat_id"]))
        if method == "sendMediaGroup":
            return album(chat_id, body, files)
        if method in {"sendMessage", "sendPhoto"}:
            key, limit = ("text", 4096) if photo is None else ("caption", 1024)
            text = _text(body, key, limit)
            sent = world.show(chat_id, text, _keyboard(body), photo)
            sent.menu = _menu(body)
            return {"message_id": sent.message_id}
        if method == "sendRichMessage":
            sent = Sent(0, chat_id, "")
            answer = _write_rich(world, sent, body, files)
            sent.message_id = world.number()
            topic = body.get("message_thread_id")
            sent.topic_id = None if topic is None else int(str(topic))
            world.messages.append(sent)
            return answer | {"message_id": sent.message_id}
        if method == "sendChatAction":
            world.actions.append(str(body["action"]))
            return True
        if method == "deleteMessages":
            numbers = body["message_ids"]
            assert isinstance(numbers, list) and 1 <= len(numbers) <= 100
            for each in numbers:
                world.forget(each)
            return True
        number = int(str(body["message_id"]))
        if method == "deleteMessage":
            if not world.forget(number):
                raise _Refused(400, "Bad Request: message to delete not found")
            return True
        sent = next((m for m in world.messages if m.message_id == number), None)
        if sent is None:
            raise _Refused(400, "Bad Request: message to edit not found")
        if sent.menu:
            raise _Refused(400, "Bad Request: message can't be edited")
        if "rich_message" in body:
            answer = _write_rich(world, sent, body, files)
            sent.edits += 1
            return answer
        if (sent.photo is not None) != (method == "editMessageCaption"):
            raise _Refused(400, "Bad Request: there is no text in the message to edit")
        key, limit = (
            ("caption", 1024) if method == "editMessageCaption" else ("text", 4096)
        )
        text, buttons = _text(body, key, limit), _keyboard(body)
        if text == sent.text and buttons == sent.buttons:
            raise _Refused(400, "Bad Request: message is not modified")
        sent.text, sent.buttons = text, buttons
        sent.edits += 1
        return True

    async def call(request: Request) -> JSONResponse:
        method = request.path_params["method"]
        try:
            if request.path_params["token"] != world.token:
                raise _Refused(401, "Unauthorized")
            if method in world.refuse:
                raise _Refused(*world.refuse[method])
            body, files = await body_of(request)
            result = await answer(method, body, files)
        except _Refused as exc:
            return JSONResponse(
                {
                    "ok": False,
                    "error_code": exc.status,
                    "description": exc.description,
                    "parameters": {"retry_after": world.retry_after},
                },
                status_code=exc.status,
            )
        return JSONResponse({"ok": True, "result": result})

    return Starlette(routes=[Route("/bot{token}/{method}", call, methods=["POST"])])
