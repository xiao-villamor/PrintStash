"""What a message says and offers, for each state of a print and each reader."""

import json
from datetime import timedelta

import pytest
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    BotLocale,
    NotificationDelivery,
    NotificationEventType,
    OperatorGateState,
    Printer,
    PrinterRole,
    PrintJob,
    PrintJobState,
    TelegramAction,
    TelegramBot,
    TelegramButton,
    TelegramChat,
    TelegramOutcome,
    User,
)
from app.db.models.failure_alerts import FailureAlertState
from app.modules.notifications import notifications
from app.modules.telegram import boards, messages
from app.modules.telegram.rich import Page, code
from app.schemas.fleet import FleetPrinterBoardRead
from tests.factories import (
    a_gcode_artifact,
    build_failure_alert,
    build_print_job,
    build_print_review,
    build_printer,
    build_telegram_button,
    build_telegram_chat,
    build_user,
    grant_camera_role,
    grant_printer_role,
)
from tests.factories.credentials import build_printer_camera

Event = NotificationEventType
State = PrintJobState


@pytest.fixture
def printer(db_session: Session) -> Printer:
    return build_printer(db_session, name="Voron")


@pytest.fixture
def ana(db_session: Session) -> User:
    return build_user(db_session, "ana")


@pytest.fixture
def group(db_session: Session, bot: TelegramBot) -> TelegramChat:
    return build_telegram_chat(db_session)


def _job(
    session: Session, printer: Printer, state: State, **fields: object
) -> PrintJob:
    fields.setdefault("started_at", utcnow())
    return build_print_job(
        session,
        a_gcode_artifact(session, "Vase"),
        printer=printer,
        state=state,
        **fields,
    )


def _delivery(
    session: Session,
    chat: TelegramChat,
    event: Event,
    printer: Printer,
    job: PrintJob | None,
    **extra: object,
) -> NotificationDelivery:
    context = notifications.build_context(
        session, event, printer_id=printer.id, job=job
    )
    delivery = NotificationDelivery(
        channel_id=chat.channel_id,
        event_type=event,
        printer_id=printer.id,
        print_job_id=None if job is None else job.id,
        context_json=json.dumps(context | extra),
    )
    session.add(delivery)
    session.commit()
    return delivery


def _shown_names(page: Page) -> list[str]:
    return [row.name for row in page.rows]


def _labels(message: messages.ChatMessage) -> list[str]:
    return [button["text"] for row in message.keyboard for button in row]


def _notice(
    session: Session, chat: TelegramChat, delivery: NotificationDelivery
) -> messages.ChatMessage:
    return messages.notice(session, chat, delivery, messages.context_of(delivery))


class TestNoticeButtons:
    @pytest.mark.parametrize(
        ("event", "state", "labels"),
        [
            (Event.PRINT_COMPLETED, State.COMPLETED, ["Came out well", "Came out badly", "Print again"]),
            (Event.PRINT_FAILED, State.FAILED, ["Print again", "See camera"]),
            (Event.PRINT_CANCELLED, State.CANCELLED, ["Print again", "See camera"]),
            (Event.PRINT_FAILURE_SUSPECTED, State.PRINTING, ["Pause", "Cancel print", "See camera"]),
            (Event.PRINT_FAILURE_SUSPECTED, State.PAUSED, ["Resume", "Cancel print", "See camera"]),
            (Event.PRINT_FAILURE_SUSPECTED, State.FAILED, ["Print again", "See camera"]),
            (Event.PRINTER_OFFLINE, State.PRINTING, ["See status"]),
        ],
    )  # fmt: skip
    def test_offer_what_the_print_needs_now(
        self,
        db_session: Session,
        group: TelegramChat,
        printer: Printer,
        event: Event,
        state: State,
        labels: list[str],
    ) -> None:
        build_printer_camera(db_session, printer.id)
        job = _job(db_session, printer, state)
        delivery = _delivery(db_session, group, event, printer, job)
        assert _labels(_notice(db_session, group, delivery)) == labels

    def test_only_an_open_alert_can_be_dismissed(
        self, db_session: Session, group: TelegramChat, printer: Printer
    ) -> None:
        job = _job(db_session, printer, State.PRINTING)
        alert = build_failure_alert(db_session, job)
        delivery = _delivery(
            db_session,
            group,
            Event.PRINT_FAILURE_SUSPECTED,
            printer,
            job,
            alert_id=alert.id,
        )
        assert "Not a failure" in _labels(_notice(db_session, group, delivery))
        alert.state = FailureAlertState.DISMISSED
        alert.closed_at = utcnow()
        db_session.commit()
        assert "Not a failure" not in _labels(_notice(db_session, group, delivery))

    def test_a_bed_that_waits_can_be_released(
        self, db_session: Session, group: TelegramChat, printer: Printer
    ) -> None:
        job = _job(
            db_session,
            printer,
            State.COMPLETED,
            operator_gate_state=OperatorGateState.PENDING,
        )
        delivery = _delivery(
            db_session,
            group,
            Event.PRINTER_NEEDS_YOU,
            printer,
            job,
            need="release_bed",
            waiting=3,
        )
        shown = _notice(db_session, group, delivery)
        assert "Bed is empty, next" in _labels(shown)
        assert "Clear the bed" in shown.text and "Prints waiting: 3" in shown.text

    def test_a_reviewed_print_is_not_asked_about_again(
        self, db_session: Session, group: TelegramChat, printer: Printer
    ) -> None:
        job = _job(db_session, printer, State.COMPLETED)
        build_print_review(db_session, job)
        delivery = _delivery(db_session, group, Event.PRINT_COMPLETED, printer, job)
        assert _labels(_notice(db_session, group, delivery)) == ["Print again"]

    @pytest.mark.parametrize(
        ("role", "labels"),
        [
            (PrinterRole.VIEW, []),
            (PrinterRole.PRINT, []),
            (PrinterRole.CONTROL, ["Pause", "Cancel print"]),
        ],
    )
    def test_a_person_sees_only_what_their_role_allows(
        self,
        db_session: Session,
        bot: TelegramBot,
        ana: User,
        printer: Printer,
        role: PrinterRole,
        labels: list[str],
    ) -> None:
        grant_printer_role(db_session, ana, printer, role)
        chat = build_telegram_chat(db_session, ana)
        job = _job(db_session, printer, State.PRINTING)
        delivery = _delivery(
            db_session, chat, Event.PRINT_FAILURE_SUSPECTED, printer, job
        )
        assert _labels(_notice(db_session, chat, delivery)) == labels

    @pytest.mark.parametrize("granted", [False, True])
    def test_the_camera_needs_its_own_grant(
        self,
        db_session: Session,
        bot: TelegramBot,
        ana: User,
        printer: Printer,
        granted: bool,
    ) -> None:
        build_printer_camera(db_session, printer.id)
        grant_printer_role(db_session, ana, printer, PrinterRole.VIEW)
        if granted:
            grant_camera_role(db_session, ana, printer)
        chat = build_telegram_chat(db_session, ana)
        job = _job(db_session, printer, State.FAILED)
        delivery = _delivery(db_session, chat, Event.PRINT_FAILED, printer, job)
        shown = _notice(db_session, chat, delivery)
        assert ("See camera" in _labels(shown)) is granted
        assert shown.shows_photo is granted

    def test_a_pause_is_shown_before_the_printer_reports_it(
        self, db_session: Session, group: TelegramChat, ana: User, printer: Printer
    ) -> None:
        job = _job(db_session, printer, State.PRINTING)
        delivery = _delivery(
            db_session, group, Event.PRINT_FAILURE_SUSPECTED, printer, job
        )
        pressed = build_telegram_button(
            db_session,
            chat=group,
            action=TelegramAction.PAUSE,
            delivery_id=delivery.id,
            used_at=utcnow(),
            used_by=ana.id,
            outcome=TelegramOutcome.DONE,
        )
        shown = _notice(db_session, group, delivery)
        assert "Resume" in _labels(shown) and "Paused by ana." in shown.text
        pressed.used_at = utcnow() - timedelta(minutes=5)
        db_session.commit()
        assert "Pause" in _labels(_notice(db_session, group, delivery))

    @pytest.mark.parametrize(
        ("outcome", "says"),
        [
            (
                None,
                "PrintStash does not know whether the printer got the order from ana",
            ),
            (TelegramOutcome.REFUSED, None),
        ],
    )
    def test_only_an_unknown_outcome_is_said(
        self,
        db_session: Session,
        group: TelegramChat,
        ana: User,
        printer: Printer,
        outcome: TelegramOutcome | None,
        says: str | None,
    ) -> None:
        job = _job(db_session, printer, State.PRINTING)
        delivery = _delivery(
            db_session, group, Event.PRINT_FAILURE_SUSPECTED, printer, job
        )
        build_telegram_button(
            db_session,
            chat=group,
            action=TelegramAction.PAUSE,
            delivery_id=delivery.id,
            used_at=utcnow(),
            used_by=ana.id,
            outcome=outcome,
        )
        text = _notice(db_session, group, delivery).text
        assert (says in text) if says else ("ana" not in text)


class TestNoticeText:
    def test_names_from_outside_cannot_write_markup(
        self, db_session: Session, group: TelegramChat
    ) -> None:
        printer = build_printer(db_session, name="<b>&Voron")
        job = _job(db_session, printer, State.FAILED, error='<a href="x">jam</a>')
        delivery = _delivery(db_session, group, Event.PRINT_FAILED, printer, job)
        text = _notice(db_session, group, delivery).text
        assert "&lt;b&gt;&amp;Voron" in text and "&lt;a href" in text

    def test_says_what_the_print_took(
        self, db_session: Session, group: TelegramChat, printer: Printer
    ) -> None:
        job = _job(
            db_session,
            printer,
            State.COMPLETED,
            actual_duration_s=3661,
            filament_used_g=12.3,
        )
        delivery = _delivery(db_session, group, Event.PRINT_COMPLETED, printer, job)
        assert "1 h 1 min · 12 g" in _notice(db_session, group, delivery).text

    def test_says_why_a_print_stopped_in_the_language_of_the_chat(
        self, db_session: Session, bot: TelegramBot, printer: Printer
    ) -> None:
        chat = build_telegram_chat(db_session, locale=BotLocale.SPANISH)
        job = _job(db_session, printer, State.PAUSED)
        delivery = _delivery(
            db_session,
            chat,
            Event.PRINTER_NEEDS_YOU,
            printer,
            job,
            need="paused",
            stage="paused_filament_runout",
        )
        assert "Se acabó el filamento." in _notice(db_session, chat, delivery).text

    @pytest.mark.parametrize(
        ("fault", "says"),
        [
            pytest.param(
                "wrong_build_plate",
                "La placa no es la que se eligió al laminar el archivo.\n"
                "Error de la impresora 0500_8051",
                id="meaning-known",
            ),
            pytest.param(None, "Error de la impresora 0500_8051", id="meaning-unknown"),
        ],
    )
    def test_says_the_error_a_bambu_printer_reports(
        self,
        db_session: Session,
        bot: TelegramBot,
        printer: Printer,
        fault: str | None,
        says: str,
    ) -> None:
        chat = build_telegram_chat(db_session, locale=BotLocale.SPANISH)
        job = _job(db_session, printer, State.PAUSED)
        delivery = _delivery(
            db_session,
            chat,
            Event.PRINTER_NEEDS_YOU,
            printer,
            job,
            need="paused",
            fault=fault,
            fault_code="0500_8051",
        )
        assert says in _notice(db_session, chat, delivery).text

    @pytest.mark.parametrize(
        ("facts", "says", "leaves_out"),
        [
            pytest.param(
                {"outcome_unknown": True, "error": "provider_job_disappeared"},
                "Print outcome unknown",
                "Print failed",
                id="nobody-saw-its-end",
            ),
            pytest.param(
                {
                    "outcome_unknown": False,
                    "error": "134184977",
                    "fault": "filament_runout",
                    "fault_code": "07FF_8011",
                },
                "The filament ran out.\nPrinter error 07FF_8011",
                "134184977",
                id="with-the-code-of-its-maker",
            ),
        ],
    )
    def test_says_how_a_failed_print_ended(
        self,
        db_session: Session,
        group: TelegramChat,
        printer: Printer,
        facts: dict[str, object],
        says: str,
        leaves_out: str,
    ) -> None:
        job = _job(db_session, printer, State.FAILED)
        delivery = _delivery(
            db_session, group, Event.PRINT_FAILED, printer, job, **facts
        )

        text = _notice(db_session, group, delivery).text

        assert says in text
        assert leaves_out not in text

    def test_a_file_the_person_may_not_see_keeps_its_name(
        self, db_session: Session, bot: TelegramBot, ana: User, printer: Printer
    ) -> None:
        grant_printer_role(db_session, ana, printer)
        chat = build_telegram_chat(db_session, ana)
        job = _job(db_session, printer, State.FAILED)
        delivery = _delivery(db_session, chat, Event.PRINT_FAILED, printer, job)
        assert "Vase" not in _notice(db_session, chat, delivery).text

    @pytest.mark.parametrize(
        ("event", "context", "says"),
        [
            (
                Event.STORAGE_REGRESSION,
                {"summary": {"new": 2, "worsened": 1, "resolved": 0}, "duration_s": 9},
                "New: 2. Worse: 1. Resolved: 0.",
            ),
            (
                Event.PRINT_REQUEST_RECEIVED,
                {"model_name": "Hook", "quantity": 4},
                "Hook × 4",
            ),
            (Event.VAULT_MIGRATION, {"migration_phase": "copy"}, "Storage migration"),
            (Event.ANALYTICS_INSIGHT, {}, "New print insight"),
        ],
    )
    def test_events_about_no_printer_are_text_alone(
        self,
        db_session: Session,
        group: TelegramChat,
        event: Event,
        context: dict[str, object],
        says: str,
    ) -> None:
        delivery = NotificationDelivery(
            channel_id=group.channel_id,
            event_type=event,
            context_json=json.dumps({"event": event.value, **context}),
        )
        db_session.add(delivery)
        db_session.commit()
        shown = _notice(db_session, group, delivery)
        assert says in shown.text and shown.keyboard == []


def _board(printer_id: int, name: str, **fields: object) -> FleetPrinterBoardRead:
    return FleetPrinterBoardRead.model_validate(
        {"printer_id": printer_id, "name": name, "status": "ready", **fields}
    )


class TestPrinters:
    def _shown(self, session: Session, *fleet: dict[str, object]) -> Page:
        found = [
            _board(build_printer(session, name=str(each["name"])).id or 0, **each)
            for each in fleet
        ]
        return boards.printers(session, 1, BotLocale.ENGLISH, found)

    def test_says_first_who_needs_somebody(self, db_session: Session) -> None:
        shown = self._shown(
            db_session,
            {"name": "Ender"},
            {
                "name": "Voron",
                "status": "printing",
                "progress": 0.25,
                "current_job_name": "Vase.gcode",
                "remaining_minutes": 65,
            },
            {"name": "Bambu", "status": "printing", "failure_suspected": True},
            {"name": "K1", "status": "offline"},
            {"name": "Prusa", "pending_operator_release": True},
            {"name": "Ratrig", "status": "paused"},
        )
        assert shown.heading == "6 printers"
        assert [(row.name, row.words, row.figure) for row in shown.rows] == [
            ("Bambu", "<b>May be failing</b>", ""),
            ("Prusa", "<b>Clear the bed</b>", ""),
            ("Ratrig", "<b>Paused</b>", ""),
            ("Voron", "Vase\n1 h 5 min left", "25%"),
            ("Ender", "Free", ""),
            ("K1", "Offline", ""),
        ]

    def test_a_printer_that_prints_again_has_a_free_bed(
        self, db_session: Session
    ) -> None:
        shown = self._shown(
            db_session,
            {"name": "Voron", "status": "printing", "pending_operator_release": True},
        )
        assert shown.rows[0].words == "Printing"

    @pytest.mark.parametrize(
        ("held", "said"),
        [
            ({"maintenance": True}, "In maintenance"),
            ({"drain_mode": True}, "Takes no new prints"),
        ],
        ids=["maintenance", "drained"],
    )
    def test_one_that_takes_no_prints_is_not_free(
        self, db_session: Session, held: dict[str, object], said: str
    ) -> None:
        shown = self._shown(db_session, {"name": "Voron", **held})
        assert shown.rows[0].words == said

    def test_a_long_list_keeps_the_ones_that_need_somebody(
        self, db_session: Session
    ) -> None:
        many = [{"name": f"P{n:02}"} for n in range(59)]
        shown = self._shown(db_session, *many, {"name": "Zed", "status": "error"})
        assert _shown_names(shown)[0] == "Zed"
        assert len(_shown_names(shown)) == boards.LISTED
        assert "And 40 more. Write a printer" in shown.words

    @pytest.mark.parametrize(("printers", "pictured"), [(6, 6), (7, 4)])
    def test_only_the_first_of_many_show_their_camera(
        self, printers: int, pictured: int
    ) -> None:
        fleet = [_board(n, f"P{n}") for n in range(printers)]
        assert len(boards.pictured(boards.arranged(fleet))) == pictured

    def test_a_printer_that_is_off_shows_no_camera(self) -> None:
        fleet = [_board(1, "K1", status="offline"), _board(2, "Voron")]
        shown = boards.pictured(boards.arranged(fleet))
        assert [board.name for board in shown] == ["Voron"]

    def test_names_from_outside_cannot_write_markup(self, db_session: Session) -> None:
        shown = self._shown(
            db_session,
            {"name": "<i>a"},
            {"name": "b", "status": "printing", "current_job_name": "<i>.gcode"},
        )
        written = code(shown)
        assert "<i>" not in written and written.count("&lt;i&gt;") == 2


class TestNamed:
    FLEET = ("Voron", "Voron 2.4", "Ender 3", "Ender 5", "Bambú")

    @pytest.mark.parametrize(
        ("written", "found"),
        [
            ("voron", ["Voron"]),
            (" VORON 2 ", ["Voron 2.4"]),
            ("ender", ["Ender 3", "Ender 5"]),
            ("bambu", ["Bambú"]),
            ("der", []),
        ],
    )
    def test_finds_the_printers_that_are_meant(
        self, written: str, found: list[str]
    ) -> None:
        fleet = [_board(n, name) for n, name in enumerate(self.FLEET, start=1)]
        assert [each.name for each in boards.named(fleet, written)] == found


class TestCard:
    def _card(
        self, session: Session, user: User, printer: Printer, **fields: object
    ) -> messages.ChatMessage:
        board = _board(printer.id or 0, printer.name, **fields)
        return boards.card(session, 1, BotLocale.ENGLISH, user, board)

    def test_the_owner_of_the_printer_can_do_everything(
        self, db_session: Session, printer: Printer
    ) -> None:
        build_printer_camera(db_session, printer.id)
        job = _job(db_session, printer, State.PRINTING)
        build_failure_alert(db_session, job)
        admin = build_user(db_session, superuser=True)
        shown = self._card(
            db_session, admin, printer, status="printing", current_job_id=job.id
        )
        assert _labels(shown) == [
            "Pause",
            "Cancel print",
            "Not a failure",
            "See camera",
            "Refresh",
            "All printers",
        ]

    def test_a_viewer_only_looks(
        self, db_session: Session, ana: User, printer: Printer
    ) -> None:
        grant_printer_role(db_session, ana, printer, PrinterRole.VIEW)
        job = _job(db_session, printer, State.PRINTING)
        shown = self._card(
            db_session, ana, printer, status="printing", current_job_id=job.id
        )
        assert _labels(shown) == ["Refresh", "All printers"]

    def test_the_bed_button_is_about_the_print_on_the_bed(
        self, db_session: Session, printer: Printer
    ) -> None:
        job = _job(
            db_session,
            printer,
            State.COMPLETED,
            operator_gate_state=OperatorGateState.PENDING,
        )
        admin = build_user(db_session, superuser=True)
        shown = self._card(db_session, admin, printer, pending_operator_release=True)
        db_session.commit()
        assert "The bed is waiting to be cleared." in shown.text
        button = db_session.exec(
            select(TelegramButton).where(
                TelegramButton.action == TelegramAction.RELEASE_BED
            )
        ).one()
        assert button.job_id == job.id

    def test_a_bed_left_unsaid_is_not_asked_about_while_it_prints(
        self, db_session: Session, printer: Printer
    ) -> None:
        _job(
            db_session,
            printer,
            State.COMPLETED,
            operator_gate_state=OperatorGateState.PENDING,
        )
        admin = build_user(db_session, superuser=True)
        shown = self._card(db_session, admin, printer, status="printing")
        assert "Bed is empty, next" not in _labels(shown)

    @pytest.mark.parametrize(
        ("status", "action", "says"),
        [
            ("printing", TelegramAction.PAUSE, "Paused"),
            ("paused", TelegramAction.RESUME, "Printing"),
            ("printing", TelegramAction.CANCEL, "Cancelled"),
        ],
    )
    def test_its_title_follows_what_was_just_done(
        self,
        db_session: Session,
        printer: Printer,
        status: str,
        action: TelegramAction,
        says: str,
    ) -> None:
        admin = build_user(db_session, superuser=True)
        board = _board(printer.id or 0, "Voron", status=status)
        shown = boards.card(
            db_session,
            1,
            BotLocale.ENGLISH,
            admin,
            boards.as_asked(board, messages.FOLLOWS[action]),
            just=boards.Just(action, TelegramOutcome.DONE),
            cancelled=action is TelegramAction.CANCEL,
        )
        assert shown.text.startswith(f"<b>Voron</b> · {says}\n")

    def test_says_when_it_ends_in_the_hour_of_the_phone(
        self, db_session: Session, printer: Printer
    ) -> None:
        admin = build_user(db_session, superuser=True)
        shown = self._card(
            db_session,
            admin,
            printer,
            status="printing",
            progress=0.5,
            remaining_minutes=65,
            telemetry={"nozzle_c": 210.4, "bed_c": 60},
        )
        assert "▰▰▰▰▰▰▱▱▱▱▱▱ 50%" in shown.text
        assert '1 h 5 min left · Ends: <tg-time unix="' in shown.text
        assert 'format="t"' in shown.text
        assert "Nozzle 210 °C · Bed 60 °C" in shown.text


class TestQueue:
    def test_numbers_what_waits_up_to_a_limit(self) -> None:
        waiting = [(f"part-{n}<.gcode", "Voron") for n in range(25)]
        shown = boards.queue(BotLocale.ENGLISH, waiting)
        assert "<b>part-0&lt;.gcode</b>" in code(shown)
        assert shown.rows[0].words == "Voron" and len(shown.rows) == 20
        assert shown.words == "And 5 more in PrintStash."

    def test_an_empty_one_says_so(self) -> None:
        assert boards.queue(BotLocale.ENGLISH, []).words == "The queue is empty."
