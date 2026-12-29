"""E2E: a person looks after their prints from Telegram, and nobody else can.

The app, its Jobs, the reader and a Klipper printer are real; the Bot API is a
fake over a loopback socket. When this goes red people away from the printer read
that a print is failing and their buttons do nothing.
"""

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import pytest_asyncio
from sqlmodel import Session, select

from app.bootstrap.telegram import build_reader
from app.core import url_safety
from app.core.time import utcnow
from app.db.models import (
    AuditLog,
    NotificationEventType,
    Printer,
    PrinterRole,
    PrinterStatus,
    PrintJob,
    PrintJobState,
    User,
)
from app.modules.identity.auth import create_access_token
from app.modules.notifications import notification_renderers as renderers
from app.modules.notifications import notifications
from app.modules.storage.storage_backend.runtime import get_backend
from tests.e2e._jobs import settle
from tests.factories import (
    a_gcode_artifact,
    build_print_job,
    build_printer,
    build_user,
    grant_printer_role,
)
from tests.fakes.mock_printer import MockState, create_app
from tests.fakes.server import start_server
from tests.fakes.telegram_bot import TOKEN, USERNAME, TelegramWorld, build_bot_app

BASE = "/api/v1/telegram"
PHONE = 700100
STRANGER = 700999


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[TelegramWorld]:
    world = TelegramWorld()
    server = start_server(build_bot_app(world))
    monkeypatch.setattr(renderers, "TELEGRAM_API_BASE", server.base_url)
    monkeypatch.setattr(url_safety, "is_public_ip", lambda _ip: True)
    try:
        yield world
    finally:
        server.stop()


@pytest_asyncio.fixture
async def listening(
    api: httpx.AsyncClient, world: TelegramWorld
) -> AsyncIterator[None]:
    from app.main import app

    reader = build_reader(app)
    app.state.telegram_reader = reader
    reader.start()
    try:
        yield
    finally:
        await reader.stop()
        del app.state.telegram_reader


async def until[T](look: Callable[[], T]) -> T:
    """Wait for the reader, which answers on this loop and in threads."""
    for _ in range(500):
        found = look()
        if found:
            return found
        await asyncio.sleep(0.02)
    raise AssertionError("nothing happened in Telegram")


@dataclass
class Workshop:
    printer: Printer
    job: PrintJob
    device: MockState


@pytest.fixture
def workshop(e2e_db: Session) -> Iterator[Workshop]:
    emulator, device = create_app(print_seconds=600)
    device.start("vase.gcode")
    server = start_server(emulator)
    printer = build_printer(
        e2e_db,
        name="Voron",
        moonraker_url=server.base_url,
        status=PrinterStatus.PRINTING,
    )
    artifact = a_gcode_artifact(e2e_db, "Vase <1>")
    get_backend().write_bytes(b"G28\n", artifact.path)
    job = build_print_job(
        e2e_db,
        artifact,
        printer=printer,
        state=PrintJobState.PRINTING,
        started_at=utcnow(),
    )
    try:
        yield Workshop(printer, job, device)
    finally:
        server.stop()


async def _pair(
    api: httpx.AsyncClient, headers: dict[str, str], world: TelegramWorld
) -> dict[str, object]:
    created = await api.post(
        f"{BASE}/pairings", headers=headers, json={"kind": "person", "locale": "es"}
    )
    assert created.status_code == 201, created.text
    url = urlsplit(created.json()["url"])
    assert (url.netloc, url.path) == ("t.me", f"/{USERNAME}")
    world.write(f"/start {parse_qs(url.query)['start'][0]}", sender=PHONE)
    return created.json()


async def _use_bot(api: httpx.AsyncClient, admin: dict[str, str]) -> None:
    saved = await api.put(
        f"{BASE}/bot", headers=admin, json={"token": TOKEN, "locale": "en"}
    )
    assert saved.status_code == 200, saved.text


def _tell(session: Session, event: NotificationEventType, workshop: Workshop) -> None:
    job = session.get_one(PrintJob, workshop.job.id, populate_existing=True)
    notifications.enqueue_for_event(
        session, event, printer_id=workshop.printer.id, job=job
    )
    session.commit()
    settle()


@pytest.mark.asyncio
@pytest.mark.usefixtures("listening")
class TestTelegramBot:
    async def test_a_person_runs_a_print_from_telegram(
        self,
        api: httpx.AsyncClient,
        superuser_headers: dict[str, str],
        e2e_db: Session,
        world: TelegramWorld,
        workshop: Workshop,
    ) -> None:
        await _use_bot(api, superuser_headers)
        pairing = await _pair(api, superuser_headers, world)
        await until(lambda: world.messages)
        assert "Conectado como e2e-admin" in world.last.text
        state = await api.get(
            f"{BASE}/pairings/{pairing['id']}", headers=superuser_headers
        )
        assert state.json() == {"state": "linked"}

        _tell(e2e_db, NotificationEventType.PRINT_FAILURE_SUSPECTED, workshop)
        warning = world.last
        assert "La impresión puede estar fallando" in warning.text
        world.press(warning, "Pausar", sender=PHONE)
        await until(lambda: "Pausada por e2e-admin." in warning.text)
        assert [each["command"] for each in workshop.device.received] == ["pause"]
        assert "Reanudar" in warning.labels

        job = e2e_db.get_one(PrintJob, workshop.job.id, populate_existing=True)
        job.state = PrintJobState.COMPLETED
        job.finished_at = utcnow()
        e2e_db.commit()
        _tell(e2e_db, NotificationEventType.PRINT_COMPLETED, workshop)
        done = world.last
        assert done.labels == ["Salió bien", "Salió mal", "Reimprimir"]
        world.press(done, "Salió bien", sender=PHONE)
        await until(lambda: "salió bien" in done.text)
        review = await api.get(
            f"/api/v1/printers/{workshop.printer.id}/jobs",
            params={"job_id": job.id},
            headers=superuser_headers,
        )
        assert review.json()[0]["review"]["verdict"] == "good"

        world.press(done, "Reimprimir", sender=PHONE)
        await until(lambda: "Sí, reimprimir" in done.labels)
        world.press(done, "Sí, reimprimir", sender=PHONE)
        await until(lambda: "Añadida a la cola" in done.text)
        queued = e2e_db.exec(
            select(PrintJob).where(PrintJob.state == PrintJobState.QUEUED)
        ).one()
        assert (queued.file_id, queued.printer_id) == (job.file_id, job.printer_id)
        assert "Reimprimir" not in done.labels
        audited = e2e_db.exec(
            select(AuditLog.action)
            .where(AuditLog.action.startswith("telegram."), AuditLog.ip == "telegram")
            .order_by(AuditLog.id)
        ).all()
        assert audited == [
            "telegram.pause",
            "telegram.review_good",
            "telegram.reprint",
        ]

    async def test_nobody_without_control_moves_a_printer(
        self,
        api: httpx.AsyncClient,
        superuser_headers: dict[str, str],
        e2e_db: Session,
        world: TelegramWorld,
        workshop: Workshop,
    ) -> None:
        await _use_bot(api, superuser_headers)
        helper: User = build_user(e2e_db, "helper")
        grant = grant_printer_role(
            e2e_db, helper, workshop.printer, PrinterRole.CONTROL
        )
        token = create_access_token(helper.id, helper.username, "write")
        await _pair(api, {"Authorization": f"Bearer {token}"}, world)
        await until(lambda: world.messages)
        _tell(e2e_db, NotificationEventType.PRINT_FAILURE_SUSPECTED, workshop)
        warning = world.last

        world.press(warning, "Pausar", sender=STRANGER)
        await until(lambda: world.toasts)
        assert "Link your Telegram" in world.toasts[-1].text

        grant.role = PrinterRole.VIEW
        e2e_db.add(grant)
        e2e_db.commit()
        world.press(warning, "Pausar", sender=PHONE)
        await until(lambda: len(world.toasts) == 2)
        assert world.toasts[-1].text == "No tienes permiso para esto."
        assert workshop.device.received == []
