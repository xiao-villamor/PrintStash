"""Compatibility facade for framework-neutral notification renderers.

The application-facing registry remains keyed by the ORM enums, while all
payload construction lives in :mod:`printstash_core.notifications`.
"""

from __future__ import annotations

from typing import Any, Callable, Dict

from printstash_core import notifications as _core

from app.db.models import NotificationEventType, NotificationTarget

OutboundRequest = _core.OutboundRequest
NotificationPhoto = _core.NotificationPhoto
RenderError = _core.RenderError
Refusal = _core.Refusal

# Preserve the application override seam used by deployments and the E2E fake.
TELEGRAM_API_BASE = _core.TELEGRAM_API_BASE

event_label = _core.event_label
summary_lines = _core.summary_lines
render_webhook = _core.render_webhook
render_discord = _core.render_discord
render_ntfy = _core.render_ntfy
render_bark = _core.render_bark
render_wecom = _core.render_wecom
render_feishu = _core.render_feishu
render_dingtalk = _core.render_dingtalk


def render_telegram(context: Dict[str, Any], config: Dict[str, Any]) -> OutboundRequest:
    """Render Telegram through the application-configurable Bot API base."""
    return _core.render_telegram(context, config, api_base=TELEGRAM_API_BASE)


def telegram_message(
    token: str, chat_id: str, text: str, keyboard: list[list[dict[str, str]]]
) -> OutboundRequest:
    """A message of the installation's own bot, with its buttons."""
    return _core.telegram_message(
        token, chat_id, text, keyboard=keyboard, api_base=TELEGRAM_API_BASE
    )


RENDERERS: Dict[
    NotificationTarget,
    Callable[[Dict[str, Any], Dict[str, Any]], OutboundRequest],
] = {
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
    context: Dict[str, Any],
    config: Dict[str, Any],
) -> OutboundRequest:
    """Render ``context`` for an ORM notification target."""
    try:
        renderer = RENDERERS[target]
    except KeyError as exc:  # pragma: no cover - guarded by enum
        raise RenderError(f"no renderer registered for target {target}") from exc
    return renderer(context, config)


def attach_photo(
    target: NotificationTarget, request: OutboundRequest, photo: NotificationPhoto
) -> OutboundRequest | None:
    """The same request with its photo, or ``None`` when it cannot carry one."""
    return _core.attach_photo(_core.NotificationTarget(target.value), request, photo)


def photo_message(
    target: NotificationTarget, request: OutboundRequest, photo: NotificationPhoto
) -> OutboundRequest | None:
    """A second message with only the photo, for a target that needs one."""
    return _core.photo_message(_core.NotificationTarget(target.value), request, photo)


def takes_photo(target: NotificationTarget) -> bool:
    """Whether a channel of this target can show, or describe, a photo."""
    return _core.takes_photo(_core.NotificationTarget(target.value))


def read_refusal(target: NotificationTarget, body: bytes) -> Refusal | None:
    """Why the receiver refused the message, or ``None`` when it took it."""
    return _core.read_refusal(_core.NotificationTarget(target.value), body)


__all__ = [
    "NotificationEventType",
    "NotificationPhoto",
    "NotificationTarget",
    "OutboundRequest",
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
