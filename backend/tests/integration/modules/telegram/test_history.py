"""The last prints in a chat, as far as the person who asks may see them."""

from datetime import timedelta

import httpx
import pytest
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    Printer,
    PrinterRole,
    PrintJob,
    PrintJobState,
    PrintReview,
    PrintVerdict,
    TelegramBot,
    TelegramChat,
    User,
)
from app.modules.telegram import history
from tests.factories import (
    a_gcode_artifact,
    build_print_job,
    build_print_photo,
    build_print_review,
    build_printer,
    build_telegram_chat,
    build_user,
    grant_printer_role,
    jpeg_bytes,
)
from tests.fakes.telegram_bot import TelegramWorld
from tests.integration.modules.telegram.conftest import Api, Hear

pytestmark = pytest.mark.asyncio


@pytest.fixture
def ana(db_session: Session) -> User:
    return build_user(db_session, "ana")


@pytest.fixture
def printer(db_session: Session, ana: User) -> Printer:
    printer = build_printer(db_session, name="Voron")
    grant_printer_role(db_session, ana, printer, PrinterRole.PRINT)
    return printer


@pytest.fixture(autouse=True)
def chat(db_session: Session, bot: TelegramBot, ana: User) -> TelegramChat:
    return build_telegram_chat(db_session, ana, chat_id=70)


PHOTO = httpx.Response(
    200, content=jpeg_bytes(), headers={"content-type": "image/jpeg"}
)


def _ended(
    session: Session,
    printer: Printer,
    name: str = "Vase",
    state: PrintJobState = PrintJobState.COMPLETED,
    hours_ago: int = 1,
) -> PrintJob:
    artifact = a_gcode_artifact(session, name)
    artifact.original_filename = f"{name}.gcode"
    return build_print_job(
        session,
        artifact,
        printer=printer,
        state=state,
        actual_duration_s=3900,
        finished_at=utcnow() - timedelta(hours=hours_ago),
    )


async def _open(world: TelegramWorld, hear: Hear) -> None:
    world.write("/history", sender=70)
    await hear()


async def _open_first(world: TelegramWorld, hear: Hear) -> None:
    await _open(world, hear)
    world.press(world.last, "Vase", sender=70)
    await hear()


class TestHistory:
    async def test_says_how_each_print_ended(
        self, db_session: Session, world: TelegramWorld, printer: Printer, hear: Hear
    ) -> None:
        good = _ended(db_session, printer)
        build_print_review(db_session, good, verdict=PrintVerdict.GOOD)
        _ended(db_session, printer, "Hook", PrintJobState.FAILED, hours_ago=2)
        build_print_job(
            db_session,
            a_gcode_artifact(db_session, "Now"),
            printer=printer,
            state=PrintJobState.PRINTING,
        )
        await _open(world, hear)
        text = world.last.plain
        assert "Vase Came out well · " in text and "Hook Failed · " in text
        assert "Voron · 1 h 5 min" in text and "Now" not in text
        assert world.last.labels == ["Vase", "Hook"]

    async def test_turns_its_pages_in_one_message(
        self, db_session: Session, world: TelegramWorld, printer: Printer, hear: Hear
    ) -> None:
        names = [f"P{hours}" for hours in range(history.SHOWN + 1)]
        for hours, name in enumerate(names):
            _ended(db_session, printer, name, hours_ago=hours + 1)
        await _open(world, hear)
        first = [*names[: history.SHOWN], "Older"]
        assert world.last.labels == first
        world.press(world.last, "Older", sender=70)
        await hear()
        assert world.last.labels == [names[-1], "Newer"]
        assert world.last.text.startswith("History · Page 2")
        world.press(world.last, "Newer", sender=70)
        await hear()
        assert world.last.labels == first and len(world.messages) == 1

    async def test_a_print_goes_back_to_the_page_it_was_on(
        self, db_session: Session, world: TelegramWorld, printer: Printer, hear: Hear
    ) -> None:
        for hours in range(history.SHOWN + 1):
            _ended(db_session, printer, f"P{hours}", hours_ago=hours + 1)
        await _open(world, hear)
        for label in ("Older", f"P{history.SHOWN}", "History"):
            world.press(world.last, label, sender=70)
            await hear()
        assert "Page 2" in world.last.text

    async def test_shows_the_photo_or_the_preview_of_each_print(
        self,
        db_session: Session,
        world: TelegramWorld,
        printer: Printer,
        printstash: Api,
        hear: Hear,
    ) -> None:
        photo = build_print_photo(db_session, _ended(db_session, printer))
        hook = _ended(db_session, printer, "Hook", hours_ago=2)
        _ended(db_session, printer, "Bare", hours_ago=3)
        printstash.answers[f"photos/{photo.id}?size=thumbnail"] = PHOTO
        printstash.answers[f"files/{hook.file_id}/thumbnail"] = PHOTO
        await _open(world, hear)
        assert len(world.last.photos) == 2

    async def test_says_when_there_is_nothing(
        self, db_session: Session, world: TelegramWorld, hear: Hear
    ) -> None:
        _ended(db_session, build_printer(db_session, name="Hidden"))
        await _open(world, hear)
        assert world.last.text == "No prints yet." and world.last.labels == []


class TestPastPrint:
    async def test_opens_with_the_photo_of_its_end(
        self,
        db_session: Session,
        world: TelegramWorld,
        printer: Printer,
        printstash: Api,
        hear: Hear,
    ) -> None:
        photo = build_print_photo(db_session, _ended(db_session, printer))
        printstash.answers[f"photos/{photo.id}"] = PHOTO
        await _open_first(world, hear)
        assert world.last.photo == jpeg_bytes() and len(world.messages) == 1
        assert "Voron" in world.last.text

    async def test_a_verdict_leaves_the_photo_where_it_is(
        self,
        db_session: Session,
        world: TelegramWorld,
        printer: Printer,
        printstash: Api,
        hear: Hear,
    ) -> None:
        photo = build_print_photo(db_session, _ended(db_session, printer))
        printstash.answers[f"photos/{photo.id}"] = PHOTO
        await _open_first(world, hear)
        sent = world.uploads
        world.press(world.last, "Came out well", sender=70)
        await hear()
        assert world.last.photo == jpeg_bytes() and world.uploads == sent

    async def test_a_verdict_is_kept(
        self, db_session: Session, world: TelegramWorld, printer: Printer, hear: Hear
    ) -> None:
        job = _ended(db_session, printer)
        await _open_first(world, hear)
        world.press(world.last, "Came out well", sender=70)
        await hear()
        review = db_session.exec(select(PrintReview)).one()
        assert (review.job_id, review.verdict) == (job.id, PrintVerdict.GOOD)
        assert "Finished, came out well" in world.last.plain
        assert "Came out well" not in world.last.labels

    async def test_a_viewer_only_reads(
        self, db_session: Session, world: TelegramWorld, ana: User, hear: Hear
    ) -> None:
        prusa = build_printer(db_session, name="Prusa")
        grant_printer_role(db_session, ana, prusa, PrinterRole.VIEW)
        _ended(db_session, prusa)
        await _open_first(world, hear)
        assert world.last.labels == ["History"]

    async def test_one_that_is_gone_gives_way_to_the_history(
        self, db_session: Session, world: TelegramWorld, printer: Printer, hear: Hear
    ) -> None:
        job = _ended(db_session, printer)
        _ended(db_session, printer, "Hook", hours_ago=2)
        await _open(world, hear)
        job.deleted_at = utcnow()
        db_session.commit()
        world.press(world.last, "Vase", sender=70)
        await hear()
        assert world.last.labels == ["Hook"]
