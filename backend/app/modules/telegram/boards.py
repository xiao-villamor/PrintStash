"""How the printers and the queue read in a chat: the list, one printer, what waits."""

import html
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta

from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    BotLocale,
    OperatorGateState,
    PrinterRole,
    PrinterStatus,
    PrintJob,
    PrintJobState,
    TelegramAction,
    TelegramOutcome,
    TelegramView,
    User,
)
from app.db.scopes import live
from app.modules.identity import printer_rbac
from app.modules.notifications.bot_chats import ChatMessage
from app.modules.printing.failure_alerts import alerts
from app.modules.telegram.buttons import CARD_LIFETIME, Buttons, Subject
from app.modules.telegram.messages import (
    Reader,
    about_running,
    bold,
    main_action,
    outcome_line,
    pairs,
)
from app.modules.telegram.rich import Page, Row
from app.modules.telegram.texts import duration, fold, print_name, say
from app.schemas.fleet import FleetPrinterBoardRead

SHOWN_AT_ONCE = 20
LISTED = 20
_ALL_PICTURED = 6
_FIRST_PICTURED = 4
_STEPS = 12
_SAME_DAY = timedelta(hours=12)
_BUSY = {
    PrinterStatus.PRINTING.value: PrintJobState.PRINTING,
    PrinterStatus.PAUSED.value: PrintJobState.PAUSED,
}
_SAYS = {
    PrintJobState.PRINTING: "state.printing",
    PrintJobState.PAUSED: "state.paused",
    PrintJobState.CANCELLED: "ended.cancelled",
}
_NEEDS_ATTENTION = frozenset({PrinterStatus.PAUSED, PrinterStatus.ERROR})


@dataclass(frozen=True)
class Just:
    """What the person did from a card a moment ago."""

    action: TelegramAction
    outcome: TelegramOutcome | None


def is_busy(board: FleetPrinterBoardRead) -> bool:
    return board.status in _BUSY


def reports(board: FleetPrinterBoardRead, state: PrintJobState) -> bool:
    """Whether the printer itself says that its print is in ``state``."""
    return _BUSY.get(board.status) is state


def as_asked(
    board: FleetPrinterBoardRead, state: PrintJobState
) -> FleetPrinterBoardRead:
    """The printer as it will be once it reports what it was just asked for.

    A cancelled print has no state of a printer, so that board stays as it is.
    """
    status = next((each for each, busy in _BUSY.items() if busy is state), None)
    return board if status is None else board.model_copy(update={"status": status})


def _left(locale: BotLocale, board: FleetPrinterBoardRead) -> str | None:
    if not board.remaining_minutes:
        return None
    return say(locale, "line.left", time=duration(locale, board.remaining_minutes * 60))


def _is_free(board: FleetPrinterBoardRead) -> bool:
    return (
        board.status == PrinterStatus.READY.value
        and not board.maintenance
        and not board.drain_mode
    )


def _state(locale: BotLocale, board: FleetPrinterBoardRead) -> str:
    if board.status == PrinterStatus.READY.value and not _is_free(board):
        return say(
            locale, "state.maintenance" if board.maintenance else "state.drained"
        )
    return say(locale, f"state.{PrinterStatus(board.status).value}")


def bar(share: float) -> str:
    done = round(min(max(share, 0), 1) * _STEPS)
    return f"{'▰' * done}{'▱' * (_STEPS - done)}"


def _ends(locale: BotLocale, minutes: int) -> str:
    """When the print ends. Telegram writes the hour of the phone that reads it."""
    left = timedelta(minutes=minutes)
    end = utcnow() + left
    shape = "t" if left < _SAME_DAY else "wt"
    hour = (
        f'<tg-time unix="{int(end.timestamp())}" format="{shape}">'
        f"{end:%H:%M} UTC</tg-time>"
    )
    return say(locale, "line.ends", time=hour)


def _progress(locale: BotLocale, board: FleetPrinterBoardRead) -> list[str]:
    if not is_busy(board):
        return []
    lines = (
        []
        if board.progress is None
        else [f"{bar(board.progress)} {board.progress:.0%}"]
    )
    left = _left(locale, board)
    if left is not None and board.remaining_minutes is not None:
        printing = board.status == PrinterStatus.PRINTING.value
        ends = [_ends(locale, board.remaining_minutes)] if printing else []
        lines.append(" · ".join([left[:1].upper() + left[1:], *ends]))
    return lines


def _heat(locale: BotLocale, board: FleetPrinterBoardRead) -> list[str]:
    now = board.telemetry
    if now is None or now.nozzle_c is None or now.bed_c is None:
        return []
    return [
        say(locale, "line.heat", nozzle=f"{now.nozzle_c:.0f}", bed=f"{now.bed_c:.0f}")
    ]


def _bed_waits(board: FleetPrinterBoardRead) -> bool:
    """A printer that prints again has a free bed, whatever was left unsaid."""
    return board.pending_operator_release and not is_busy(board)


def _needs_you(board: FleetPrinterBoardRead) -> bool:
    return (
        board.failure_suspected
        or _bed_waits(board)
        or PrinterStatus(board.status) in _NEEDS_ATTENTION
    )


def _waits_for(locale: BotLocale, board: FleetPrinterBoardRead) -> str:
    if board.failure_suspected:
        return say(locale, "state.suspected")
    if _bed_waits(board):
        return say(locale, "state.bed")
    return _state(locale, board)


@dataclass(frozen=True)
class Farm:
    """The printers of a list, in the order in which it shows them."""

    needing: list[FleetPrinterBoardRead]
    printing: list[FleetPrinterBoardRead]
    free: list[FleetPrinterBoardRead]
    away: list[FleetPrinterBoardRead]

    @property
    def everyone(self) -> list[FleetPrinterBoardRead]:
        return [*self.needing, *self.printing, *self.free, *self.away]


def arranged(boards: Sequence[FleetPrinterBoardRead]) -> Farm:
    """At most ``LISTED`` printers, the ones that need somebody first."""
    by_name = sorted(boards, key=lambda board: board.name.casefold())
    needing = [board for board in by_name if _needs_you(board)]
    calm = [board for board in by_name if not _needs_you(board)]
    printing = [board for board in calm if is_busy(board)]
    free = [board for board in calm if _is_free(board)]
    away = [board for board in calm if board not in printing and board not in free]
    room = LISTED
    shown = []
    for group in (needing, printing, free, away):
        shown.append(group[:room])
        room -= len(shown[-1])
    return Farm(*shown)


def pictured(farm: Farm) -> list[FleetPrinterBoardRead]:
    """The printers that show their camera: all of a few, the first of many."""
    shown = farm.everyone
    first = shown if len(shown) <= _ALL_PICTURED else shown[:_FIRST_PICTURED]
    return [each for each in first if each.status != PrinterStatus.OFFLINE.value]


def _row(
    locale: BotLocale, board: FleetPrinterBoardRead, button: dict[str, str]
) -> Row:
    """One printer in the list: what it does or waits for, and how far it is."""
    if _needs_you(board):
        words = [bold(_waits_for(locale, board))]
    elif _is_free(board):
        words = [say(locale, "state.free")]
    elif is_busy(board) and board.current_job_name:
        words = []
    else:
        words = [_state(locale, board)]
    if not is_busy(board):
        return Row(board.name, "\n".join(words), button=button)
    if board.current_job_name:
        words.append(html.escape(print_name(board.current_job_name)))
    left = _left(locale, board)
    if left is not None:
        words.append(left)
    done = "" if board.progress is None else f"{board.progress:.0%}"
    return Row(board.name, "\n".join(words), done, button)


def printers(
    session: Session,
    chat_id: int,
    locale: BotLocale,
    boards: Sequence[FleetPrinterBoardRead],
) -> Page:
    """The printers, those that need somebody first, each a way to its card."""
    if not boards:
        return Page(say(locale, "status.none"))
    shown = arranged(boards).everyone
    more = len(boards) - len(shown)
    buttons = Buttons(
        session, locale, Subject(chat_id, TelegramView.PAGE), CARD_LIFETIME
    )
    return Page(
        say(locale, "status.others", count=more) if more else "",
        heading=say(locale, "status.title", count=len(boards)),
        rows=[
            _row(
                locale,
                board,
                buttons.button(
                    TelegramAction.SHOW_PRINTER,
                    label=board.name,
                    subject=buttons.subject.of(board.printer_id),
                ),
            )
            for board in shown
        ],
    )


def named(
    boards: Sequence[FleetPrinterBoardRead], text: str
) -> list[FleetPrinterBoardRead]:
    """The printers whose name is, or begins with, what the person wrote."""
    wanted = fold(text)
    exact = [board for board in boards if fold(board.name) == wanted]
    begins = [board for board in boards if fold(board.name).startswith(wanted)]
    return exact or begins


def caption(locale: BotLocale, board: FleetPrinterBoardRead) -> str:
    """One line under a photo in an album."""
    parts = [bold(board.name), _state(locale, board)]
    if is_busy(board) and board.progress is not None:
        parts.append(f"{board.progress:.0%}")
    return " · ".join(parts)


def card(
    session: Session,
    chat_id: int,
    locale: BotLocale,
    user: User,
    board: FleetPrinterBoardRead,
    *,
    pictured: bool = False,
    alone: bool = False,
    question: tuple[TelegramAction, int | None] | None = None,
    just: Just | None = None,
    cancelled: bool = False,
) -> ChatMessage:
    """One printer, with what the person can do on it now.

    ``pictured`` says that the message shows a photo of it already, and ``alone``
    that the person has no other printer to go back to. ``question`` is what to
    confirm and the print it is about, which need not be the one that prints now.
    ``cancelled`` says that it was just told to stop and does not report it yet.
    """
    reader = Reader(user)
    role = reader.role(session, board.printer_id)
    camera = not pictured and reader.has_camera(session, board.printer_id)
    waiting = None
    if not is_busy(board):
        waiting = session.exec(
            select(PrintJob.id).where(
                PrintJob.printer_id == board.printer_id,
                PrintJob.operator_gate_state == OperatorGateState.PENDING,
                live(PrintJob),
            )
        ).first()
    raised = alerts.open_alerts(session, [board.printer_id])
    state = _BUSY.get(board.status)
    if cancelled and state is not None:
        state = PrintJobState.CANCELLED
    says = _state(locale, board) if state is None else say(locale, _SAYS[state])
    lines = [f"{bold(board.name)} · {says}"]
    if board.current_job_name:
        lines.append(html.escape(print_name(board.current_job_name)))
    lines += [*_progress(locale, board), *_heat(locale, board)]
    if waiting is not None:
        lines.append(say(locale, "line.bed_occupied"))
    if raised:
        lines.append(bold(say(locale, "line.suspected")))
    if board.next_job_name:
        lines.append(
            say(locale, "line.next", name=html.escape(print_name(board.next_job_name)))
        )
    if just is not None:
        did = outcome_line(locale, just.action, user.username, just.outcome)
        lines.append(html.escape(did))
    alert_id = raised[0][0].id if raised else None

    def about(job_id: int | None) -> Buttons:
        subject = Subject(
            chat_id=chat_id,
            view=TelegramView.PRINTER,
            printer_id=board.printer_id,
            job_id=job_id,
            alert_id=alert_id,
        )
        return Buttons(session, locale, subject, CARD_LIFETIME)

    if question is not None:
        action, job_id = question
        lines += ["", bold(say(locale, f"ask.{action.value}"))]
        return ChatMessage(
            "\n".join(lines),
            about(job_id).question(action, camera=camera),
            shows_photo=False,
        )
    running = about(board.current_job_id)
    actions: list[TelegramAction] = []
    if state is not None and role is not None and board.current_job_id is not None:
        actions += about_running(state, role)
        if raised and printer_rbac.role_allows(role, PrinterRole.CONTROL):
            actions.append(TelegramAction.DISMISS_ALERT)
    if camera:
        actions.append(TelegramAction.SHOW_CAMERA)
    keyboard = running.choices(actions, main_action(actions, failing=bool(raised)))
    if waiting is not None and printer_rbac.role_allows(role, PrinterRole.PRINT):
        release = TelegramAction.RELEASE_BED
        keyboard.insert(0, [about(waiting).button(release, main=True)])
    look = [TelegramAction.SHOW_PRINTER]
    if not alone:
        look.append(TelegramAction.SHOW_PRINTERS)
    return ChatMessage(
        "\n".join(lines),
        [*keyboard, [running.button(action) for action in look]],
        shows_photo=False,
    )


def camera_choice(
    session: Session, chat_id: int, locale: BotLocale, names: Sequence[tuple[int, str]]
) -> ChatMessage:
    buttons = Buttons(
        session, locale, Subject(chat_id, TelegramView.PAGE), CARD_LIFETIME
    )
    return ChatMessage(
        say(locale, "camera.choose"),
        pairs(
            [
                buttons.button(
                    TelegramAction.SHOW_CAMERA,
                    label=name,
                    subject=buttons.subject.of(printer_id),
                )
                for printer_id, name in names[:SHOWN_AT_ONCE]
            ]
        ),
        shows_photo=False,
    )


def queue(
    locale: BotLocale,
    waiting: Sequence[tuple[str, str | None]],
) -> Page:
    """The prints that wait, each with the printer it is meant for."""
    if not waiting:
        return Page(say(locale, "queue.none"))
    more = len(waiting) - SHOWN_AT_ONCE
    return Page(
        say(locale, "status.more", count=more) if more > 0 else "",
        heading=say(locale, "queue.title"),
        rows=[
            Row(name, html.escape(printer or ""))
            for name, printer in waiting[:SHOWN_AT_ONCE]
        ],
    )
