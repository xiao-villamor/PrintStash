"""How a PrusaLink print ends when the printer only says that a print ended.

PrusaLink drops the job the moment it is over: what is left is a state without a
name or an ID. That state is only a result for a job PrintStash was following.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from printstash_core.printers.prusalink import PrusaLinkClient
from sqlmodel import Session, col, select

from app.db.models import (
    Printer,
    PrinterProvider,
    PrintJob,
    PrintJobState,
)
from app.db.models.types import PROVIDER_JOB_DISAPPEARED
from app.db.session import get_session_factory
from app.db.stored_ids import stored_id
from app.modules.printing import printer_hub
from app.modules.printing.printer_hub import PrinterHub
from tests.fakes.printer_hub import ready_printer

FILE = "cube.gcode"


async def _answer(
    hub: PrinterHub,
    printer: Printer,
    state: str,
    *,
    job_id: int | None = None,
    progress: float = 50.0,
) -> None:
    """Hand the hub what the client makes of the printer's two answers."""
    status = {"printer": {"state": state}}
    job = {}
    if job_id is not None:
        status["job"] = {"id": job_id}
        job = {
            "id": job_id,
            "state": state,
            "progress": progress,
            "file": {"name": FILE, "path": "/usb"},
        }
    await hub._handle_status(
        stored_id(printer),
        PrusaLinkClient._normalize_status(status, job),
        provider=PrinterProvider.PRUSALINK,
    )


def _printer_history(session: Session, printer: Printer) -> list[PrintJob]:
    session.expire_all()
    return list(
        session.exec(
            select(PrintJob)
            .where(PrintJob.printer_id == printer.id)
            .order_by(col(PrintJob.id))
        )
    )


@pytest.fixture
def printer(make_printer) -> Printer:
    return make_printer(provider=PrinterProvider.PRUSALINK)


@pytest.fixture
def later(monkeypatch):
    """Let time pass for the hub without waiting for it."""
    real = printer_hub.utcnow

    def move(by: timedelta) -> None:
        monkeypatch.setattr(printer_hub, "utcnow", lambda: real() + by)

    return move


@pytest.mark.asyncio
class TestEndSeenAfterReconnecting:
    @pytest.mark.parametrize(
        ("state", "outcome", "progress"),
        [
            pytest.param("FINISHED", PrintJobState.COMPLETED, 1.0, id="finished"),
            pytest.param("STOPPED", PrintJobState.CANCELLED, 0.5, id="stopped"),
            pytest.param("ERROR", PrintJobState.FAILED, 0.5, id="error"),
        ],
    )
    async def test_a_short_gap_keeps_the_result(
        self, hub, printer, db_session, state, outcome, progress
    ):
        await _answer(hub, printer, "PRINTING", job_id=7)
        await hub._provider_offline(printer.id, "connection_lost")

        await _answer(hub, printer, state)
        await _answer(hub, printer, "IDLE")

        [job] = _printer_history(db_session, printer)
        assert (job.state, job.progress, job.error) == (outcome, progress, None)
        assert job.finished_at is not None

    async def test_a_restart_of_printstash_keeps_the_result(
        self, hub, printer, db_session
    ):
        await _answer(hub, printer, "PRINTING", job_id=7)

        await _answer(
            PrinterHub(
                hub.bus,
                session_factory=get_session_factory(),
                provider_builder=ready_printer,
            ),
            printer,
            "FINISHED",
        )

        [job] = _printer_history(db_session, printer)
        assert job.state is PrintJobState.COMPLETED

    @pytest.mark.parametrize("state", ["FINISHED", "STOPPED", "ERROR"])
    async def test_a_long_gap_leaves_the_outcome_unknown(
        self, hub, printer, db_session, later, state
    ):
        """Another print could have come and gone meanwhile."""
        await _answer(hub, printer, "PRINTING", job_id=7)
        await hub._provider_offline(printer.id, "connection_lost")
        [job] = _printer_history(db_session, printer)
        job.updated_at -= timedelta(minutes=5)
        db_session.commit()
        later(timedelta(minutes=5))

        await _answer(hub, printer, state)

        [job] = _printer_history(db_session, printer)
        assert job.error == PROVIDER_JOB_DISAPPEARED
        assert job.progress == 0.5
        assert job.finished_at is not None

    async def test_a_slow_print_was_heard_of_until_the_gap(
        self, hub, printer, db_session, later
    ):
        """Its progress can stand still for longer than the gap may last."""
        await _answer(hub, printer, "PRINTING", job_id=7)
        [job] = _printer_history(db_session, printer)
        job.updated_at -= timedelta(hours=1)
        db_session.commit()
        await _answer(hub, printer, "PRINTING", job_id=7)
        await hub._provider_offline(printer.id, "connection_lost")
        later(timedelta(minutes=4))

        await _answer(hub, printer, "FINISHED")

        [job] = _printer_history(db_session, printer)
        assert job.state is PrintJobState.COMPLETED

    async def test_two_open_jobs_share_no_result(
        self, hub, printer, db_session, make_print_job, make_file, make_model
    ):
        for name in ("first.gcode", "second.gcode"):
            make_print_job(
                make_file(make_model(), filename=name),
                printer=printer,
                state=PrintJobState.PRINTING,
            )

        await _answer(hub, printer, "FINISHED")

        assert [job.error for job in _printer_history(db_session, printer)] == [
            PROVIDER_JOB_DISAPPEARED
        ] * 2

    @pytest.mark.parametrize("state", ["FINISHED", "STOPPED", "ERROR"])
    async def test_a_print_started_meanwhile_leaves_the_outcome_unknown(
        self, hub, printer, db_session, make_print_job, make_file, make_model, state
    ):
        """The end can be that of the new print, which no report has shown yet."""
        await _answer(hub, printer, "PRINTING", job_id=7)
        await hub._provider_offline(printer.id, "connection_lost")
        started = make_print_job(
            make_file(make_model(), filename="next.gcode"),
            printer=printer,
            state=PrintJobState.STARTED,
        )

        await _answer(hub, printer, state)

        before, after = _printer_history(db_session, printer)
        assert before.error == PROVIDER_JOB_DISAPPEARED
        assert (after.id, after.state) == (started.id, PrintJobState.STARTED)

    async def test_a_clock_set_back_leaves_the_outcome_unknown(
        self, hub, printer, db_session, later
    ):
        """A gap that ends before it began was measured with two clocks."""
        await _answer(hub, printer, "PRINTING", job_id=7)
        await hub._provider_offline(printer.id, "connection_lost")
        later(timedelta(hours=-1))

        await _answer(hub, printer, "FINISHED")

        [job] = _printer_history(db_session, printer)
        assert job.error == PROVIDER_JOB_DISAPPEARED

    async def test_an_idle_printer_proves_no_result(self, hub, printer, db_session):
        await _answer(hub, printer, "PRINTING", job_id=7)
        await hub._provider_offline(printer.id, "connection_lost")

        await _answer(hub, printer, "IDLE")

        [job] = _printer_history(db_session, printer)
        assert job.error == PROVIDER_JOB_DISAPPEARED

    async def test_attention_leaves_the_print_open(self, hub, printer, db_session):
        """The printer waits for a person and can hold the print meanwhile."""
        await _answer(hub, printer, "PRINTING", job_id=7)
        await hub._provider_offline(printer.id, "connection_lost")

        await _answer(hub, printer, "ATTENTION")

        [job] = _printer_history(db_session, printer)
        assert job.state is PrintJobState.PRINTING


@pytest.fixture
def fail_next_write(hub, monkeypatch):
    """Make the database refuse the next report once, as a locked one does."""
    write = hub._sync_active_job_db

    def arm() -> None:
        def refuse(*_args, **_kwargs):
            monkeypatch.setattr(hub, "_sync_active_job_db", write)
            raise RuntimeError("database is locked")

        monkeypatch.setattr(hub, "_sync_active_job_db", refuse)

    return arm


@pytest.mark.asyncio
class TestEndThatCouldNotBeWritten:
    """The printer repeats its state, so the next report still tells the end."""

    @pytest.mark.parametrize("lost", [True, False], ids=["after-a-gap", "watched"])
    @pytest.mark.parametrize(
        ("state", "outcome"),
        [
            ("FINISHED", PrintJobState.COMPLETED),
            ("STOPPED", PrintJobState.CANCELLED),
            ("ERROR", PrintJobState.FAILED),
        ],
    )
    async def test_is_recorded_from_the_next_report(
        self, hub, printer, db_session, fail_next_write, lost, state, outcome
    ):
        await _answer(hub, printer, "PRINTING", job_id=7)
        if lost:
            await hub._provider_offline(printer.id, "connection_lost")
        fail_next_write()
        await _answer(hub, printer, state)

        await _answer(hub, printer, state)

        [job] = _printer_history(db_session, printer)
        assert (job.state, job.error) == (outcome, None)

    async def test_is_not_replaced_by_the_end_of_a_later_print(
        self, hub, printer, db_session, fail_next_write
    ):
        await _answer(hub, printer, "PRINTING", job_id=7)
        await hub._provider_offline(printer.id, "connection_lost")
        fail_next_write()
        await _answer(hub, printer, "FINISHED")
        fail_next_write()
        await _answer(hub, printer, "PRINTING", job_id=8)

        await _answer(hub, printer, "STOPPED")

        [job] = _printer_history(db_session, printer)
        assert job.state is not PrintJobState.CANCELLED


@pytest.mark.asyncio
class TestErrorAtThePrinter:
    async def test_ends_the_print_it_stopped(self, hub, printer, db_session):
        await _answer(hub, printer, "PRINTING", job_id=7)

        await _answer(hub, printer, "ERROR")

        [job] = _printer_history(db_session, printer)
        assert (job.state, job.progress, job.error) == (
            PrintJobState.FAILED,
            0.5,
            None,
        )

    async def test_stays_one_failure_once_cleared(self, hub, printer, db_session):
        await _answer(hub, printer, "PRINTING", job_id=7)
        await _answer(hub, printer, "ERROR")

        await _answer(hub, printer, "ERROR")
        await _answer(hub, printer, "IDLE")

        [job] = _printer_history(db_session, printer)
        assert (job.state, job.error) == (PrintJobState.FAILED, None)

    async def test_leaves_a_print_the_printer_still_has(self, hub, printer, db_session):
        await _answer(hub, printer, "PRINTING", job_id=7)

        await _answer(hub, printer, "ERROR", job_id=7)

        [job] = _printer_history(db_session, printer)
        assert job.state is PrintJobState.PRINTING

    async def test_on_an_empty_printer_makes_no_job(self, hub, printer, db_session):
        await _answer(hub, printer, "IDLE")

        await _answer(hub, printer, "ERROR")

        assert _printer_history(db_session, printer) == []
