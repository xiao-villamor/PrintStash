"""How a notification reads in a chat, and what its reader can do from it."""

import html
import json
import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import timedelta
from itertools import batched

from printstash_core.notifications import PrinterNeed
from sqlmodel import Session, col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    BotLocale,
    NotificationDelivery,
    NotificationEventType,
    OperatorGateState,
    PrinterCamera,
    PrinterRole,
    PrintFailureAlert,
    PrintJob,
    PrintJobState,
    TelegramAction,
    TelegramButton,
    TelegramChat,
    TelegramOutcome,
    TelegramView,
    User,
)
from app.db.models.failure_alerts import FailureAlertState
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.modules.identity import printer_rbac
from app.modules.notifications.bot_chats import ChatMessage, Keyboard
from app.modules.notifications.links import public_link
from app.modules.printing import cameras, job_names, print_reviews, repeats
from app.modules.telegram.buttons import (
    NOTIFICATION_LIFETIME,
    Buttons,
    Subject,
    used,
)
from app.modules.telegram.texts import catalogue, duration, print_name, say

_CODE = re.compile(r"[a-z0-9]+(_[a-z0-9]+)+")
SETTLES_WITHIN = timedelta(seconds=30)
_RUNNING = frozenset(
    {PrintJobState.STARTED, PrintJobState.PRINTING, PrintJobState.PAUSED}
)
FOLLOWS = {
    TelegramAction.PAUSE: PrintJobState.PAUSED,
    TelegramAction.RESUME: PrintJobState.PRINTING,
    TelegramAction.CANCEL: PrintJobState.CANCELLED,
}


@dataclass(frozen=True)
class Reader:
    """Who reads a message: one person, or a group, which sees every button."""

    user: User | None

    def role(self, session: Session, printer_id: int) -> PrinterRole | None:
        if self.user is None:
            return PrinterRole.ADMIN
        return printer_rbac.effective_printer_role(session, self.user, printer_id)

    def has_camera(self, session: Session, printer_id: int) -> bool:
        if self.user is not None and not cameras.can_view(
            session, self.user, printer_id
        ):
            return False
        found = session.exec(
            select(PrinterCamera.id)
            .where(
                PrinterCamera.printer_id == printer_id,
                col(PrinterCamera.enabled).is_(True),
            )
            .limit(1)
        ).first()
        return found is not None


def bold(text: str) -> str:
    return f"<b>{html.escape(text)}</b>"


def _link(locale: BotLocale, key: str, url: object) -> list[str]:
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return []
    return [f'<a href="{html.escape(url, quote=True)}">{say(locale, key)}</a>']


def pairs(buttons: Sequence[dict[str, str]]) -> Keyboard:
    return [list(row) for row in batched(buttons, 2, strict=False)]


def about_running(state: PrintJobState, role: PrinterRole) -> list[TelegramAction]:
    if state not in _RUNNING or not printer_rbac.role_allows(role, PrinterRole.CONTROL):
        return []
    if state is PrintJobState.PAUSED:
        return [TelegramAction.RESUME, TelegramAction.CANCEL]
    return [TelegramAction.PAUSE, TelegramAction.CANCEL]


def _expected(state: PrintJobState, done: Sequence[TelegramButton]) -> PrintJobState:
    """The state a printer was just asked for, until it reports its own."""
    asked = [button for button in done if button.action in FOLLOWS]
    if (
        state not in _RUNNING
        or not asked
        or asked[-1].outcome is not TelegramOutcome.DONE
        or asked[-1].used_at is None
        or utcnow() - ensure_utc(asked[-1].used_at) > SETTLES_WITHIN
    ):
        return state
    return FOLLOWS[asked[-1].action]


def bed_waits(session: Session, job: PrintJob) -> bool:
    """Whether the bed still holds this print. One that prints again is free."""
    if job.operator_gate_state is not OperatorGateState.PENDING:
        return False
    another = session.exec(
        select(PrintJob.id)
        .where(
            PrintJob.printer_id == job.printer_id,
            col(PrintJob.id) != job.id,
            col(PrintJob.state).in_(_RUNNING),
            live(PrintJob),
        )
        .limit(1)
    ).first()
    return another is None


def still_stands(session: Session, button: TelegramButton) -> bool:
    """Whether the print of a button is still in the state that the button needs."""
    job = (
        None
        if button.job_id is None
        else session.get(PrintJob, button.job_id, populate_existing=True)
    )
    if job is None or job.deleted_at is not None:
        return False
    if button.action is TelegramAction.RELEASE_BED:
        return bed_waits(session, job)
    if button.action is TelegramAction.REPRINT:
        return repeats.can_repeat(job)
    return job.state in _RUNNING


def about_ended(
    session: Session, job: PrintJob, done: Sequence[TelegramButton]
) -> list[TelegramAction]:
    job_id = stored_id(job)
    runs = {job_id: print_reviews.Run.of(job)}
    review = print_reviews.for_jobs(session, runs)[job_id]
    completed = job.state is PrintJobState.COMPLETED
    actions = []
    if completed and review["can_review"] and review["review"] is None:
        actions += [TelegramAction.REVIEW_GOOD, TelegramAction.REVIEW_BAD]
    if bed_waits(session, job):
        actions.append(TelegramAction.RELEASE_BED)
    repeated = any(
        button.action is TelegramAction.REPRINT
        and button.outcome is TelegramOutcome.DONE
        for button in done
    )
    if repeats.can_repeat(job) and not repeated:
        actions.append(TelegramAction.REPRINT)
    return actions


def _offers(
    session: Session,
    reader: Reader,
    delivery: NotificationDelivery,
    job: PrintJob | None,
    alert_id: int | None,
    done: Sequence[TelegramButton],
) -> list[TelegramAction]:
    """What the reader can do from this notification now."""
    if delivery.printer_id is None:
        return []
    role = reader.role(session, delivery.printer_id)
    if role is None:
        return []
    if delivery.event_type is NotificationEventType.PRINTER_OFFLINE:
        return [TelegramAction.SHOW_PRINTER]
    actions: list[TelegramAction] = []
    if job is not None and job.deleted_at is None:
        actions += about_running(_expected(job.state, done), role)
        if job.state not in _RUNNING and printer_rbac.role_allows(
            role, PrinterRole.PRINT
        ):
            actions += about_ended(session, job, done)
    if alert_id is not None and actions[:1] == [TelegramAction.PAUSE]:
        actions.insert(1, TelegramAction.DISMISS_ALERT)
    if delivery.event_type is not NotificationEventType.PRINT_COMPLETED and (
        reader.has_camera(session, delivery.printer_id)
    ):
        actions.append(TelegramAction.SHOW_CAMERA)
    return actions


def _title(delivery: NotificationDelivery, context: dict[str, object]) -> str:
    if delivery.event_type is NotificationEventType.PRINTER_NEEDS_YOU:
        return f"title.{PrinterNeed(context['need']).value}"
    if context.get("outcome_unknown") is True:
        return "title.outcome_unknown"
    return f"title.{delivery.event_type.value}"


def _why(locale: BotLocale, error: object) -> list[str]:
    """Why a print ended. A code of PrintStash without words for it says nothing."""
    if not error:
        return []
    known = f"error.{error}"
    if known in catalogue(locale):
        return [say(locale, known)]
    text = str(error)
    if _CODE.fullmatch(text):
        return []
    return [say(locale, "line.error", error=html.escape(text[:300]))]


def _facts(
    locale: BotLocale,
    delivery: NotificationDelivery,
    context: dict[str, object],
    name: str | None,
) -> list[str]:
    lines = []
    where = [str(part) for part in (context.get("printer_name"), name) if part]
    if where:
        lines.append(html.escape(" · ".join(where)))
    cause = context.get("stage") or context.get("fault")
    if cause is not None:
        lines.append(say(locale, f"cause.{cause}"))
    if context.get("fault_code"):
        lines.append(say(locale, "line.fault_code", code=context["fault_code"]))
    if context.get("waiting"):
        lines.append(say(locale, "line.waiting", count=context["waiting"]))
    seconds = context.get("duration_s")
    grams = context.get("filament_used_g")
    printed = delivery.printer_id is not None and isinstance(seconds, int | float)
    measured = [
        duration(locale, seconds) if printed and seconds else None,
        f"{grams:.0f} g" if isinstance(grams, int | float) and grams >= 1 else None,
    ]
    if any(measured):
        lines.append(" · ".join(part for part in measured if part))
    if not context.get("fault_code"):
        lines += _why(locale, context.get("error"))
    summary = context.get("summary")
    if isinstance(summary, dict):
        counts = {key: summary.get(key, 0) for key in ("new", "worsened", "resolved")}
        lines.append(say(locale, "line.audit", **counts))
    if delivery.event_type is NotificationEventType.PRINT_REQUEST_RECEIVED:
        wanted = f"{context['model_name']} × {context['quantity']}"
        lines.append(html.escape(wanted))
    return lines


def _done_lines(
    session: Session, locale: BotLocale, done: Sequence[TelegramButton]
) -> list[str]:
    names = _names(session, {b.used_by for b in done if b.used_by is not None})
    return [
        html.escape(
            outcome_line(
                locale, button.action, names.get(button.used_by), button.outcome
            )
        )
        for button in done
    ]


def _names(session: Session, user_ids: Collection[int]) -> dict[int | None, str]:
    if not user_ids:
        return {}
    return {
        user.id: user.username
        for user in session.exec(select(User).where(col(User.id).in_(user_ids)))
    }


def outcome_line(
    locale: BotLocale,
    action: TelegramAction,
    name: str | None,
    outcome: TelegramOutcome | None,
) -> str:
    """What a press did, as plain text. No outcome means that nobody knows."""
    who = name or "PrintStash"
    if outcome is None:
        return say(locale, "unknown", name=who)
    return say(locale, f"done.{action.value}", name=who)


def notice(
    session: Session,
    chat: TelegramChat,
    delivery: NotificationDelivery,
    context: dict[str, object],
    *,
    question: TelegramAction | None = None,
) -> ChatMessage:
    """A notification as it reads now: the event, what was done, what can be done."""
    reader = Reader(
        None if chat.user_id is None else session.get_one(User, chat.user_id)
    )
    job = (
        None
        if delivery.print_job_id is None
        else session.get(PrintJob, delivery.print_job_id, populate_existing=True)
    )
    name = None
    if job is not None:
        file = job_names.job_files(session, reader.user, [job]).get(job.file_id)
        name = print_name(job_names.display_name(job, file))
    done = used(session, stored_id(delivery))
    alert_id = _open_alert(session, context.get("alert_id"))
    lines = [
        bold(say(chat.locale, _title(delivery, context))),
        *_facts(chat.locale, delivery, context, name),
        *_done_lines(session, chat.locale, done),
        *_link(chat.locale, "link.print", context.get("job_url")),
        *_link(chat.locale, "link.app", _page(delivery, context)),
    ]
    buttons = Buttons(
        session,
        chat.locale,
        Subject(
            chat_id=chat.chat_id,
            view=TelegramView.NOTICE,
            delivery_id=stored_id(delivery),
            printer_id=delivery.printer_id,
            job_id=None if job is None else job.id,
            alert_id=alert_id,
        ),
        NOTIFICATION_LIFETIME,
    )
    shows_photo = (
        reader.user is None
        or delivery.printer_id is None
        or cameras.can_view(session, reader.user, delivery.printer_id)
    )
    if question is not None:
        lines += ["", bold(say(chat.locale, f"ask.{question.value}"))]
        camera = delivery.printer_id is not None and reader.has_camera(
            session, delivery.printer_id
        )
        return ChatMessage(
            "\n".join(lines), buttons.question(question, camera=camera), shows_photo
        )
    offered = _offers(session, reader, delivery, job, alert_id, done)
    return ChatMessage(
        "\n".join(lines),
        _keyboard(buttons, offered, alert_id),
        shows_photo,
    )


def _keyboard(
    buttons: Buttons, offered: Sequence[TelegramAction], alert_id: int | None
) -> Keyboard:
    if offered == [TelegramAction.SHOW_PRINTER]:
        label = say(buttons.locale, "button.open_printer")
        return [[buttons.button(TelegramAction.SHOW_PRINTER, label=label)]]
    return buttons.choices(offered, main_action(offered, failing=alert_id is not None))


def main_action(
    offered: Sequence[TelegramAction], *, failing: bool
) -> TelegramAction | None:
    """What the moment asks for, if anything: to stop a failure, or to go on."""
    wanted = [TelegramAction.RESUME, TelegramAction.RELEASE_BED]
    if failing:
        wanted.insert(0, TelegramAction.PAUSE)
    return next((action for action in wanted if action in offered), None)


def _open_alert(session: Session, alert_id: object) -> int | None:
    if not isinstance(alert_id, int):
        return None
    alert = session.get(PrintFailureAlert, alert_id, populate_existing=True)
    if alert is None or alert.state is not FailureAlertState.OPEN:
        return None
    return alert_id


def _page(delivery: NotificationDelivery, context: dict[str, object]) -> str | None:
    """Where the web shows an event that has no print of its own to open."""
    if context.get("job_url") is not None:
        return None
    if isinstance(context.get("maintenance_path"), str):
        return str(context["maintenance_path"])
    if delivery.printer_id is not None:
        return public_link(f"/printers/{delivery.printer_id}")
    return public_link("/")


def context_of(delivery: NotificationDelivery) -> dict[str, object]:
    return json.loads(delivery.context_json)
