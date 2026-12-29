"""Framework-neutral notification contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class NotificationEventType(str, Enum):
    """Lifecycle events that a notification channel can render."""

    PRINT_COMPLETED = "print_completed"
    PRINT_FAILED = "print_failed"
    PRINT_CANCELLED = "print_cancelled"
    PRINT_FAILURE_SUSPECTED = "print_failure_suspected"
    PRINTER_OFFLINE = "printer_offline"
    PRINTER_NEEDS_YOU = "printer_needs_you"
    STORAGE_REGRESSION = "storage_regression"
    STORAGE_RECOVERY = "storage_recovery"
    STORAGE_AUDIT_FAILED = "storage_audit_failed"
    STORAGE_AUDIT_CANCELLED = "storage_audit_cancelled"
    STORAGE_AUDIT_OVERDUE = "storage_audit_overdue"
    STORAGE_REPAIR_FAILED = "storage_repair_failed"
    ANALYTICS_INSIGHT = "analytics_insight"
    VAULT_MIGRATION = "vault_migration"
    PRINT_REQUEST_RECEIVED = "print_request_received"


class PrinterNeed(str, Enum):
    """What a ``printer_needs_you`` event asks a person to do."""

    PAUSED = "paused"
    RELEASE_BED = "release_bed"
    PRINT_HELD = "print_held"


class NotificationTarget(str, Enum):
    """Supported outbound notification targets."""

    WEBHOOK = "webhook"
    DISCORD = "discord"
    TELEGRAM = "telegram"
    NTFY = "ntfy"
    BARK = "bark"
    WECOM = "wecom"
    FEISHU = "feishu"
    DINGTALK = "dingtalk"


class RenderError(ValueError):
    """A channel configuration cannot be rendered for its target."""


@dataclass
class OutboundRequest:
    """A target-agnostic description of an outbound HTTP call."""

    method: str
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    json: Any | None = None
    data: str | None = None
    content: bytes | None = None
    form: dict[str, str] | None = None
    files: dict[str, tuple[str, bytes, str]] | None = None
