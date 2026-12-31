"""Attach a photo to a rendered notification.

Each target carries an image differently, and some deployments carry none: a
self-hosted ntfy without an attachment cache refuses the request. The caller
keeps the original text request and sends it when the one built here fails.

WeCom has no message with both, so its picture follows the text on its own. Bark
and the Feishu and DingTalk robots take a picture only from a public address or
an app upload, which a self-hosted PrintStash does not have.
"""

import base64
import hashlib
import json
from dataclasses import dataclass, replace
from typing import Any, assert_never, cast

from .contracts import NotificationTarget, OutboundRequest

TELEGRAM_CAPTION_LIMIT = 1024
WECOM_IMAGE_BYTES = 2 * 1024 * 1024
_MESSAGE_TYPE = "content-type"


@dataclass(frozen=True)
class NotificationPhoto:
    content: bytes
    content_type: str
    filename: str


def _without_type(headers: dict[str, str]) -> dict[str, str]:
    return {
        name: value for name, value in headers.items() if name.lower() != _MESSAGE_TYPE
    }


def _discord(request: OutboundRequest, photo: NotificationPhoto) -> OutboundRequest:
    payload = cast("dict[str, Any]", request.json)
    first, *others = cast("list[dict[str, Any]]", payload["embeds"])
    pictured = {**first, "image": {"url": f"attachment://{photo.filename}"}}
    return replace(
        request,
        headers=_without_type(request.headers),
        json=None,
        form={
            "payload_json": json.dumps({**payload, "embeds": [pictured, *others]}),
        },
        files={"files[0]": (photo.filename, photo.content, photo.content_type)},
    )


def _telegram(
    request: OutboundRequest, photo: NotificationPhoto
) -> OutboundRequest | None:
    message = cast("dict[str, Any]", request.json)
    if len(message["text"]) > TELEGRAM_CAPTION_LIMIT:
        return None
    markup = message.get("reply_markup")
    return replace(
        request,
        url=request.url.removesuffix("/sendMessage") + "/sendPhoto",
        headers=_without_type(request.headers),
        json=None,
        form={
            "chat_id": message["chat_id"],
            "caption": message["text"],
            "parse_mode": message["parse_mode"],
            **({"reply_markup": json.dumps(markup)} if markup else {}),
        },
        files={"photo": (photo.filename, photo.content, photo.content_type)},
    )


def _header_message(text: str) -> str:
    r"""ntfy reads ``\n`` in a header as a line break and decodes RFC 2047 words."""
    escaped = text.replace("\n", "\\n").encode()
    return f"=?UTF-8?B?{base64.b64encode(escaped).decode('ascii')}?="


def _ntfy(request: OutboundRequest, photo: NotificationPhoto) -> OutboundRequest:
    return replace(
        request,
        headers={
            **_without_type(request.headers),
            "Content-Type": photo.content_type,
            "Filename": photo.filename,
            "Message": _header_message(cast("str", request.data)),
        },
        data=None,
        content=photo.content,
    )


def attach_photo(
    target: NotificationTarget, request: OutboundRequest, photo: NotificationPhoto
) -> OutboundRequest | None:
    """The same notification with its photo, or ``None`` when it cannot carry it."""
    match target:
        case NotificationTarget.DISCORD:
            return _discord(request, photo)
        case NotificationTarget.TELEGRAM:
            return _telegram(request, photo)
        case NotificationTarget.NTFY:
            return _ntfy(request, photo)
        case (
            NotificationTarget.WEBHOOK
            | NotificationTarget.BARK
            | NotificationTarget.WECOM
            | NotificationTarget.FEISHU
            | NotificationTarget.DINGTALK
        ):
            return None
        case _:
            assert_never(target)


def takes_photo(target: NotificationTarget) -> bool:
    """Whether a channel of this target can show, or describe, a photo."""
    return target not in {
        NotificationTarget.BARK,
        NotificationTarget.FEISHU,
        NotificationTarget.DINGTALK,
    }


def photo_message(
    target: NotificationTarget, request: OutboundRequest, photo: NotificationPhoto
) -> OutboundRequest | None:
    """A second message with only the photo, for a target that needs one."""
    if target is not NotificationTarget.WECOM or len(photo.content) > WECOM_IMAGE_BYTES:
        return None
    return replace(
        request,
        json={
            "msgtype": "image",
            "image": {
                "base64": base64.b64encode(photo.content).decode("ascii"),
                "md5": hashlib.md5(photo.content, usedforsecurity=False).hexdigest(),
            },
        },
    )


__all__ = [
    "TELEGRAM_CAPTION_LIMIT",
    "WECOM_IMAGE_BYTES",
    "NotificationPhoto",
    "attach_photo",
    "photo_message",
    "takes_photo",
]
