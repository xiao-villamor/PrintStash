"""A printer report lands on the job it is about, and on nothing else.

These cases cover the reports the ordinary print lifecycle never sends: a
restarted process that has to find the running job again, a provider that
reuses its run IDs, a filename two jobs share, a print whose first report is
already its last, a job another writer takes back while the report is being
recorded, and a provisional match that later evidence disproves.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlmodel import Session, col, select, update

from app.core.time import utcnow
from app.db.models import (
    FailureCategory,
    Printer,
    PrinterProvider,
    PrintFailure,
    PrintJob,
    PrintJobState,
)
from app.db.session import get_session_factory
from app.modules.printing import (
    dispatch_leases,
    failure_categories,
    production_attempts,
)
from app.modules.printing.printer_hub import PrinterHub
from tests.factories.protocols import AGcodeArtifact, MakePrinter, MakePrintJob

FILE = "cube.gcode"


def _recorded_on(printer: Printer) -> list[PrintJob]:
    with get_session_factory().session() as session:
        return list(
            session.exec(
                select(PrintJob)
                .where(PrintJob.printer_id == printer.id)
                .order_by(col(PrintJob.id))
            ).all()
        )


@pytest.fixture
def bambu(make_printer: MakePrinter) -> Printer:
    return make_printer(provider=PrinterProvider.BAMBU_LAN)


@pytest.fixture
def running(a_gcode_artifact: AGcodeArtifact, make_print_job: MakePrintJob):
    """A job already observed on the printer, which no process has cached."""

    def _running(printer: Printer, **overrides: Any) -> PrintJob:
        fields: dict[str, Any] = {
            "state": PrintJobState.PRINTING,
            "source": "external",
            "remote_filename": FILE,
            "started_at": utcnow() - timedelta(minutes=5),
            "progress": 0.5,
        }
        return make_print_job(
            a_gcode_artifact("Cube"), printer=printer, **{**fields, **overrides}
        )

    return _running


class TestRestartedProcess:
    def test_a_typed_identity_finds_the_job_under_another_filename(
        self, hub: PrinterHub, bambu: Printer, running
    ) -> None:
        job = running(bambu, external_task_id="task-7", remote_filename="old.gcode")

        hub._sync_active_job_db(
            bambu.id, "complete", FILE, 1.0, {"external_task_id": "task-7"}
        )

        [recorded] = _recorded_on(bambu)
        assert (recorded.id, recorded.state) == (job.id, PrintJobState.COMPLETED)

    def test_a_task_id_continues_the_run_announced_by_its_project(
        self, hub: PrinterHub, bambu: Printer, running
    ) -> None:
        job = running(bambu, external_project_id="project-7")

        hub._sync_active_job_db(
            bambu.id, "printing", FILE, 0.6, {"external_task_id": "task-7"}
        )

        [recorded] = _recorded_on(bambu)
        assert (recorded.id, recorded.external_task_id) == (job.id, "task-7")


class TestReportedState:
    def test_failed_ends_the_running_job(
        self, hub: PrinterHub, make_printer: MakePrinter, running
    ) -> None:
        printer = make_printer()
        running(printer)

        hub._sync_active_job_db(
            printer.id, "failed", FILE, 0.5, {"message": "Heater fault"}
        )

        [recorded] = _recorded_on(printer)
        assert recorded.state is PrintJobState.FAILED
        assert recorded.error == "Heater fault"
        assert recorded.finished_at is not None

    def test_an_unknown_state_only_advances_the_running_job(
        self, hub: PrinterHub, make_printer: MakePrinter, running
    ) -> None:
        printer = make_printer()
        running(printer)

        hub._sync_active_job_db(printer.id, "warming_up", FILE, 0.7, {})

        [recorded] = _recorded_on(printer)
        assert (recorded.state, recorded.progress) == (PrintJobState.PRINTING, 0.7)

    @pytest.mark.parametrize("state", ["failed", "warming_up"])
    def test_a_state_that_proves_no_run_records_none(
        self, hub: PrinterHub, make_printer: MakePrinter, state: str
    ) -> None:
        printer = make_printer()

        assert hub._sync_active_job_db(printer.id, state, FILE, 0.5, {}) is None

        assert _recorded_on(printer) == []

    def test_a_resumed_run_withdraws_its_failure(
        self, hub: PrinterHub, bambu: Printer, running, db_session: Session
    ) -> None:
        job = running(bambu, state=PrintJobState.FAILED, external_task_id="task-7")
        failure_categories.set_failure_category(
            db_session, job.id, FailureCategory.UNKNOWN
        )
        db_session.commit()

        hub._sync_active_job_db(
            bambu.id, "printing", FILE, 0.6, {"external_task_id": "task-7"}
        )

        [recorded] = _recorded_on(bambu)
        assert recorded.state is PrintJobState.PRINTING
        assert db_session.exec(select(PrintFailure)).all() == []


class TestAnotherRun:
    """The filename alone never moves a report onto a job it cannot be about."""

    @pytest.mark.parametrize("cached", [False, True], ids=["restarted", "watching"])
    def test_another_run_id_leaves_the_unfinished_job_alone(
        self, hub: PrinterHub, make_printer: MakePrinter, running, cached: bool
    ) -> None:
        printer = make_printer(provider=PrinterProvider.PRUSALINK)
        job = running(printer, provider_job_id="41")
        if cached:
            hub._sync_active_job_db(printer.id, "printing", FILE, 0.5, {"run_id": "41"})

        hub._sync_active_job_db(printer.id, "complete", FILE, 1.0, {"run_id": "42"})

        first, second = _recorded_on(printer)
        assert (first.id, first.state) == (job.id, PrintJobState.PRINTING)
        assert (second.state, second.provider_job_id) == (PrintJobState.COMPLETED, "42")

    def test_moonraker_does_not_guess_between_two_copies(
        self, hub: PrinterHub, make_printer: MakePrinter, running
    ) -> None:
        printer = make_printer()
        for _ in range(2):
            running(printer, source="vault", state=PrintJobState.STARTED)

        hub._sync_active_job_db(printer.id, "complete", FILE, 1.0, {})

        assert [(job.source, job.state) for job in _recorded_on(printer)] == [
            ("vault", PrintJobState.STARTED),
            ("vault", PrintJobState.STARTED),
            ("external", PrintJobState.COMPLETED),
        ]

    def test_moonraker_does_not_guess_between_two_acknowledged_commands(
        self, hub: PrinterHub, make_printer: MakePrinter, running
    ) -> None:
        printer = make_printer()
        requested = utcnow() - timedelta(minutes=5)
        for _ in range(2):
            running(
                printer,
                source="vault",
                state=PrintJobState.STARTED,
                spool_selection_target="target",
                start_requested_at=requested,
                start_confirmed_at=requested + timedelta(seconds=1),
            )

        hub._sync_active_job_db(
            printer.id,
            "complete",
            FILE,
            1.0,
            {
                "run_id": "00000A",
                "run_started_at": (requested + timedelta(seconds=2))
                .replace(tzinfo=UTC)
                .timestamp(),
            },
        )

        assert [(job.source, job.state) for job in _recorded_on(printer)] == [
            ("vault", PrintJobState.STARTED),
            ("vault", PrintJobState.STARTED),
            ("external", PrintJobState.COMPLETED),
        ]

    def test_bambu_does_not_guess_between_two_recent_starts(
        self, hub: PrinterHub, bambu: Printer, running
    ) -> None:
        for _ in range(2):
            running(
                bambu,
                source="vault",
                state=PrintJobState.STARTED,
                started_at=utcnow() - timedelta(seconds=1),
            )

        hub._sync_active_job_db(
            bambu.id,
            "printing",
            FILE,
            0.1,
            {
                "external_task_id": "task-7",
                "external_gcode_file": f"/cache/{FILE}",
            },
        )

        assert [(job.source, job.state) for job in _recorded_on(bambu)] == [
            ("vault", PrintJobState.STARTED),
            ("vault", PrintJobState.STARTED),
            ("external", PrintJobState.PRINTING),
        ]

    def test_a_task_does_not_revive_an_unknown_outcome_past_the_lease_age(
        self, hub: PrinterHub, bambu: Printer, running
    ) -> None:
        claimed = (
            utcnow() - dispatch_leases.DISPATCH_LEASE_MAX_AGE - timedelta(seconds=1)
        )
        running(
            bambu,
            source="vault",
            state=PrintJobState.FAILED,
            error=dispatch_leases.OUTCOME_UNKNOWN,
            provider_job_id="425809",
            dispatch_claimed_at=claimed,
            finished_at=claimed,
        )

        hub._sync_active_job_db(
            bambu.id, "printing", FILE, 0.1, {"external_subtask_id": "425809"}
        )

        assert [(job.source, job.state) for job in _recorded_on(bambu)] == [
            ("vault", PrintJobState.FAILED),
            ("external", PrintJobState.PRINTING),
        ]

    def test_an_absorbed_duplicate_stays_closed_to_reports(
        self, hub: PrinterHub, make_printer: MakePrinter, running
    ) -> None:
        printer = make_printer()
        absorbed = running(printer, dedupe_absorbed_at=utcnow())

        hub._sync_active_job_db(printer.id, "complete", FILE, 1.0, {})

        first, second = _recorded_on(printer)
        assert (first.id, first.state) == (absorbed.id, PrintJobState.PRINTING)
        assert second.state is PrintJobState.COMPLETED


class TestFinishedJob:
    def test_a_reused_run_id_starts_another_job(
        self, hub: PrinterHub, make_printer: MakePrinter, running
    ) -> None:
        printer = make_printer(provider=PrinterProvider.PRUSALINK)
        finished = running(
            printer,
            state=PrintJobState.COMPLETED,
            finished_at=utcnow(),
            provider_job_id="41",
        )

        hub._sync_active_job_db(printer.id, "printing", FILE, 0.1, {"run_id": "41"})

        first, second = _recorded_on(printer)
        assert (first.id, first.state) == (finished.id, PrintJobState.COMPLETED)
        assert (second.state, second.provider_job_id) == (PrintJobState.PRINTING, "41")

    @pytest.mark.parametrize("provider", list(PrinterProvider), ids=lambda p: p.value)
    def test_the_next_copy_of_the_file_is_recorded_on_its_own_job(
        self,
        hub: PrinterHub,
        make_printer: MakePrinter,
        running,
        provider: PrinterProvider,
    ) -> None:
        printer = make_printer(provider=provider)

        for _ in range(2):
            running(printer, source="vault", state=PrintJobState.STARTED)
            hub._sync_active_job_db(printer.id, "printing", FILE, 0.5, {})
            hub._sync_active_job_db(printer.id, "complete", FILE, 1.0, {})

        assert [(job.source, job.state) for job in _recorded_on(printer)] == [
            ("vault", PrintJobState.COMPLETED),
            ("vault", PrintJobState.COMPLETED),
        ]


class TestUnwatchedRun:
    def test_a_start_first_reported_complete_frees_the_printer(
        self,
        hub: PrinterHub,
        make_printer: MakePrinter,
        running,
        db_session: Session,
    ) -> None:
        printer = make_printer()
        started = running(printer, source="vault", state=PrintJobState.STARTED)
        waiting = running(printer, source="vault", state=PrintJobState.QUEUED)
        assert dispatch_leases.acquire(db_session, printer.id, started.id)
        db_session.commit()

        hub._sync_active_job_db(printer.id, "complete", FILE, 1.0, {})

        assert dispatch_leases.acquire(db_session, printer.id, waiting.id)


class TestConcurrentWriter:
    def test_a_job_requeued_before_the_lock_is_left_alone(
        self, hub: PrinterHub, make_printer: MakePrinter, running, monkeypatch
    ) -> None:
        printer = make_printer()
        running(printer)
        lock_job = production_attempts.lock_job

        def requeued_first(session: Session, job_id: int) -> PrintJob | None:
            session.exec(
                update(PrintJob)
                .where(col(PrintJob.id) == job_id)
                .values(state=PrintJobState.QUEUED)
            )
            session.commit()
            return lock_job(session, job_id)

        monkeypatch.setattr(production_attempts, "lock_job", requeued_first)

        assert hub._sync_active_job_db(printer.id, "complete", FILE, 1.0, {}) is None

        [recorded] = _recorded_on(printer)
        assert recorded.state is PrintJobState.QUEUED
        assert recorded.finished_at is None


class TestProvisionalStart:
    def test_a_run_id_without_its_start_time_is_not_recorded(
        self, hub: PrinterHub, make_printer: MakePrinter, running
    ) -> None:
        printer = make_printer()
        requested = utcnow().replace(tzinfo=None)
        commanded = running(
            printer,
            source="vault",
            state=PrintJobState.STARTED,
            spool_selection_target="target",
            start_requested_at=requested,
            start_confirmed_at=requested,
        )

        result = hub._sync_active_job_db(
            printer.id, "printing", FILE, 0.1, {"run_id": "00000A"}
        )

        assert result is not None
        assert result.pending_start == (commanded.id, requested)
        [recorded] = _recorded_on(printer)
        assert recorded.state is PrintJobState.PRINTING
        assert recorded.provider_job_id is None


class TestDisprovedStart:
    """A run that started before the command cannot be the command's print."""

    REQUESTED = datetime(2026, 1, 2, 3, 4, 5)
    RUN_START = REQUESTED - timedelta(hours=1)

    @pytest.fixture
    def provisional(self, running):
        def _provisional(printer: Printer) -> PrintJob:
            return running(
                printer,
                source="vault",
                spool_selection_target="target",
                start_requested_at=self.REQUESTED,
                start_confirmed_at=self.REQUESTED + timedelta(seconds=1),
            )

        return _provisional

    def _report(self, job: PrintJob) -> dict[str, Any]:
        return {
            "run_id": "00000A",
            "run_started_at": self.RUN_START.replace(tzinfo=UTC).timestamp(),
            "_moonraker_pending_start": (job.id, self.REQUESTED),
        }

    def test_the_command_waits_again_when_the_actual_run_is_unchanged(
        self, hub: PrinterHub, make_printer: MakePrinter, running, provisional
    ) -> None:
        printer = make_printer()
        commanded = provisional(printer)
        actual = running(
            printer, provider_job_id="00000A", provider_started_at=self.RUN_START
        )

        result = hub._sync_active_job_db(
            printer.id, "printing", FILE, 0.5, self._report(commanded)
        )

        assert result is not None and result.active_job_id == actual.id
        waiting, untouched = _recorded_on(printer)
        assert (waiting.state, waiting.progress) == (PrintJobState.STARTED, 0.0)
        assert untouched.updated_at == actual.updated_at

    def test_the_command_waits_again_when_the_actual_run_already_ended(
        self, hub: PrinterHub, make_printer: MakePrinter, running, provisional
    ) -> None:
        printer = make_printer()
        commanded = provisional(printer)
        running(
            printer,
            state=PrintJobState.COMPLETED,
            finished_at=utcnow(),
            provider_job_id="00000A",
            provider_started_at=self.RUN_START,
        )

        result = hub._sync_active_job_db(
            printer.id, "complete", FILE, 1.0, self._report(commanded)
        )

        assert result is None
        waiting, _ended = _recorded_on(printer)
        assert (waiting.state, waiting.progress) == (PrintJobState.STARTED, 0.0)
        assert waiting.started_at == waiting.start_confirmed_at
