"""The ended prints in a chat: a page of them, and one of them."""

import html
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from sqlmodel import Session, col, select

from app.core.time import ensure_utc
from app.db.models import (
    BotLocale,
    Printer,
    PrinterRole,
    PrintJob,
    PrintJobState,
    PrintPhoto,
    PrintVerdict,
    TelegramAction,
    TelegramView,
    User,
)
from app.db.models.types import PrintPhotoKind
from app.db.stored_ids import stored_id
from app.modules.identity import printer_rbac
from app.modules.notifications.bot_chats import ChatMessage
from app.modules.printing import job_names, print_reviews
from app.modules.telegram.boards import Just
from app.modules.telegram.buttons import CARD_LIFETIME, Buttons, Subject
from app.modules.telegram.messages import (
    about_ended,
    bold,
    main_action,
    outcome_line,
)
from app.modules.telegram.rich import Page, Row
from app.modules.telegram.texts import duration, print_name, say
from app.schemas.printers import PrintJobRead

SHOWN = 6
ENDED = frozenset(
    {PrintJobState.COMPLETED, PrintJobState.FAILED, PrintJobState.CANCELLED}
)


@dataclass(frozen=True)
class Entry:
    """One ended print of a page, with what the queue does not say about it."""

    job: PrintJobRead
    printer: str | None
    verdict: str | None
    photo_id: int | None


def _ago(moment: datetime) -> str:
    """How long ago, which Telegram keeps up to date on the phone that reads it."""
    at = ensure_utc(moment)
    return (
        f'<tg-time unix="{int(at.timestamp())}" format="r">'
        f"{at:%Y-%m-%d %H:%M} UTC</tg-time>"
    )


def _how_it_ended(
    locale: BotLocale,
    state: PrintJobState,
    verdict: str | None,
    seconds: int | None,
    finished_at: datetime | None,
) -> str:
    ending = say(locale, f"ended.{state.value}")
    if verdict is not None:
        ending = f"{ending}, {say(locale, f'verdict.{verdict}')}"
    parts = [ending]
    if seconds:
        parts.append(duration(locale, seconds))
    if finished_at is not None:
        parts.append(_ago(finished_at))
    return " · ".join(parts)


def entries(session: Session, jobs: Sequence[PrintJobRead]) -> list[Entry]:
    printers = dict(
        session.exec(
            select(col(Printer.id), Printer.name).where(
                col(Printer.id).in_({job.printer_id for job in jobs})
            )
        ).all()
    )
    reviews = print_reviews.for_jobs(
        session,
        {job.id: print_reviews.Run(job.state, job.started_at) for job in jobs},
    )
    photos = dict(
        session.exec(
            select(col(PrintPhoto.job_id), col(PrintPhoto.id)).where(
                col(PrintPhoto.job_id).in_([job.id for job in jobs]),
                col(PrintPhoto.kind) == PrintPhotoKind.FINISH,
            )
        ).all()
    )
    found = []
    for job in jobs:
        review = reviews[job.id]["review"]
        found.append(
            Entry(
                job,
                printers.get(job.printer_id),
                None if review is None else review.verdict.value,
                photos.get(job.id),
            )
        )
    return found


def _row(locale: BotLocale, entry: Entry, button: dict[str, str]) -> Row:
    job = entry.job
    ending = say(
        locale,
        f"ended.{job.state.value}"
        if entry.verdict is None
        else f"verdict.{entry.verdict}",
    )
    facts = [f"{ending[:1].upper()}{ending[1:]}"]
    if entry.verdict == PrintVerdict.BAD.value or job.state is not (
        PrintJobState.COMPLETED
    ):
        facts = [bold(facts[0])]
    if job.finished_at is not None:
        facts.append(_ago(job.finished_at))
    took = duration(locale, job.actual_duration_s) if job.actual_duration_s else None
    where = [html.escape(part) for part in (entry.printer, took) if part]
    lines = [" · ".join(facts), " · ".join(where)]
    name = print_name(job.display_name)
    return Row(name, "\n".join(line for line in lines if line), button=button)


def listing(
    session: Session,
    chat_id: int,
    locale: BotLocale,
    shown: Sequence[Entry],
    page: int,
    *,
    more: bool,
) -> Page:
    """One page of prints, the last first, each a way to what became of it."""
    if not shown:
        return Page(say(locale, "history.none"))
    buttons = Buttons(
        session, locale, Subject(chat_id, TelegramView.PAGE, page=page), CARD_LIFETIME
    )
    turns = []
    if more:
        turns.append(("button.older", page + 1))
    if page:
        turns.append(("button.newer", page - 1))
    others = [
        buttons.button(
            TelegramAction.SHOW_HISTORY,
            label=say(locale, key),
            subject=replace(buttons.subject, page=to),
        )
        for key, to in turns
    ]
    title = say(locale, "menu.history")
    number = say(locale, "history.page", page=page + 1)
    return Page(
        heading=f"{title} · {number}" if page else title,
        rows=[
            _row(
                locale,
                entry,
                buttons.button(
                    TelegramAction.SHOW_PRINT,
                    label=print_name(entry.job.display_name),
                    subject=replace(
                        buttons.subject,
                        printer_id=entry.job.printer_id,
                        job_id=entry.job.id,
                    ),
                ),
            )
            for entry in shown
        ],
        keyboard=[others] if others else [],
    )


def photo_id(session: Session, job_id: int) -> int | None:
    """The photo of the end of a print, if its printer took one."""
    return session.exec(
        select(PrintPhoto.id).where(
            PrintPhoto.job_id == job_id,
            col(PrintPhoto.kind) == PrintPhotoKind.FINISH,
        )
    ).first()


def visible_job(session: Session, user: User, job_id: int | None) -> PrintJob | None:
    """An ended print the person may see, as things are now."""
    if job_id is None:
        return None
    job = session.get(PrintJob, job_id, populate_existing=True)
    if (
        job is None
        or job.printer_id is None
        or job.deleted_at is not None
        or job.state not in ENDED
    ):
        return None
    role = printer_rbac.effective_printer_role(session, user, job.printer_id)
    return None if role is None else job


def card(
    session: Session,
    chat_id: int,
    locale: BotLocale,
    user: User,
    job: PrintJob,
    page: int,
    *,
    question: TelegramAction | None = None,
    just: Just | None = None,
) -> ChatMessage:
    """One ended print, with what the person can still say or do about it."""
    job_id = stored_id(job)
    file = job_names.job_files(session, user, [job]).get(job.file_id)
    runs = {job_id: print_reviews.Run.of(job)}
    review = print_reviews.for_jobs(session, runs)[job_id]["review"]
    printer = session.get_one(Printer, job.printer_id)
    lines = [
        bold(print_name(job_names.display_name(job, file))),
        html.escape(printer.name),
        _how_it_ended(
            locale,
            job.state,
            None if review is None else review.verdict.value,
            job.actual_duration_s,
            job.finished_at,
        ),
    ]
    if just is not None:
        did = outcome_line(locale, just.action, user.username, just.outcome)
        lines += ["", html.escape(did)]
    buttons = Buttons(
        session,
        locale,
        Subject(
            chat_id,
            TelegramView.PRINT,
            printer_id=printer.id,
            job_id=job_id,
            page=page,
        ),
        CARD_LIFETIME,
    )
    if question is not None:
        lines += ["", bold(say(locale, f"ask.{question.value}"))]
        return ChatMessage(
            "\n".join(lines),
            buttons.question(question, camera=False),
            shows_photo=False,
        )
    role = printer_rbac.effective_printer_role(session, user, stored_id(printer))
    offered = (
        about_ended(session, job, ())
        if printer_rbac.role_allows(role, PrinterRole.PRINT)
        else []
    )
    if just is not None and just.action is TelegramAction.REPRINT:
        offered = [each for each in offered if each is not TelegramAction.REPRINT]
    return ChatMessage(
        "\n".join(lines),
        [
            *buttons.choices(offered, main_action(offered, failing=False)),
            [buttons.button(TelegramAction.SHOW_HISTORY)],
        ],
        shows_photo=False,
    )
