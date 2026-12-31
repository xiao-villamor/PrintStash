"""A press moves a printer once, as the person who pressed, and never late."""

import asyncio
import json
from datetime import timedelta

import httpx
import pytest
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    AuditLog,
    BotLocale,
    NotificationChannel,
    NotificationEventType,
    OperatorGateState,
    Printer,
    PrinterCamera,
    PrinterPermission,
    PrinterRole,
    PrinterStatus,
    PrintJob,
    PrintJobState,
    TelegramAction,
    TelegramBot,
    TelegramButton,
    TelegramChat,
    TelegramOutcome,
    User,
)
from app.modules.notifications import notifications
from app.modules.telegram import api as bot_api
from app.modules.telegram import messages
from app.modules.telegram.conversation import Conversation
from app.modules.telegram.updates import Update
from tests.factories import (
    a_gcode_artifact,
    build_notification_delivery,
    build_print_job,
    build_printer,
    build_telegram_chat,
    build_telegram_pairing,
    build_user,
    grant_camera_role,
    grant_printer_role,
    jpeg_bytes,
)
from tests.factories.credentials import build_printer_camera
from tests.fakes.telegram_bot import Sent, TelegramWorld
from tests.integration.modules.telegram.conftest import Api, Hear

pytestmark = pytest.mark.asyncio
OK = httpx.Response(200, json={"ok": True})
PHOTO = httpx.Response(
    200, content=jpeg_bytes(), headers={"content-type": "image/jpeg"}
)
KEYS = ["Printers", "Camera", "Queue", "History", "Statistics"]


@pytest.fixture
def ana(db_session: Session) -> User:
    return build_user(db_session, "ana")


@pytest.fixture
def printer(db_session: Session, ana: User) -> Printer:
    printer = build_printer(db_session, name="Voron")
    grant_printer_role(db_session, ana, printer, PrinterRole.CONTROL)
    return printer


@pytest.fixture
def chat(db_session: Session, bot: TelegramBot, ana: User) -> TelegramChat:
    return build_telegram_chat(db_session, ana, chat_id=70)


@pytest.fixture
def job(db_session: Session, printer: Printer) -> PrintJob:
    return build_print_job(
        db_session,
        a_gcode_artifact(db_session, "Vase"),
        printer=printer,
        state=PrintJobState.PRINTING,
        started_at=utcnow(),
    )


def _send(
    session: Session,
    world: TelegramWorld,
    chat: TelegramChat,
    job: PrintJob,
    event: NotificationEventType = NotificationEventType.PRINT_FAILURE_SUSPECTED,
) -> Sent:
    """The notification as its Job would have sent it."""

    context = notifications.build_context(
        session, event, printer_id=job.printer_id, job=job
    )
    delivery = build_notification_delivery(
        session,
        session.get_one(NotificationChannel, chat.channel_id),
        event_type=event,
        printer=session.get_one(Printer, job.printer_id),
        print_job_id=job.id,
        context_json=json.dumps(context),
    )
    notice = messages.notice(session, chat, delivery, context)
    session.commit()
    buttons = [button for row in notice.keyboard for button in row]
    return world.show(chat.chat_id, notice.text, buttons, None)


class TestPress:
    async def test_acts_as_the_person_who_pressed(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        job: PrintJob,
        ana: User,
        printstash: Api,
        hear: Hear,
    ) -> None:
        printstash.answers["/pause"] = OK
        sent = _send(db_session, world, chat, job)
        world.press(sent, "Pause", sender=70)
        await hear()
        assert printstash.calls == [
            ("POST", f"printers/{job.printer_id}/pause", ana.id)
        ]
        assert "Paused by ana." in sent.text and "Resume" in sent.labels
        row = db_session.exec(
            select(AuditLog).where(AuditLog.action == "telegram.pause")
        ).one()
        assert (row.actor_id, row.ip) == (ana.id, "telegram")

    async def test_a_button_pressed_twice_acts_once(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        job: PrintJob,
        printstash: Api,
        hear: Hear,
    ) -> None:
        printstash.answers["/pause"] = OK
        sent = _send(db_session, world, chat, job)
        data = sent.buttons[0]["callback_data"]
        world.press_data(sent, data, sender=70)
        world.press_data(sent, data, sender=70)
        await hear()
        assert len(printstash.writes) == 1
        assert world.toasts[-1].text == ""

    async def test_a_button_somebody_else_pressed_says_so(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        printer: Printer,
        job: PrintJob,
        printstash: Api,
        hear: Hear,
    ) -> None:
        printstash.answers["/pause"] = OK
        bea = build_user(db_session, "bea")
        grant_printer_role(db_session, bea, printer, PrinterRole.CONTROL)
        build_telegram_chat(db_session, bea, chat_id=71)
        group = build_telegram_chat(db_session)
        sent = _send(db_session, world, group, job)
        data = sent.buttons[0]["callback_data"]
        world.press_data(sent, data, sender=70)
        world.press_data(sent, data, sender=71)
        await hear()
        assert len(printstash.writes) == 1
        assert "already changed" in world.toasts[-1].text

    async def test_cancelling_asks_first(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        job: PrintJob,
        printstash: Api,
        hear: Hear,
    ) -> None:
        printstash.answers["/cancel"] = OK
        sent = _send(db_session, world, chat, job)
        world.press(sent, "Cancel print", sender=70)
        await hear()
        assert "It cannot be continued." in sent.text
        assert sent.labels == ["Yes, cancel it", "Back"]
        world.press(sent, "Back", sender=70)
        await hear()
        assert "Pause" in sent.labels and printstash.writes == []
        world.press(sent, "Cancel print", sender=70)
        await hear()
        world.press(sent, "Yes, cancel it", sender=70)
        await hear()
        assert printstash.writes == [f"printers/{job.printer_id}/cancel"]

    async def test_a_confirmation_left_open_does_nothing(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        job: PrintJob,
        printstash: Api,
        hear: Hear,
    ) -> None:
        sent = _send(db_session, world, chat, job)
        world.press(sent, "Cancel print", sender=70)
        await hear()
        button = db_session.exec(
            select(TelegramButton).where(TelegramButton.confirmed)
        ).one()
        button.expires_at = utcnow() - timedelta(seconds=1)
        db_session.commit()
        world.press(sent, "Yes, cancel it", sender=70)
        await hear()
        assert printstash.writes == []
        assert "expired" in world.toasts[-1].text and "Pause" in sent.labels

    async def test_a_press_that_waited_has_to_be_repeated(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        job: PrintJob,
        printstash: Api,
        hear: Hear,
    ) -> None:
        printstash.answers["/pause"] = OK
        sent = _send(db_session, world, chat, job)
        world.press(sent, "Pause", sender=70)
        await hear(late=True)
        assert printstash.writes == [] and "got this late" in world.toasts[-1].text
        world.press(sent, "Pause", sender=70)
        await hear()
        assert len(printstash.writes) == 1

    @pytest.mark.parametrize("sender", [71, 0], ids=["stranger", "nobody"])
    async def test_a_stranger_in_a_group_does_nothing(
        self,
        db_session: Session,
        world: TelegramWorld,
        bot: TelegramBot,
        job: PrintJob,
        printstash: Api,
        hear: Hear,
        sender: int,
    ) -> None:
        group = build_telegram_chat(db_session)
        sent = _send(db_session, world, group, job)
        world.press(sent, "Pause", sender=sender)
        await hear()
        assert printstash.calls == [] and "Link your Telegram" in world.toasts[-1].text

    async def test_a_button_of_another_chat_does_nothing(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        job: PrintJob,
        printstash: Api,
        hear: Hear,
    ) -> None:
        group = build_telegram_chat(db_session)
        data = _send(db_session, world, group, job).buttons[0]["callback_data"]
        world.press_data(world.show(70, "own chat", [], None), data, sender=70)
        await hear()
        assert printstash.calls == [] and "expired" in world.toasts[-1].text

    async def test_a_deactivated_account_does_nothing(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        job: PrintJob,
        ana: User,
        printstash: Api,
        hear: Hear,
    ) -> None:
        sent = _send(db_session, world, chat, job)
        ana.is_active = False
        db_session.commit()
        world.press(sent, "Pause", sender=70)
        await hear()
        assert printstash.calls == []

    async def test_each_person_in_a_group_has_their_own_rights(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        job: PrintJob,
        printer: Printer,
        printstash: Api,
        hear: Hear,
    ) -> None:
        printstash.answers["/pause"] = OK
        ben = build_user(db_session, "ben")
        grant_printer_role(db_session, ben, printer, PrinterRole.PRINT)
        build_telegram_chat(db_session, ben, chat_id=80)
        group = build_telegram_chat(db_session)
        sent = _send(db_session, world, group, job)
        world.press(sent, "Pause", sender=80)
        await hear()
        assert printstash.calls == [] and "permission" in world.toasts[-1].text
        world.press(sent, "Pause", sender=70)
        await hear()
        assert "Paused by ana." in sent.text

    @pytest.mark.parametrize(
        ("answer", "outcome", "toast"),
        [
            (httpx.Response(502, json={"detail": "provider_error"}), None, "does not know"),
            (httpx.ReadTimeout("slow"), None, "does not know"),
            (httpx.Response(409, json={"detail": "active_print_changed"}), TelegramOutcome.REFUSED, "already changed"),
            (httpx.Response(503, json={"detail": "maintenance"}), TelegramOutcome.REFUSED, "maintenance"),
        ],
        ids=["failed", "timeout", "changed", "maintenance"],
    )  # fmt: skip
    async def test_what_the_printer_did_is_never_guessed(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        job: PrintJob,
        printstash: Api,
        hear: Hear,
        answer: httpx.Response | Exception,
        outcome: TelegramOutcome | None,
        toast: str,
    ) -> None:
        printstash.answers["/pause"] = answer
        sent = _send(db_session, world, chat, job)
        world.press(sent, "Pause", sender=70)
        await hear()
        used = db_session.exec(
            select(TelegramButton).where(
                TelegramButton.action == TelegramAction.PAUSE,
                TelegramButton.used_at.is_not(None),
            )
        ).one()
        assert used.outcome is outcome
        assert toast in world.toasts[-1].text
        assert ("does not know" in sent.text) is (outcome is None)

    async def test_a_print_that_needs_a_choice_goes_to_the_web(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        job: PrintJob,
        printstash: Api,
        hear: Hear,
    ) -> None:
        job.state = PrintJobState.FAILED
        db_session.commit()
        printstash.answers["fleet/queue"] = httpx.Response(
            409, json={"detail": {"code": "material_mismatch"}}
        )
        sent = _send(db_session, world, chat, job, NotificationEventType.PRINT_FAILED)
        world.press(sent, "Print again", sender=70)
        await hear()
        world.press(sent, "Yes, print again", sender=70)
        await hear()
        assert "choice you can only make in PrintStash" in world.toasts[-1].text
        assert "Print again" in sent.labels


class TestOldCard:
    """A card left in the chat is about the print it showed, never the next one."""

    async def _next_print(
        self, session: Session, world: TelegramWorld, job: PrintJob, hear: Hear
    ) -> tuple[Sent, PrintJob]:
        """Open a card, then let its print end and another one start."""
        printer = session.get_one(Printer, job.printer_id)
        printer.status = PrinterStatus.PRINTING
        session.commit()
        world.write("/status", sender=70)
        await hear()
        job.state = PrintJobState.COMPLETED
        session.commit()
        other = build_print_job(
            session,
            a_gcode_artifact(session, "Next"),
            printer=printer,
            state=PrintJobState.PRINTING,
            started_at=utcnow(),
        )
        return world.last, other

    async def test_never_asks_to_cancel_the_print_that_came_after(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        job: PrintJob,
        printstash: Api,
        hear: Hear,
    ) -> None:
        printstash.answers["/cancel"] = OK
        card, _other = await self._next_print(db_session, world, job, hear)
        world.press(card, "Cancel print", sender=70)
        await hear()
        assert "already changed" in world.toasts[-1].text
        assert "Yes, cancel it" not in card.labels and printstash.writes == []
        confirmed = select(TelegramButton).where(TelegramButton.confirmed)
        assert db_session.exec(confirmed).all() == []

    async def test_offers_the_new_print_once_it_shows_it(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        job: PrintJob,
        printstash: Api,
        hear: Hear,
    ) -> None:
        printstash.answers["/cancel"] = OK
        card, other = await self._next_print(db_session, world, job, hear)
        for label in ("Cancel print", "Cancel print"):
            world.press(card, label, sender=70)
            await hear()
        confirmed = db_session.exec(
            select(TelegramButton).where(TelegramButton.confirmed)
        ).one()
        assert confirmed.job_id == other.id

    async def test_a_bed_that_prints_again_has_nothing_to_release(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        job: PrintJob,
        printstash: Api,
        hear: Hear,
    ) -> None:
        job.state = PrintJobState.COMPLETED
        job.operator_gate_state = OperatorGateState.PENDING
        db_session.commit()
        event = NotificationEventType.PRINT_COMPLETED
        sent = _send(db_session, world, chat, job, event)
        build_print_job(
            db_session,
            a_gcode_artifact(db_session, "Next"),
            printer=db_session.get_one(Printer, job.printer_id),
            state=PrintJobState.PRINTING,
        )
        label = "Bed is empty, next"
        assert label in sent.labels
        world.press(sent, label, sender=70)
        await hear()
        assert label not in sent.labels and printstash.writes == []


class TestCommands:
    async def test_a_printer_opens_from_the_list(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        job: PrintJob,
        ana: User,
        printstash: Api,
        hear: Hear,
    ) -> None:
        build_printer(db_session, name="Hidden")
        prusa = build_printer(db_session, name="Prusa")
        grant_printer_role(db_session, ana, prusa, PrinterRole.VIEW)
        world.write("/status", sender=70)
        await hear()
        sent = world.last
        assert sent.labels == ["Prusa", "Voron"] and "Hidden" not in sent.text
        world.press(sent, "Voron", sender=70)
        await hear()
        assert sent.labels[-2:] == ["Refresh", "All printers"]
        world.press(sent, "All printers", sender=70)
        await hear()
        assert sent.labels == ["Prusa", "Voron"]

    @pytest.mark.parametrize("said", ["/status", "/estado", "Printers", "impresoras"])
    async def test_one_printer_opens_at_once_in_any_language(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        job: PrintJob,
        hear: Hear,
        said: str,
    ) -> None:
        world.write(said, sender=70)
        await hear()
        assert world.last.plain.startswith("Voron · ")
        assert world.last.labels[-1] == "Refresh"

    @pytest.mark.parametrize("said", ["prusa", "/status Prusa"])
    async def test_a_name_opens_that_printer(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        printer: Printer,
        ana: User,
        hear: Hear,
        said: str,
    ) -> None:
        prusa = build_printer(db_session, name="Prusa")
        grant_printer_role(db_session, ana, prusa, PrinterRole.VIEW)
        world.write(said, sender=70)
        await hear()
        assert world.last.plain.startswith("Prusa · ")

    async def test_the_name_of_a_hidden_printer_opens_nothing(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        printer: Printer,
        hear: Hear,
    ) -> None:
        build_printer(db_session, name="Hidden")
        world.write("hidden", sender=70)
        await hear()
        assert "No printer is called “hidden”." in world.last.text
        assert "None" not in world.last.text and world.last.buttons == []

    @pytest.mark.parametrize("said", ["hello", "/status hello", "<b>"])
    async def test_an_unknown_name_is_said(
        self, world: TelegramWorld, chat: TelegramChat, hear: Hear, said: str
    ) -> None:
        world.write(said, sender=70)
        await hear()
        assert "No printer is called" in world.last.text and world.last.menu == KEYS

    @pytest.mark.parametrize("said", ["/topic nonsense", "/anything", None])
    async def test_what_is_no_command_gets_help(
        self, world: TelegramWorld, chat: TelegramChat, hear: Hear, said: str | None
    ) -> None:
        world.write(said, sender=70)
        await hear()
        assert "I write here when a print ends" in world.last.text

    async def test_a_command_it_does_not_have_is_named(
        self, world: TelegramWorld, chat: TelegramChat, hear: Hear
    ) -> None:
        world.write("/an<y>thing", sender=70)
        await hear()
        assert world.last.text.startswith("I do not know /an&lt;y&gt;thing.")

    async def test_a_name_of_several_printers_offers_them(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        printer: Printer,
        ana: User,
        hear: Hear,
    ) -> None:
        for name in ("Voron XL", "Prusa"):
            other = build_printer(db_session, name=name)
            grant_printer_role(db_session, ana, other, PrinterRole.VIEW)
        world.write("vor", sender=70)
        await hear()
        assert world.last.labels == ["Voron", "Voron XL"]
        world.press(world.last, "Voron XL", sender=70)
        await hear()
        assert world.last.plain.startswith("Voron XL · ")

    async def test_a_group_gets_commands_instead_of_keys(
        self, db_session: Session, world: TelegramWorld, chat: TelegramChat, hear: Hear
    ) -> None:
        group = build_telegram_chat(db_session)
        world.write("/help", sender=70, chat=group.chat_id)
        await hear()
        assert "/status" in world.last.text and world.last.menu == []

    async def test_queue_lists_what_waits(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        printer: Printer,
        hear: Hear,
    ) -> None:
        build_print_job(
            db_session, a_gcode_artifact(db_session, "Hook"), printer=printer
        )
        world.write("/queue", sender=70)
        await hear()
        assert world.last.text.startswith("Queue\n") and "Voron" in world.last.text

    async def test_camera_sends_a_photo_to_who_may_see_it(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        printer: Printer,
        ana: User,
        printstash: Api,
        hear: Hear,
    ) -> None:
        build_printer_camera(db_session, printer.id)
        world.write("/camera", sender=70)
        await hear()
        assert "None of your printers has a camera" in world.last.text
        grant_camera_role(db_session, ana, printer)
        printstash.answers["/snapshot"] = httpx.Response(
            200, content=jpeg_bytes(), headers={"content-type": "image/jpeg"}
        )
        world.write("/camera", sender=70)
        await hear()
        assert world.last.photo == jpeg_bytes()
        assert world.last.plain.startswith("Voron · ")
        assert "See camera" not in world.last.labels

    async def test_several_cameras_come_as_one_album(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        printer: Printer,
        ana: User,
        printstash: Api,
        hear: Hear,
    ) -> None:
        busy = build_printer(db_session, name="Zed", status=PrinterStatus.PRINTING)
        silent = build_printer(db_session, name="Ender")
        hidden = build_printer(db_session, name="Hidden")
        for each in (printer, busy, silent, hidden):
            build_printer_camera(db_session, each.id)
        for each in (busy, silent):
            grant_printer_role(db_session, ana, each, PrinterRole.VIEW)
        for each in (printer, busy, silent):
            grant_camera_role(db_session, ana, each)
        photo = httpx.Response(
            200, content=jpeg_bytes(), headers={"content-type": "image/jpeg"}
        )
        cameras = db_session.exec(select(PrinterCamera)).all()
        for camera in cameras:
            answer = httpx.Response(502) if camera.printer_id == silent.id else photo
            printstash.answers[f"{camera.id}/snapshot"] = answer
        world.write("/camera", sender=70)
        await hear()
        keys, first, second = world.messages
        assert keys.menu == ["Ender", "Voron", "Zed", "Back"]
        assert first.plain.startswith("Zed · Printing")
        assert second.plain == "Voron · Ready" and second.photo is not None

    async def test_a_group_chooses_a_camera_in_the_message(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        printer: Printer,
        ana: User,
        printstash: Api,
        hear: Hear,
    ) -> None:
        prusa = build_printer(db_session, name="Prusa")
        grant_printer_role(db_session, ana, prusa, PrinterRole.VIEW)
        for each in (printer, prusa):
            build_printer_camera(db_session, each.id)
            grant_camera_role(db_session, ana, each)
        printstash.answers["/snapshot"] = httpx.Response(
            200, content=jpeg_bytes(), headers={"content-type": "image/jpeg"}
        )
        group = build_telegram_chat(db_session)
        world.write("/camera", sender=70, chat=group.chat_id)
        await hear()
        assert world.last.labels == ["Prusa", "Voron"]
        assert not any(message.menu for message in world.messages)

    async def test_a_silent_camera_is_said(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        printer: Printer,
        ana: User,
        printstash: Api,
        hear: Hear,
    ) -> None:
        build_printer_camera(db_session, printer.id)
        grant_camera_role(db_session, ana, printer)
        printstash.answers["/snapshot"] = httpx.Response(503)
        world.write("/camera", sender=70)
        await hear()
        assert world.last.text == "The camera did not answer."

    async def test_a_stranger_only_hears_how_to_link(
        self, world: TelegramWorld, chat: TelegramChat, printstash: Api, hear: Hear
    ) -> None:
        world.write("/status", sender=71)
        await hear()
        assert "Link your Telegram" in world.last.text and printstash.calls == []

    async def test_a_group_nobody_linked_gets_no_answer(
        self, world: TelegramWorld, chat: TelegramChat, hear: Hear
    ) -> None:
        world.write("/status", sender=70, chat=-9, title="Elsewhere")
        await hear()
        assert world.messages == []

    async def test_talk_in_a_group_is_not_for_the_bot(
        self, db_session: Session, world: TelegramWorld, chat: TelegramChat, hear: Hear
    ) -> None:
        group = build_telegram_chat(db_session)
        world.write("lunch?", sender=70, chat=group.chat_id)
        await hear()
        assert world.messages == []

    async def test_an_old_command_is_not_answered(
        self, world: TelegramWorld, chat: TelegramChat, hear: Hear
    ) -> None:
        world.write("/status", sender=70, minutes_ago=6)
        await hear()
        assert world.messages == []

    async def test_a_busy_printstash_is_said(
        self, world: TelegramWorld, chat: TelegramChat, printstash: Api, hear: Hear
    ) -> None:
        request = httpx.Request("GET", "http://localhost")
        printstash.answers["fleet/summary"] = httpx.Response(503, request=request)
        world.write("/status", sender=70)
        await hear()
        assert "busy with maintenance" in world.last.text


class TestGroup:
    @pytest.fixture
    def group(self, db_session: Session, chat: TelegramChat) -> TelegramChat:
        return build_telegram_chat(db_session, locale=BotLocale.SPANISH)

    async def test_is_answered_in_its_own_language(
        self, world: TelegramWorld, group: TelegramChat, job: PrintJob, hear: Hear
    ) -> None:
        world.write("/status", sender=70, chat=group.chat_id)
        await hear()
        assert world.last.labels[-1] == "Actualizar"

    async def test_never_gets_keys_it_could_not_use(
        self, world: TelegramWorld, group: TelegramChat, hear: Hear
    ) -> None:
        world.write("/back", sender=70, chat=group.chat_id)
        await hear()
        assert world.last.menu == []

    @pytest.mark.parametrize("asked", ["Prusa", "/camera"])
    async def test_says_when_a_printer_is_not_for_who_asks(
        self,
        db_session: Session,
        world: TelegramWorld,
        group: TelegramChat,
        printer: Printer,
        printstash: Api,
        hear: Hear,
        asked: str,
    ) -> None:
        boss = build_user(db_session, "boss", superuser=True)
        build_telegram_chat(db_session, boss, chat_id=90)
        prusa = build_printer(db_session, name="Prusa")
        for each in (printer, prusa):
            build_printer_camera(db_session, each.id)
        printstash.answers["/snapshot"] = PHOTO
        said = asked if asked.startswith("/") else "/status"
        world.write(said, sender=90, chat=group.chat_id)
        await hear()
        before = world.last.text
        world.press(world.last, "Prusa", sender=70)
        await hear()
        assert "permission" in world.toasts[-1].text and world.last.text == before

    async def test_answers_in_the_topic_it_was_asked_in(
        self, world: TelegramWorld, group: TelegramChat, job: PrintJob, hear: Hear
    ) -> None:
        where = {"is_topic_message": True, "message_thread_id": 42}
        world.write("/status", sender=70, chat=group.chat_id, **where)
        await hear()
        assert world.last.topic_id == 42

    async def test_a_thread_of_replies_is_not_a_topic(
        self, world: TelegramWorld, group: TelegramChat, job: PrintJob, hear: Hear
    ) -> None:
        world.write("/status", sender=70, chat=group.chat_id, message_thread_id=42)
        await hear()
        assert world.last.topic_id is None


class TestCameraKeys:
    @pytest.fixture(autouse=True)
    def printers(
        self,
        db_session: Session,
        chat: TelegramChat,
        ana: User,
        printstash: Api,
    ) -> list[Printer]:
        """Printers whose names are those of keys and commands, two of them equal."""
        printstash.answers["/snapshot"] = PHOTO
        found = []
        for name in ("Back", "Statistics", "/queue", "Twin", "Twin"):
            each = build_printer(db_session, name=name)
            grant_printer_role(db_session, ana, each, PrinterRole.VIEW)
            build_printer_camera(db_session, each.id)
            grant_camera_role(db_session, ana, each)
            found.append(each)
        return found

    async def test_have_a_name_of_their_own(
        self, world: TelegramWorld, hear: Hear
    ) -> None:
        world.write("Camera", sender=70)
        await hear()
        assert world.messages[0].menu == [
            "/queue",
            "Back (2)",
            "Statistics",
            "Twin",
            "Twin (2)",
            "Back",
        ]

    @pytest.mark.parametrize(
        ("key", "opened"),
        [
            ("Back (2)", "Back"),
            ("Statistics", "Statistics"),
            ("/queue", "/queue"),
            ("Twin", "Twin"),
            ("Twin (2)", "Twin"),
        ],
    )
    async def test_open_their_printer(
        self, world: TelegramWorld, hear: Hear, key: str, opened: str
    ) -> None:
        world.write("Camera", sender=70)
        await hear()
        world.write(key, sender=70)
        await hear()
        assert world.last.plain.startswith(f"{opened} · ")
        assert world.last.photo is not None and world.forgotten == ["Camera", key]

    async def test_mean_what_they_say_again_after_going_back(
        self, world: TelegramWorld, hear: Hear
    ) -> None:
        for key in ("Camera", "Back", "/queue"):
            world.write(key, sender=70)
            await hear()
        assert world.last.text == "The queue is empty."

    async def test_leave_when_a_key_of_the_first_menu_is_answered(
        self, world: TelegramWorld, hear: Hear
    ) -> None:
        for key in ("Camera", "History"):
            world.write(key, sender=70)
            await hear()
        assert [message.menu for message in world.messages] == [KEYS, []]

    async def test_stay_after_a_command_in_words(
        self, world: TelegramWorld, hear: Hear
    ) -> None:
        for said in ("Camera", "/history"):
            world.write(said, sender=70)
            await hear()
        assert "Twin (2)" in world.messages[0].menu

    async def test_say_when_the_printer_is_no_longer_theirs(
        self,
        db_session: Session,
        world: TelegramWorld,
        printers: list[Printer],
        ana: User,
        hear: Hear,
    ) -> None:
        world.write("Camera", sender=70)
        await hear()
        row = db_session.exec(
            select(PrinterPermission).where(
                PrinterPermission.printer_id == printers[1].id
            )
        ).one()
        db_session.delete(row)
        db_session.commit()
        world.write("Statistics", sender=70)
        await hear()
        assert "permission" in world.last.text


class TestFastKeys:
    @pytest.fixture
    def together(self, world: TelegramWorld, conversation: Conversation) -> Hear:
        """Answer everything that was pressed at the same time, as the reader does."""

        async def run() -> None:
            found = [Update.model_validate(raw) for raw in await world.updates(None, 0)]
            await asyncio.gather(
                *(conversation.hear(each, late=False) for each in found)
            )
            await world.updates(world.number(), 0)

        return run

    async def test_only_the_last_one_is_answered(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        printer: Printer,
        together: Hear,
    ) -> None:
        for key in ("Statistics", "Camera", "History", "Queue", "Back"):
            world.write(key, sender=70)
        await together()
        assert [message.menu for message in world.messages] == [KEYS]
        assert len(world.forgotten) == 5

    async def test_a_key_pressed_twice_is_answered_once(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        printer: Printer,
        together: Hear,
    ) -> None:
        for _ in range(2):
            world.write("Queue", sender=70)
        await together()
        assert [message.text for message in world.messages] == ["The queue is empty."]


class TestTidyChat:
    async def test_an_answer_takes_the_place_of_the_last(
        self, world: TelegramWorld, chat: TelegramChat, printer: Printer, hear: Hear
    ) -> None:
        notice = world.show(70, "Print completed", [], None)
        for key in ("Printers", "History", "Queue"):
            world.write(key, sender=70)
            await hear()
            assert len(world.messages) == 2
        for key in ("Back", "Printers", "Back"):
            world.write(key, sender=70)
            await hear()
        assert [message.text for message in world.messages] == [
            notice.text,
            "Main menu",
        ]

    async def test_a_group_keeps_what_others_asked_for(
        self, db_session: Session, world: TelegramWorld, chat: TelegramChat, hear: Hear
    ) -> None:
        group = build_telegram_chat(db_session)
        for _ in range(2):
            world.write("/queue", sender=70, chat=group.chat_id)
            await hear()
        assert len(world.messages) == 2

    async def test_a_page_that_cannot_be_deleted_does_not_stop_the_answer(
        self, world: TelegramWorld, chat: TelegramChat, printer: Printer, hear: Hear
    ) -> None:
        world.refuse["deleteMessages"] = (400, "Bad Request: message can't be deleted")
        for key in ("Queue", "History"):
            world.write(key, sender=70)
            await hear()
        assert len(world.messages) == 2


class TestTelegramRefusal:
    async def test_a_page_it_does_not_take_is_said(
        self, world: TelegramWorld, chat: TelegramChat, printer: Printer, hear: Hear
    ) -> None:
        world.refuse["sendRichMessage"] = (400, "Bad Request: RICH_MESSAGE_INVALID")
        world.write("Queue", sender=70)
        await hear()
        assert "could not do it" in world.last.text and world.forgotten == ["Queue"]

    async def test_a_message_waits_as_long_as_it_asks(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        printer: Printer,
        hear: Hear,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        waited: list[float] = []

        async def sleep(seconds: float) -> None:
            waited.append(seconds)
            world.refuse.clear()
            world.retry_after = None

        monkeypatch.setattr(bot_api.asyncio, "sleep", sleep)
        world.refuse["sendRichMessage"] = (429, "Too Many Requests: retry after 7")
        world.retry_after = 7
        world.write("Queue", sender=70)
        await hear()
        assert waited == [7] and world.last.text == "The queue is empty."


class TestKeys:
    @pytest.mark.parametrize("said", ["Queue", "Statistics", "Costs"])
    async def test_change_to_the_language_chosen_since(
        self,
        db_session: Session,
        world: TelegramWorld,
        chat: TelegramChat,
        printer: Printer,
        hear: Hear,
        said: str,
    ) -> None:
        chat.locale = BotLocale.SPANISH
        db_session.commit()
        world.write(said, sender=70)
        await hear()
        keys = [message.menu for message in world.messages if message.menu]
        assert len(keys) == 1 or said == "Statistics"
        assert all("Volver" in each or "Cola" in each for each in keys)

    @pytest.mark.parametrize("said", ["Queue", "Voron"])
    async def test_a_pressed_key_leaves_no_word_behind(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        printer: Printer,
        hear: Hear,
        said: str,
    ) -> None:
        world.write(said, sender=70)
        await hear()
        assert world.forgotten == [said]

    @pytest.mark.parametrize("said", ["/queue", "hello"])
    async def test_what_a_person_wrote_stays(
        self,
        world: TelegramWorld,
        chat: TelegramChat,
        printer: Printer,
        hear: Hear,
        said: str,
    ) -> None:
        world.write(said, sender=70)
        await hear()
        assert world.forgotten == [] and world.messages

    async def test_a_word_that_cannot_be_deleted_is_answered(
        self, world: TelegramWorld, chat: TelegramChat, printer: Printer, hear: Hear
    ) -> None:
        world.refuse["deleteMessage"] = (400, "message can't be deleted")
        world.write("Queue", sender=70)
        await hear()
        assert world.last.text == "The queue is empty."

    async def test_back_brings_the_first_keys(
        self, world: TelegramWorld, chat: TelegramChat, hear: Hear
    ) -> None:
        world.write("Back", sender=70)
        await hear()
        assert world.last.menu == KEYS

    async def test_the_word_of_a_key_in_a_group_is_talk(
        self, db_session: Session, world: TelegramWorld, chat: TelegramChat, hear: Hear
    ) -> None:
        group = build_telegram_chat(db_session)
        world.write("Costs", sender=70, chat=group.chat_id)
        await hear()
        assert world.messages == [] and world.forgotten == []


class TestLinking:
    async def test_start_says_when_nothing_will_arrive(
        self, db_session: Session, world: TelegramWorld, ana: User, hear: Hear
    ) -> None:
        build_telegram_pairing(db_session, ana, code="abc")
        world.write("/start abc", sender=90)
        await hear()
        welcome, printers = world.messages
        assert "Connected as ana." in welcome.text
        assert "Notifications are turned off" in welcome.text
        assert welcome.menu == KEYS
        assert printers.text == "You have no printers in PrintStash."

    async def test_a_wrong_code_links_nothing(
        self, db_session: Session, world: TelegramWorld, ana: User, hear: Hear
    ) -> None:
        world.write("/start nope", sender=90)
        await hear()
        assert "does not work any more" in world.last.text
        assert db_session.exec(select(TelegramChat)).all() == []

    async def test_a_group_that_moves_stays_linked(
        self, db_session: Session, world: TelegramWorld, bot: TelegramBot, hear: Hear
    ) -> None:
        build_telegram_chat(db_session, chat_id=-5)
        world.write(None, sender=70, chat=-5, migrate_to_chat_id=-1005)
        await hear()
        assert db_session.exec(select(TelegramChat.chat_id)).all() == [-1005]
