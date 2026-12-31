"""Framework-neutral notification rendering surface."""

from .answers import Refusal, read_refusal
from .contracts import (
    NotificationEventType,
    NotificationTarget,
    OutboundRequest,
    PrinterNeed,
    RenderError,
)
from .photos import NotificationPhoto, attach_photo, photo_message, takes_photo
from .renderers import (
    RENDERERS,
    TELEGRAM_API_BASE,
    event_label,
    render,
    render_bark,
    render_dingtalk,
    render_discord,
    render_feishu,
    render_ntfy,
    render_telegram,
    render_webhook,
    render_wecom,
    summary_lines,
    telegram_message,
)

__all__ = [
    "NotificationEventType",
    "NotificationPhoto",
    "NotificationTarget",
    "OutboundRequest",
    "PrinterNeed",
    "RENDERERS",
    "Refusal",
    "RenderError",
    "TELEGRAM_API_BASE",
    "attach_photo",
    "event_label",
    "photo_message",
    "read_refusal",
    "render",
    "render_bark",
    "render_dingtalk",
    "render_discord",
    "render_feishu",
    "render_ntfy",
    "render_telegram",
    "render_webhook",
    "render_wecom",
    "summary_lines",
    "takes_photo",
    "telegram_message",
]
