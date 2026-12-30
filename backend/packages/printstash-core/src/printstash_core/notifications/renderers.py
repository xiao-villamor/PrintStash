"""Pure notification-event to outbound-request renderers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import time
from collections.abc import Callable
from email.header import Header
from typing import Any, cast
from urllib.parse import quote_plus, urlsplit

from .contracts import (
    NotificationEventType,
    NotificationTarget,
    OutboundRequest,
    PrinterNeed,
    RenderError,
)
from .print_details import (
    UNSEEN_END,
    ended_unseen,
    fault_words,
    file_name,
    happened_lines,
    reason_lines,
)

# Kept configurable so consumers and contract tests can route Telegram traffic
# through an egress proxy or fake Bot API.
TELEGRAM_API_BASE = "https://api.telegram.org"
BARK_SERVER = "https://api.day.app"
WECOM_TEXT_BYTES = 2048

NotificationContext = dict[str, Any]
NotificationConfig = dict[str, Any]
Renderer = Callable[[NotificationContext, NotificationConfig], OutboundRequest]

_EVENT_LABELS: dict[NotificationEventType, str] = {
    NotificationEventType.PRINT_COMPLETED: "Print completed",
    NotificationEventType.PRINT_FAILED: "Print failed",
    NotificationEventType.PRINT_CANCELLED: "Print cancelled",
    NotificationEventType.PRINT_FAILURE_SUSPECTED: "Print may be failing",
    NotificationEventType.PRINTER_OFFLINE: "Printer offline",
    NotificationEventType.PRINTER_NEEDS_YOU: "Printer needs you",
    NotificationEventType.STORAGE_REGRESSION: "Vault audit found new issues",
    NotificationEventType.STORAGE_RECOVERY: "Vault audit recovery verified",
    NotificationEventType.STORAGE_AUDIT_FAILED: "Scheduled Vault audit failed",
    NotificationEventType.STORAGE_AUDIT_CANCELLED: "Scheduled Vault audit cancelled",
    NotificationEventType.STORAGE_AUDIT_OVERDUE: "Scheduled Vault audit overdue",
    NotificationEventType.STORAGE_REPAIR_FAILED: "Vault audit repair failed",
    NotificationEventType.VAULT_MIGRATION: "Vault migration",
    NotificationEventType.ANALYTICS_INSIGHT: "New print insight",
    NotificationEventType.PRINT_REQUEST_RECEIVED: "Print request received",
}
_EVENT_COLORS: dict[NotificationEventType, int] = {
    NotificationEventType.PRINT_COMPLETED: 0x2ECC71,
    NotificationEventType.PRINT_FAILED: 0xE74C3C,
    NotificationEventType.PRINT_CANCELLED: 0xF39C12,
    NotificationEventType.PRINT_FAILURE_SUSPECTED: 0xF39C12,
    NotificationEventType.PRINTER_OFFLINE: 0x95A5A6,
    NotificationEventType.PRINTER_NEEDS_YOU: 0xF39C12,
}
_UNSEEN_COLOR = 0xF39C12
_NEEDS: dict[PrinterNeed, str] = {
    PrinterNeed.PAUSED: "Print paused",
    PrinterNeed.RELEASE_BED: "Clear the bed and release it",
    PrinterNeed.PRINT_HELD: "A queued print is on hold",
}
_EVENT_NTFY: dict[NotificationEventType, tuple[str, str]] = {
    NotificationEventType.PRINT_COMPLETED: ("default", "white_check_mark"),
    NotificationEventType.PRINT_FAILED: ("high", "x"),
    NotificationEventType.PRINT_CANCELLED: ("default", "warning"),
    NotificationEventType.PRINT_FAILURE_SUSPECTED: ("high", "warning"),
    NotificationEventType.PRINTER_OFFLINE: ("high", "satellite"),
    NotificationEventType.PRINTER_NEEDS_YOU: ("high", "bell"),
}
_BARK_TIME_SENSITIVE = frozenset(
    {
        NotificationEventType.PRINT_FAILED,
        NotificationEventType.PRINT_FAILURE_SUSPECTED,
        NotificationEventType.PRINTER_OFFLINE,
        NotificationEventType.PRINTER_NEEDS_YOU,
    }
)
_EVENT_EMOJI: dict[NotificationEventType, str] = {
    NotificationEventType.PRINT_COMPLETED: "✅",
    NotificationEventType.PRINT_FAILED: "❌",
    NotificationEventType.PRINT_CANCELLED: "⚠️",
    NotificationEventType.PRINT_FAILURE_SUSPECTED: "⚠️",
    NotificationEventType.PRINTER_OFFLINE: "📡",
}


def _event_type(context: NotificationContext) -> NotificationEventType:
    return NotificationEventType(context["event"])


def _event_emoji(context: NotificationContext) -> str:
    if ended_unseen(context):
        return "⚠️"
    return _EVENT_EMOJI.get(_event_type(context), "🔔")


def _http_link(context: NotificationContext, key: str) -> str | None:
    """Return a URL of the context only when it is safe to embed as an HTTP link."""
    url = context.get(key)
    if isinstance(url, str) and url.startswith(("http://", "https://")):
        return url
    return None


def event_label(context: NotificationContext) -> str:
    """Return the human-facing label for the context's event type."""
    if ended_unseen(context):
        return UNSEEN_END
    return cast(
        str,
        _EVENT_LABELS.get(_event_type(context), context.get("event", "Event")),
    )


def _fmt_duration(seconds: int | None) -> str | None:
    if not seconds or seconds <= 0:
        return None
    hours, remainder = divmod(int(seconds), 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"


def _need(context: NotificationContext) -> list[str]:
    need = PrinterNeed(context["need"])
    detail = fault_words(context)
    lines = [f"What it needs: {_NEEDS[need]}{f' ({detail})' if detail else ''}"]
    if context.get("waiting"):
        lines.append(f"Prints waiting: {context['waiting']}")
    return lines


def summary_lines(context: NotificationContext) -> list[str]:
    """Build human-readable detail lines shared by text-based targets."""
    lines: list[str] = []
    if str(context.get("event", "")).startswith("storage_"):
        summary = context.get("summary", {})
        return [
            f"Audit: {context.get('audit_mode', 'vault')} #{context.get('audit_run_id', '')}",
            f"Duration: {_fmt_duration(context.get('duration_s')) or '0s'}",
            f"Categories: {', '.join(context.get('categories', [])) or 'none'}",
            f"Maintenance: {context.get('maintenance_path', '/settings?section=maintenance')}",
            *[
                f"{key.title()}: {summary.get(key, 0)}"
                for key in ("new", "worsened", "resolved", "improved")
            ],
        ]
    if context.get("event") == NotificationEventType.VAULT_MIGRATION.value:
        phase = str(context.get("migration_phase", "updated")).replace("_", " ")
        return [
            f"Phase: {phase}",
            f"Verified objects: {context.get('verified_objects', 0)}",
        ]
    if context.get("event") == NotificationEventType.ANALYTICS_INSIGHT.value:
        return [
            f"Statistics: {context.get('insight_path', '/statistics?tab=insights')}"
        ]
    if context.get("event") == NotificationEventType.PRINT_REQUEST_RECEIVED.value:
        return [
            f"Model: {context['model_name']}",
            f"Quantity: {context['quantity']}",
        ]
    if context.get("event") == NotificationEventType.PRINTER_NEEDS_YOU.value:
        lines.extend(_need(context))
    lines.extend(happened_lines(context))
    printer = context.get("printer_name") or context.get("printer_id")
    if printer:
        lines.append(f"Printer: {printer}")
    if context.get("model_name"):
        lines.append(f"Model: {context['model_name']}")
    if name := file_name(context):
        lines.append(f"File: {name}")
    duration = _fmt_duration(context.get("duration_s"))
    if duration:
        lines.append(f"Duration: {duration}")
    if context.get("filament_used_g"):
        lines.append(f"Filament: {round(float(context['filament_used_g']), 1)} g")
    return [*lines, *reason_lines(context)]


def _title(context: NotificationContext) -> str:
    label = event_label(context)
    printer = context.get("printer_name")
    return f"{label} — {printer}" if printer else label


def _require(config: NotificationConfig, key: str, target: str) -> str:
    value = config.get(key)
    if not value or not str(value).strip():
        raise RenderError(f"{target} channel is missing required config '{key}'")
    return str(value).strip()


def render_webhook(
    context: NotificationContext,
    config: NotificationConfig,
) -> OutboundRequest:
    """Render a generic JSON webhook, optionally signed with HMAC-SHA256."""
    url = _require(config, "url", "webhook")
    body = json.dumps(
        {"event": context.get("event"), "data": context},
        separators=(",", ":"),
        sort_keys=True,
    )
    headers = {"Content-Type": "application/json"}
    secret = config.get("secret")
    if secret:
        digest = hmac.new(
            str(secret).encode("utf-8"), body.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        headers["X-PrintStash-Signature"] = f"sha256={digest}"
    return OutboundRequest(method="POST", url=url, headers=headers, data=body)


def render_discord(
    context: NotificationContext,
    config: NotificationConfig,
) -> OutboundRequest:
    """Render a Discord webhook containing one event embed."""
    url = _require(config, "url", "discord")
    event_type = _event_type(context)
    fields = [
        {
            "name": part.split(": ", 1)[0],
            "value": part.split(": ", 1)[1],
            "inline": True,
        }
        for part in summary_lines(context)
        if ": " in part
    ]
    embed: dict[str, Any] = {
        "title": f"{_event_emoji(context)} {_title(context)}",
        "color": (
            _UNSEEN_COLOR
            if ended_unseen(context)
            else _EVENT_COLORS.get(event_type, 0x95A5A6)
        ),
        "footer": {"text": "PrintStash"},
    }
    model_url = _http_link(context, "model_url")
    if model_url:
        embed["url"] = model_url
    job_url = _http_link(context, "job_url")
    if job_url:
        embed["description"] = f"[Open print]({job_url})"
    if fields:
        embed["fields"] = fields
    if context.get("timestamp"):
        embed["timestamp"] = context["timestamp"]
    return OutboundRequest(
        method="POST",
        url=url,
        headers={"Content-Type": "application/json"},
        json={"embeds": [embed]},
    )


def render_telegram(
    context: NotificationContext,
    config: NotificationConfig,
    *,
    api_base: str | None = None,
) -> OutboundRequest:
    """Render a Telegram Bot API ``sendMessage`` request using safe HTML."""
    token = _require(config, "bot_token", "telegram")
    chat_id = _require(config, "chat_id", "telegram")
    text = f"{_event_emoji(context)} <b>{html.escape(_title(context))}</b>"
    lines = summary_lines(context)
    if lines:
        text += "\n" + "\n".join(html.escape(line) for line in lines)
    model_url = _http_link(context, "model_url")
    if model_url:
        text += f'\n🔗 <a href="{html.escape(model_url, quote=True)}">View model</a>'
    job_url = _http_link(context, "job_url")
    if job_url:
        text += f'\n<a href="{html.escape(job_url, quote=True)}">Open print</a>'
    return telegram_message(token, chat_id, text, api_base=api_base)


def telegram_message(
    token: str,
    chat_id: str,
    text: str,
    *,
    keyboard: list[list[dict[str, str]]] | None = None,
    api_base: str | None = None,
) -> OutboundRequest:
    """A Bot API ``sendMessage`` request for HTML ``text`` and its inline buttons."""
    resolved_api_base = TELEGRAM_API_BASE if api_base is None else api_base
    message: dict[str, object] = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
    }
    if keyboard:
        message["reply_markup"] = {"inline_keyboard": keyboard}
    return OutboundRequest(
        method="POST",
        url=f"{resolved_api_base}/bot{token}/sendMessage",
        headers={"Content-Type": "application/json"},
        json=message,
    )


def _header_safe(value: str) -> str:
    """Encode a Unicode value for a transport-safe HTTP header."""
    try:
        value.encode("latin-1")
        return value
    except UnicodeEncodeError:
        return Header(value, "utf-8").encode()


def _fits_header(value: str) -> bool:
    try:
        value.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return True


def render_ntfy(
    context: NotificationContext,
    config: NotificationConfig,
) -> OutboundRequest:
    """Render an ntfy request with title, priority, tags, and tap action."""
    topic = _require(config, "topic", "ntfy")
    server = (config.get("server_url") or "https://ntfy.sh").rstrip("/")
    priority, tags = _EVENT_NTFY.get(_event_type(context), ("default", "bell"))
    if ended_unseen(context):
        tags = "warning"
    headers = {
        "Title": _header_safe(_title(context)),
        "Priority": priority,
        "Tags": _header_safe(tags),
        "Content-Type": "text/plain; charset=utf-8",
    }
    token = config.get("token")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    links = [
        (label, url)
        for label, url in (
            ("Open print", _http_link(context, "job_url")),
            ("View model", _http_link(context, "model_url")),
        )
        if url is not None and _fits_header(url)
    ]
    if links:
        headers["Click"] = links[0][1]
        headers["Actions"] = "; ".join(f"view, {label}, {url}" for label, url in links)
    body = "\n".join(summary_lines(context)) or event_label(context)
    return OutboundRequest(
        method="POST",
        url=f"{server}/{topic}",
        headers=headers,
        data=body,
    )


def _links(context: NotificationContext) -> list[tuple[str, str]]:
    return [
        (label, url)
        for label, url in (
            ("Open print", _http_link(context, "job_url")),
            ("View model", _http_link(context, "model_url")),
        )
        if url is not None
    ]


def render_bark(
    context: NotificationContext,
    config: NotificationConfig,
) -> OutboundRequest:
    """Render a Bark push, which opens the print when it is tapped."""
    payload = {
        "device_key": _require(config, "device_key", "bark"),
        "title": _title(context),
        "body": "\n".join(summary_lines(context)) or event_label(context),
        "group": "PrintStash",
        "level": (
            "timeSensitive"
            if _event_type(context) in _BARK_TIME_SENSITIVE
            else "active"
        ),
    }
    links = _links(context)
    if links:
        payload["url"] = links[0][1]
    server = (config.get("server_url") or BARK_SERVER).rstrip("/")
    return OutboundRequest(
        method="POST",
        url=f"{server}/push",
        headers={"Content-Type": "application/json; charset=utf-8"},
        json=payload,
    )


def _robot_title(context: NotificationContext) -> str:
    return f"PrintStash: {_title(context)}"


def _robot_text(context: NotificationContext) -> str:
    return "\n".join([_robot_title(context), *summary_lines(context)])


def _robot_links(context: NotificationContext) -> str:
    return "".join(f"\n{label}: {url}" for label, url in _links(context))


def render_wecom(
    context: NotificationContext,
    config: NotificationConfig,
) -> OutboundRequest:
    """Render a WeCom group robot message as plain text.

    Text also reaches members who read the group in WeChat. WeCom turns
    ``<@name>`` into a mention, so a file or model name must not carry one.
    """
    links = _robot_links(context)
    text = _robot_text(context).replace("<@", "< @").encode()
    room = max(0, WECOM_TEXT_BYTES - len(links.encode()))
    content = text[:room].decode(errors="ignore") + links
    return OutboundRequest(
        method="POST",
        url=_require(config, "url", "wecom"),
        headers={"Content-Type": "application/json"},
        json={"msgtype": "text", "text": {"content": content}},
    )


def _signature(key: str, message: str) -> str:
    digest = hmac.new(key.encode(), message.encode(), hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def render_feishu(
    context: NotificationContext,
    config: NotificationConfig,
    *,
    now: float | None = None,
) -> OutboundRequest:
    """Render a Feishu or Lark group robot message, signed when it has a secret."""
    url = _require(config, "url", "feishu")
    lines: list[list[dict[str, str]]] = [
        [{"tag": "text", "text": line}] for line in summary_lines(context)
    ]
    lines.extend(
        [{"tag": "a", "text": label, "href": link}] for label, link in _links(context)
    )
    payload: dict[str, Any] = {
        "msg_type": "post",
        "content": {
            "post": {"zh_cn": {"title": _robot_title(context), "content": lines}}
        },
    }
    secret = str(config.get("secret") or "").strip()
    if secret:
        timestamp = str(int(time.time() if now is None else now))
        payload["timestamp"] = timestamp
        payload["sign"] = _signature(f"{timestamp}\n{secret}", "")
    return OutboundRequest(
        method="POST",
        url=url,
        headers={"Content-Type": "application/json"},
        json=payload,
    )


def render_dingtalk(
    context: NotificationContext,
    config: NotificationConfig,
    *,
    now: float | None = None,
) -> OutboundRequest:
    """Render a DingTalk group robot message, signed when it has a secret."""
    url = _require(config, "url", "dingtalk")
    secret = str(config.get("secret") or "").strip()
    if secret:
        timestamp = str(int((time.time() if now is None else now) * 1000))
        sign = quote_plus(_signature(secret, f"{timestamp}\n{secret}"))
        joint = "&" if urlsplit(url).query else "?"
        url = f"{url}{joint}timestamp={timestamp}&sign={sign}"
    return OutboundRequest(
        method="POST",
        url=url,
        headers={"Content-Type": "application/json"},
        json={
            "msgtype": "text",
            "text": {"content": _robot_text(context) + _robot_links(context)},
        },
    )


RENDERERS: dict[NotificationTarget, Renderer] = {
    NotificationTarget.WEBHOOK: render_webhook,
    NotificationTarget.DISCORD: render_discord,
    NotificationTarget.TELEGRAM: render_telegram,
    NotificationTarget.NTFY: render_ntfy,
    NotificationTarget.BARK: render_bark,
    NotificationTarget.WECOM: render_wecom,
    NotificationTarget.FEISHU: render_feishu,
    NotificationTarget.DINGTALK: render_dingtalk,
}


def render(
    target: NotificationTarget,
    context: NotificationContext,
    config: NotificationConfig,
) -> OutboundRequest:
    """Render ``context`` for ``target`` using its channel configuration."""
    try:
        renderer = RENDERERS[target]
    except KeyError as exc:  # pragma: no cover - guarded by enum contracts
        raise RenderError(f"no renderer registered for target {target}") from exc
    return renderer(context, config)
