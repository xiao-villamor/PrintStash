"""What a button asks of the PrintStash API, and what its answer means.

The bot has no rules of its own about printers. It asks as the person who
pressed, so the API decides exactly as it does for the web.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol
from uuid import NAMESPACE_URL, uuid5

import httpx
from sqlmodel import Session

from app.db.models import PrintJob, TelegramAction, TelegramButton, TelegramOutcome
from app.modules.printing import repeats
from app.modules.printing.printer_refusals import was_refused
from app.modules.telegram.links import Person

_CONTROLS = frozenset(
    {TelegramAction.PAUSE, TelegramAction.RESUME, TelegramAction.CANCEL}
)


class AsPerson(Protocol):
    """Calls ``/api/v1`` inside this process with the rights of one person."""

    async def __call__(
        self,
        person: Person,
        method: str,
        path: str,
        *,
        json: object = None,
        params: Mapping[str, int | str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response: ...

    async def settle(self, seconds: float) -> None:
        """Wait for the calls that began and that nobody waits for."""


@dataclass(frozen=True)
class ApiRequest:
    method: str
    path: str
    json: object = None
    params: Mapping[str, int] = field(default_factory=dict)
    headers: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Result:
    """``outcome`` is ``None`` when nobody knows whether the printer obeyed."""

    outcome: TelegramOutcome | None
    refusal: str | None = None


def of(session: Session, button: TelegramButton) -> ApiRequest | None:
    """The call ``button`` stands for, or ``None`` when its print is gone."""
    action = button.action
    if action is TelegramAction.DISMISS_ALERT:
        if button.alert_id is None:
            return None
        return ApiRequest(
            "POST",
            f"printers/{button.printer_id}/failure-alerts/{button.alert_id}/dismiss",
        )
    if button.job_id is None:
        return None
    if action in _CONTROLS:
        return ApiRequest(
            "POST",
            f"printers/{button.printer_id}/{action.value}",
            params={"expected_job_id": button.job_id},
        )
    if action in {TelegramAction.REVIEW_GOOD, TelegramAction.REVIEW_BAD}:
        verdict = "good" if action is TelegramAction.REVIEW_GOOD else "bad"
        return ApiRequest(
            "PUT", f"print-jobs/{button.job_id}/review", json={"verdict": verdict}
        )
    if action is TelegramAction.RELEASE_BED:
        return ApiRequest(
            "POST",
            f"fleet/queue/{button.job_id}/operator-decision",
            json={"action": "release"},
        )
    if action is not TelegramAction.REPRINT:
        raise ValueError(f"{action} only reads")
    job = session.get(PrintJob, button.job_id)
    if job is None or not repeats.can_repeat(job):
        return None
    about = button.token if button.delivery_id is None else button.delivery_id
    key = uuid5(NAMESPACE_URL, f"telegram:{button.chat_id}:{about}")
    return ApiRequest(
        "POST",
        "fleet/queue",
        json=repeats.request(session, job).model_dump(mode="json", exclude_unset=True),
        headers={"Idempotency-Key": str(key)},
    )


def _code(response: httpx.Response) -> str:
    try:
        detail = response.json()["detail"]
    except ValueError, KeyError, TypeError:
        return ""
    if isinstance(detail, dict):
        detail = detail.get("code")
    return detail if isinstance(detail, str) else ""


def read(action: TelegramAction, response: httpx.Response) -> Result:
    if response.is_success:
        return Result(TelegramOutcome.DONE)
    code = _code(response)
    status = response.status_code
    if status in {401, 403}:
        refusal = "permission"
    elif status in {429, 503}:
        refusal = "busy"
    elif was_refused(code) or code == "operation_not_supported_for_provider":
        refusal = "other"
    elif status >= 500:
        return Result(None)
    elif action is TelegramAction.REPRINT:
        refusal = "needs_web"
    else:
        refusal = "over"
    return Result(TelegramOutcome.REFUSED, refusal)
