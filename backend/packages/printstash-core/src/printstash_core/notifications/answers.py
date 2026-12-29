"""What a receiver says inside a successful HTTP answer.

Bark and the group robots answer 200 to a message they did not deliver and put
the reason in the body. Their text can repeat the message or an address, so only
its number leaves this module.
"""

import json
from dataclasses import dataclass

from .contracts import NotificationTarget

_CODE_FIELD = {
    NotificationTarget.BARK: ("code", 200),
    NotificationTarget.WECOM: ("errcode", 0),
    NotificationTarget.FEISHU: ("code", 0),
    NotificationTarget.DINGTALK: ("errcode", 0),
}
_RATE_LIMITS = {
    (NotificationTarget.WECOM, 45009): 60,
    (NotificationTarget.FEISHU, 11232): 60,
    (NotificationTarget.DINGTALK, 410100): 600,
}


@dataclass(frozen=True)
class Refusal:
    """A message the receiver did not take. ``code`` is absent from a foreign answer."""

    code: int | None
    retry_after: int | None = None


def read_refusal(target: NotificationTarget, body: bytes) -> Refusal | None:
    """Why the receiver refused the message, or ``None`` when it took it."""
    expected = _CODE_FIELD.get(target)
    if expected is None:
        return None
    field, accepted = expected
    try:
        answer = json.loads(body)
    except ValueError:
        return Refusal(None)
    code = answer.get(field) if isinstance(answer, dict) else None
    if not isinstance(code, int):
        return Refusal(None)
    if code == accepted:
        return None
    return Refusal(code, _RATE_LIMITS.get((target, code)))


__all__ = ["Refusal", "read_refusal"]
