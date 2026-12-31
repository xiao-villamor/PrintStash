"""Contract-enforcing fake endpoints for notification providers.

These are *not* dumb 200-returning sinks. Each one replicates enough of the real
provider's acceptance rules to fail the kind of bug that reached production:

- **Telegram** validates the message body against the declared ``parse_mode``
  exactly like the real Bot API: a ``Markdown`` message with an unbalanced ``_``
  / ``*`` (e.g. the filename ``benchy_v2.gcode``) is rejected with HTTP 400
  ``can't parse entities`` — the bug that silently broke real notifications.
- **ntfy** rejects ``Title`` header values that are not latin-1 encodable (the
  real server cannot transmit them), mirroring the failure that an emoji/accented
  printer name produced.
- **Discord** requires an ``embeds`` array or ``content``.
- **webhook** records the raw body + signature so the test can verify the HMAC.
- **Bark** wants the device key in the JSON body and answers with its own code.
- **WeCom, Feishu and DingTalk** answer HTTP 200 to a refused message and name the
  reason by number: a wrong or old signature, a missing keyword, a text or image
  over the limit. Written from their public documentation, never from a real reply.

A ``/flaky/{key}`` endpoint fails its first N calls then succeeds, to exercise
real retry over real HTTP.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from typing import Any, Optional

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from .recorder import Received, Recorder

ROBOT_SECRET = "SEC-not-a-real-robot-secret"
ROBOT_KEYWORD = "PrintStash"
WECOM_TEXT_BYTES = 2048
WECOM_IMAGE_BYTES = 2 * 1024 * 1024
SIGNATURE_LIFETIME_S = 3600

# Number of times the flaky endpoint fails before succeeding.
FLAKY_FAILURES = 2

_ALLOWED_HTML_TAGS = {
    "b",
    "/b",
    "i",
    "/i",
    "tg-time",
    "/tg-time",
    "u",
    "/u",
    "s",
    "/s",
    "code",
    "/code",
    "pre",
    "/pre",
    "a",
    "/a",
}
_HTML_TAG_RE = re.compile(r"<([^>]*)>")
_HTML_ENTITY_RE = re.compile(r"&(?:[a-zA-Z]+|#\d+);")


def _strip_escaped(text: str, specials: str) -> str:
    """Remove ``\\x`` escape pairs so only *active* markup chars remain."""
    out = []
    i = 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text) and text[i + 1] in specials:
            i += 2
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


def telegram_parse_error(text: str, parse_mode: Optional[str]) -> Optional[str]:
    """Return a Bot-API-style error string if ``text`` is invalid for ``parse_mode``.

    Faithful to the real failure modes we care about, not a full parser.
    """
    if not parse_mode:
        return None
    mode = parse_mode.lower()
    if mode == "markdown":
        # Legacy Markdown: entity delimiters must balance. No backslash escaping.
        for ch in ("_", "*", "`"):
            if text.count(ch) % 2 != 0:
                return "Bad Request: can't parse entities: can't find end of entity"
        return None
    if mode == "markdownv2":
        active = _strip_escaped(text, "_*[]()~`>#+-=|{}.!")
        for ch in ("_", "*", "`"):
            if active.count(ch) % 2 != 0:
                return "Bad Request: can't parse entities"
        return None
    if mode == "html":
        # Every '<' must open an allowed tag; every '&' must start an entity.
        for tag in _HTML_TAG_RE.findall(text):
            name = tag.split(" ", 1)[0].strip().lower()
            if name not in _ALLOWED_HTML_TAGS:
                return f'Bad Request: unsupported start tag "{name}"'
        # Strip valid tags + entities, then any leftover '<' or '&' is unescaped.
        residue = _HTML_TAG_RE.sub("", text)
        residue = _HTML_ENTITY_RE.sub("", residue)
        if "<" in residue or "&" in residue:
            return "Bad Request: can't parse entities: unescaped '<' or '&'"
        return None
    return None


def _signed(key: str, message: str, timestamp: Any, sign: Any, *, unit: int) -> bool:
    """Whether a robot would take this signature: right key, and from this hour."""
    digest = hmac.new(key.encode(), message.encode(), hashlib.sha256).digest()
    expected = base64.b64encode(digest).decode()
    if not str(timestamp).isdigit() or not hmac.compare_digest(expected, str(sign)):
        return False
    return abs(time.time() - int(timestamp) / unit) < SIGNATURE_LIFETIME_S


def _wecom_error(body: Any) -> tuple[int, str]:
    kind = body.get("msgtype")
    if kind == "text":
        size = len(body["text"]["content"].encode())
        return (0, "ok") if 0 < size <= WECOM_TEXT_BYTES else (40058, "content size")
    if kind == "image":
        content = base64.b64decode(body["image"]["base64"], validate=True)
        if len(content) > WECOM_IMAGE_BYTES:
            return 40009, "invalid image size"
        if (
            hashlib.md5(content, usedforsecurity=False).hexdigest()
            != (body["image"]["md5"])
        ):
            return 301019, "media md5 not match"
        return 0, "ok"
    return 40008, "invalid message type"


def _feishu_error(body: Any) -> tuple[int, str]:
    timestamp = body.get("timestamp")
    key = f"{timestamp}\n{ROBOT_SECRET}"
    if not _signed(key, "", timestamp, body.get("sign"), unit=1):
        return 19021, "sign match fail or timestamp is not within one hour"
    if body.get("msg_type") != "post":
        return 9499, "Bad Request"
    post = body["content"]["post"]["zh_cn"]
    if ROBOT_KEYWORD not in json.dumps(post):
        return 19024, "Key Words Not Found"
    return 0, "success"


def _dingtalk_error(query: Any, body: Any) -> tuple[int, str]:
    timestamp = query.get("timestamp")
    message = f"{timestamp}\n{ROBOT_SECRET}"
    if not _signed(ROBOT_SECRET, message, timestamp, query.get("sign"), unit=1000):
        return 310000, "sign not match"
    if body.get("msgtype") != "text":
        return 40035, "invalid parameter"
    if ROBOT_KEYWORD not in body["text"]["content"]:
        return 310000, "keywords not in content"
    return 0, "ok"


def build_provider_app(recorder: Recorder) -> Starlette:
    async def discord(request: Request) -> Response:
        body = await request.json()
        recorder.record(
            Received(
                "discord",
                request.method,
                request.url.path,
                dict(request.headers),
                json=body,
            )
        )
        if not (isinstance(body, dict) and (body.get("embeds") or body.get("content"))):
            return JSONResponse(
                {"message": "Cannot send an empty message", "code": 50006},
                status_code=400,
            )
        return Response(status_code=204)

    async def telegram(request: Request) -> Response:
        body = await request.json()
        recorder.record(
            Received(
                "telegram",
                request.method,
                request.url.path,
                dict(request.headers),
                json=body,
            )
        )
        text = (body or {}).get("text", "") if isinstance(body, dict) else ""
        parse_mode = (body or {}).get("parse_mode") if isinstance(body, dict) else None
        err = telegram_parse_error(text, parse_mode)
        if err:
            return JSONResponse(
                {"ok": False, "error_code": 400, "description": err}, status_code=400
            )
        return JSONResponse({"ok": True, "result": {"message_id": 1}})

    async def ntfy(request: Request) -> Response:
        raw = await request.body()
        headers = dict(request.headers)
        recorder.record(
            Received("ntfy", request.method, request.url.path, headers, body=raw)
        )
        # The real server transmits Title/Tags as HTTP headers; non-latin-1 values
        # cannot be sent. (In practice httpx raises before reaching us, but enforce
        # here too so the contract is explicit.)
        for key in ("title", "tags"):
            value = headers.get(key)
            if value is not None:
                try:
                    value.encode("latin-1")
                except UnicodeEncodeError:
                    return PlainTextResponse(
                        "invalid non-ASCII header", status_code=400
                    )
        return JSONResponse({"id": "fake", "topic": request.path_params.get("topic")})

    async def webhook(request: Request) -> Response:
        raw = await request.body()
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            parsed = None
        recorder.record(
            Received(
                "webhook",
                request.method,
                request.url.path,
                dict(request.headers),
                json=parsed,
                body=raw,
            )
        )
        return Response(status_code=204)

    async def bark(request: Request) -> Response:
        body = await request.json()
        missing = not body.get("device_key")
        status = 400 if missing else 200
        recorder.record(
            Received(
                "bark",
                request.method,
                request.url.path,
                dict(request.headers),
                json=body,
                status_returned=status,
            )
        )
        return JSONResponse(
            {
                "code": status,
                "message": "device key is empty" if missing else "success",
            },
            status_code=status,
        )

    async def robot(request: Request) -> Response:
        body = await request.json()
        target = request.path_params["target"]
        recorder.record(
            Received(
                target,
                request.method,
                request.url.path,
                dict(request.headers),
                json=body,
            )
        )
        if target == "feishu":
            code, reason = _feishu_error(body)
            return JSONResponse({"code": code, "msg": reason, "data": {}})
        code, reason = (
            _wecom_error(body)
            if target == "wecom"
            else _dingtalk_error(request.query_params, body)
        )
        return JSONResponse({"errcode": code, "errmsg": reason})

    async def flaky(request: Request) -> Response:
        key = request.path_params["key"]
        n = recorder.bump(f"flaky:{key}")
        raw = await request.body()
        recorder.record(
            Received(
                "flaky",
                request.method,
                request.url.path,
                dict(request.headers),
                body=raw,
                status_returned=200 if n > FLAKY_FAILURES else 500,
            )
        )
        if n <= FLAKY_FAILURES:
            return PlainTextResponse("temporary failure", status_code=500)
        return Response(status_code=204)

    return Starlette(
        routes=[
            Route("/discord/webhook/{wid}/{token}", discord, methods=["POST"]),
            Route("/bot{token}/sendMessage", telegram, methods=["POST"]),
            Route("/ntfy/{topic}", ntfy, methods=["POST"]),
            Route("/webhook", webhook, methods=["POST"]),
            Route("/bark/push", bark, methods=["POST"]),
            Route("/robot/{target}", robot, methods=["POST"]),
            Route("/flaky/{key}", flaky, methods=["POST"]),
        ]
    )
