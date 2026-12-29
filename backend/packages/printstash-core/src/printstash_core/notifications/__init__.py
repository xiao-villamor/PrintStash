"""Framework-neutral notification rendering surface."""

from .contracts import (
    NotificationEventType,
    NotificationTarget,
    OutboundRequest,
    PrinterNeed,
    RenderError,
)
from .photos import NotificationPhoto, attach_photo
from .renderers import (
    RENDERERS,
    TELEGRAM_API_BASE,
    event_label,
    render,
    render_discord,
    render_ntfy,
    render_telegram,
    render_webhook,
    summary_lines,
)

__all__ = [
    "NotificationEventType",
    "NotificationPhoto",
    "NotificationTarget",
    "OutboundRequest",
    "PrinterNeed",
    "RENDERERS",
    "RenderError",
    "TELEGRAM_API_BASE",
    "attach_photo",
    "event_label",
    "render",
    "render_discord",
    "render_ntfy",
    "render_telegram",
    "render_webhook",
    "summary_lines",
]
