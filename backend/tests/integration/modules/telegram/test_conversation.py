"""A press moves a printer once, as the person who pressed, and never late."""

import json
from datetime import timedelta

import httpx
import pytest
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    AuditLog,
    NotificationChannel,
    NotificationEventType,
    Printer,
    PrinterCamera,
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
from app.modules.telegram import messages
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
        assert world.last.menu == KEYS and "Hidden" not in world.last.text

    async def test_anything_else_leaves_the_keys(
        self, world: TelegramWorld, chat: TelegramChat, hear: Hear
    ) -> None:
        world.write("hello", sender=70)
        await hear()
        assert world.last.menu == KEYS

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


class TestKeys:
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
