"""Messages that Telegram lays out itself: photos, a table, and buttons among them."""

import html
from collections.abc import Sequence
from dataclasses import dataclass, field

from app.modules.notifications.bot_chats import ChatMessage, Keyboard
from app.modules.notifications.notification_renderers import NotificationPhoto

Photo = NotificationPhoto | str
"""A new photo, or the name Telegram gave to one that it already has."""


@dataclass(frozen=True)
class Row:
    """A line of a table: a name, which a button makes a way in, and what it says."""

    name: str
    words: str
    figure: str = ""
    button: dict[str, str] | None = None


@dataclass(frozen=True)
class Page:
    """One message, in the order in which it is read.

    ``words`` is text with the marks of Telegram, one line to a row.
    """

    words: str = ""
    heading: str | None = None
    photos: Sequence[Photo] = ()
    rows: Sequence[Row] = ()
    keyboard: Keyboard = field(default_factory=list)
    note: str | None = None

    @classmethod
    def of(cls, message: ChatMessage, photos: Sequence[Photo] = ()) -> "Page":
        return cls(message.text, photos=photos, keyboard=message.keyboard)


def _button(button: dict[str, str]) -> str:
    style = f' style="{button["style"]}"' if "style" in button else ""
    return (
        f'<tg-button type="callback_data"{style} data="{button["callback_data"]}">'
        f"{html.escape(button['text'])}</tg-button>"
    )


def _row(row: Row) -> str:
    name = f"<b>{html.escape(row.name)}</b>"
    return (
        f'<tr><td valign="middle">{_button(row.button) if row.button else name}</td>'
        f'<td valign="middle">{row.words.replace(chr(10), "<br>")}</td>'
        f'<td align="right" valign="middle"><b>{html.escape(row.figure)}</b></td></tr>'
    )


def photo_id(number: int) -> str:
    return f"p{number}"


def code(page: Page) -> str:
    """The page in the HTML of Telegram's rich messages."""
    parts = []
    if page.heading is not None:
        parts.append(f"<h3>{html.escape(page.heading)}</h3>")
    images = [
        f'<img src="tg://photo?id={photo_id(number)}"/>'
        for number in range(len(page.photos))
    ]
    parts.append(
        f"<tg-collage>{''.join(images)}</tg-collage>"
        if len(images) > 1
        else "".join(images)
    )
    if page.words:
        parts += [
            f"<p>{paragraph.replace(chr(10), '<br>')}</p>"
            for paragraph in page.words.split("\n\n")
        ]
    if page.rows:
        parts.append(f"<table>{''.join(_row(row) for row in page.rows)}</table>")
    parts += [
        f"<tg-button-row>{''.join(_button(each) for each in row)}</tg-button-row>"
        for row in page.keyboard
    ]
    if page.note is not None:
        parts.append(f"<footer>{html.escape(page.note)}</footer>")
    return "".join(parts)


def kept_photos(message: object) -> tuple[str, ...]:
    """The photos of a rich message as Telegram names them, in their order."""
    if isinstance(message, list):
        return tuple(name for each in message for name in kept_photos(each))
    if not isinstance(message, dict):
        return ()
    sizes = message.get("photo")
    if message.get("type") == "photo" and isinstance(sizes, list) and sizes:
        return (sizes[-1]["file_id"],)
    return kept_photos(message.get("blocks"))
