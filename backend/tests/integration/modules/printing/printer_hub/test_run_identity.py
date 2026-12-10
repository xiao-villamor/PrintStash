"""Run identity tells a reprint of one file apart from the run it repeats.

Provider-neutral reports reconcile to a recorded attempt by filename. When a
provider also names the run (a PrusaLink job counter, a Centauri TaskId, a
Moonraker history job, or the printer-clock start Bambu and Moonraker
report), a recorded attempt that is provably another run is never reused:
a reprint finished while PrintStash was not watching becomes its own
attempt, a repeated terminal report of the same run stays idempotent, and a
row PrintStash just dispatched is not closed by the previous run's report.

The hub also asks for a history read when a printer connects and when one of
its prints ends, so runs the printer finished unseen are recorded from its
own history.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from sqlmodel import Session, col, select

from app.db.models import (
    Printer,
    PrinterHistorySync,
    PrinterProvider,
    PrintJob,
    PrintJobState,
)
from app.db.session import get_session_factory
from app.modules.printing.printer_hub import PrinterHub
from tests.factories import a_gcode_artifact, build_print_job, build_printer

FILE = "cube.gcode"
START = 1_700_000_000


def _tick(hub: PrinterHub, printer: Printer, state: str, **identity: object) -> None:
    progress = 1.0 if state == "complete" else 0.5
    hub._sync_active_job_db(
        printer.id, state, FILE, progress, {"state": state, **identity}
    )


def _recorded_attempts(printer: Printer) -> list[PrintJob]:
    with get_session_factory().session() as session:
        return list(
            session.exec(
                select(PrintJob)
                .where(PrintJob.printer_id == printer.id)
                .order_by(col(PrintJob.id))
            ).all()
        )


def _naive(epoch: float) -> datetime:
    return datetime.fromtimestamp(epoch, tz=UTC).replace(tzinfo=None)


class TestRunId:
    def test_a_reprint_finished_unseen_is_its_own_attempt(
        self, db_session: Session, hub: PrinterHub
    ) -> None:
        printer = build_printer(db_session, provider=PrinterProvider.PRUSALINK)
        _tick(hub, printer, "printing", run_id="41")
        _tick(hub, printer, "complete", run_id="41")

        # PrintStash was stopped while the printer ran the file again; the
        # first report it sees is the finished reprint.
        _tick(hub, printer, "complete", run_id="42")

        jobs = _recorded_attempts(printer)
        assert [(job.provider_job_id, job.state) for job in jobs] == [
            ("41", PrintJobState.COMPLETED),
            ("42", PrintJobState.COMPLETED),
        ]

    def test_a_repeated_finish_of_one_run_stays_idempotent(
        self, db_session: Session, hub: PrinterHub
    ) -> None:
        printer = build_printer(db_session, provider=PrinterProvider.PRUSALINK)
        _tick(hub, printer, "printing", run_id="41")
        _tick(hub, printer, "complete", run_id="41")

        _tick(hub, printer, "complete", run_id="41")

        assert len(_recorded_attempts(printer)) == 1

    def test_the_previous_run_does_not_close_a_new_dispatch(
        self, db_session: Session, hub: PrinterHub
    ) -> None:
        printer = build_printer(db_session, provider=PrinterProvider.PRUSALINK)
        _tick(hub, printer, "printing", run_id="41")
        _tick(hub, printer, "complete", run_id="41")
        artifact = a_gcode_artifact(db_session, "Cube")
        dispatched = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.STARTED,
            source="vault",
            remote_filename=FILE,
        )

        # The printer still shows the last run until the new one starts.
        _tick(hub, printer, "complete", run_id="41")

        db_session.refresh(dispatched)
        assert dispatched.state is PrintJobState.STARTED
        assert dispatched.finished_at is None

    def test_a_run_fills_the_identity_of_the_attempt_it_reconciles_to(
        self, db_session: Session, hub: PrinterHub
    ) -> None:
        printer = build_printer(db_session)
        artifact = a_gcode_artifact(db_session, "Cube")
        dispatched = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.STARTED,
            source="vault",
            remote_filename=FILE,
        )

        _tick(hub, printer, "printing", run_id="00000A", run_started_at=START)

        db_session.refresh(dispatched)
        assert dispatched.state is PrintJobState.PRINTING
        assert (dispatched.provider_job_id, dispatched.provider_started_at) == (
            "00000A",
            _naive(START),
        )


class TestRunStart:
    def test_another_start_is_another_run(
        self, db_session: Session, hub: PrinterHub
    ) -> None:
        printer = build_printer(db_session, provider=PrinterProvider.BAMBU_LAN)
        _tick(hub, printer, "printing", run_started_at=START)
        _tick(hub, printer, "complete", run_started_at=START)

        _tick(hub, printer, "complete", run_started_at=START + 3600)

        assert [job.provider_started_at for job in _recorded_attempts(printer)] == [
            _naive(START),
            _naive(START + 3600),
        ]

    def test_the_same_start_within_rounding_is_the_same_run(
        self, db_session: Session, hub: PrinterHub
    ) -> None:
        printer = build_printer(db_session, provider=PrinterProvider.BAMBU_LAN)
        _tick(hub, printer, "printing", run_started_at=START)
        _tick(hub, printer, "complete", run_started_at=START + 1)

        assert len(_recorded_attempts(printer)) == 1


def _sync_request(printer: Printer) -> PrinterHistorySync | None:
    with get_session_factory().session() as session:
        return session.get(PrinterHistorySync, printer.id)


class TestHistoryRequests:
    def test_a_finished_print_requests_a_history_read(
        self, db_session: Session, hub: PrinterHub
    ) -> None:
        printer = build_printer(db_session)
        _tick(hub, printer, "printing")
        assert _sync_request(printer) is None

        _tick(hub, printer, "complete")

        sync = _sync_request(printer)
        assert sync is not None and sync.requested_at is not None

    def test_a_printer_without_history_requests_nothing(
        self, db_session: Session, hub: PrinterHub
    ) -> None:
        printer = build_printer(db_session, provider=PrinterProvider.PRUSALINK)
        _tick(hub, printer, "printing", run_id="1")
        _tick(hub, printer, "complete", run_id="1")

        assert _sync_request(printer) is None

    def test_a_connection_requests_one_read(
        self, db_session: Session, hub: PrinterHub
    ) -> None:
        printer = build_printer(db_session)

        asyncio.run(hub._request_history_after_connect(printer.id))
        first = _sync_request(printer)
        asyncio.run(hub._request_history_after_connect(printer.id))

        assert first is not None
        assert _sync_request(printer).requested_at == first.requested_at  # type: ignore[union-attr]

        # Losing the connection means the next one reads again.
        asyncio.run(hub._provider_offline(printer.id, "lost"))
        asyncio.run(hub._request_history_after_connect(printer.id))
        assert _sync_request(printer).requested_at > first.requested_at  # type: ignore[union-attr,operator]
