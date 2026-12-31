"""One physical print is one completed attempt, whatever went wrong around it.

Before a start is sent, the job keeps the newest run its printer named. These
cases print one file twice on an emulated printer: yesterday, unknown to
PrintStash, and today through PrintStash. They vary the printer's clock, the
spool plan, whether anyone watched, what happened to the answer, and when the
printer's history arrives.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from printstash_core.printers import LastRun, ProviderError, ProviderRun, RunOutcome
from printstash_core.printers.models import MoonrakerConfig
from printstash_core.printers.moonraker import MoonrakerClient
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    DispatchResolution,
    File,
    Printer,
    PrinterDispatchLease,
    PrinterProvider,
    PrinterStatus,
    PrintJob,
    PrintJobState,
)
from app.db.models.production_attempts import ProductionAttempt
from app.db.session import get_session_factory
from app.modules.printing import dispatch_leases, fleet, job_import, start_evidence
from app.modules.printing.printer_hub import PrinterHub
from tests.factories import (
    a_gcode_artifact,
    build_print_job,
    build_printer,
    build_user,
)
from tests.fakes.printer_hub import build_hub

FILE = "cube.gcode"
LENGTH = timedelta(minutes=40)
YESTERDAY = "00000A"
TODAY = "00000B"

CLOCKS = {
    "right": timedelta(0),
    "slow-20s": timedelta(seconds=-20),
    "slow-1min": timedelta(minutes=-1),
    "slow-6h": timedelta(hours=-6),
    "fast-1min": timedelta(minutes=1),
    "fast-6h": timedelta(hours=6),
}
VERIFIED_SPOOL = f"spoolman-target-e{'a' * 32}-v1"


@dataclass
class Machine:
    """A Moonraker printer: its clock error, its runs and what it reports."""

    printer_id: int
    clock: timedelta
    hub: PrinterHub = field(default_factory=build_hub)
    runs: dict[str, datetime] = field(default_factory=dict)

    def start(self, run_id: str, at: datetime) -> None:
        self.runs[run_id] = at + self.clock

    def last_run(self) -> LastRun:
        run_id, started_at = list(self.runs.items())[-1]
        return LastRun("complete", FILE, run_id, _epoch(started_at))

    def report(self, state: str, run_id: str, elapsed: timedelta) -> None:
        self.hub._sync_active_job_db(
            self.printer_id,
            state,
            FILE,
            1.0 if state == "complete" else 0.5,
            {
                "state": state,
                "run_id": run_id,
                "run_started_at": _epoch(self.runs[run_id]),
                "total_duration": elapsed.total_seconds(),
                "filament_used": 1000.0,
            },
        )

    def import_history(self, *, leave_out: str | None = None) -> None:
        """Read every finished run; ``leave_out`` names one still printing."""
        runs = [
            ProviderRun(
                filename=FILE,
                outcome=RunOutcome.COMPLETED,
                status="completed",
                run_id=run_id,
                started_at=started_at.replace(tzinfo=UTC),
                finished_at=(started_at + LENGTH).replace(tzinfo=UTC),
                filament_used_mm=1000.0,
            )
            for run_id, started_at in self.runs.items()
            if run_id != leave_out
        ]
        with get_session_factory().scoped_session() as session:
            job_import.import_runs(session, printer_id=self.printer_id, runs=runs)

    def restart_server(self) -> None:
        self.hub = build_hub()


def _epoch(moment: datetime) -> float:
    return moment.replace(tzinfo=UTC).timestamp()


def _now() -> datetime:
    return utcnow().replace(tzinfo=None)


def _dispatch(
    session: Session,
    machine: Machine,
    artifact: File,
    *,
    evidence: bool = True,
    verified_spool: bool = False,
) -> tuple[PrintJob, datetime]:
    """Send a start through the real fence, and let the printer obey it."""
    job = build_print_job(
        session,
        artifact,
        printer=session.get_one(Printer, machine.printer_id),
        state=PrintJobState.UPLOADING,
        source="vault",
        remote_filename=FILE,
        dispatch_claimed_at=_now(),
        dispatch_attempts=1,
    )
    assert job.id is not None
    assert dispatch_leases.acquire(session, machine.printer_id, job.id)
    session.commit()
    requested = dispatch_leases.begin_start(
        dispatch_leases.DispatchAttempt.of(job),
        last_run=machine.last_run() if evidence else None,
    )
    machine.start(TODAY, _now())
    session.refresh(job)
    if verified_spool:
        job.spool_id, job.spool_selection_target = 1, VERIFIED_SPOOL
        session.commit()
    return job, requested


def _lose_the_answer(session: Session, job: PrintJob) -> None:
    """The request fails without an answer. A report that came first wins."""
    session.refresh(job)
    attempt = dispatch_leases.DispatchAttempt.of(job)
    dispatch_leases.fail(session, attempt, dispatch_leases.OUTCOME_UNKNOWN)
    session.commit()


def _say_it_printed(session: Session, job: PrintJob) -> None:
    operator = build_user(session, "operator")
    fleet.resolve_dispatch(session, job, DispatchResolution.PRINTED, operator)


def _let_the_print_run(session: Session, machine: Machine) -> None:
    """Move everything that has happened so far one print length into the past."""
    machine.runs = {run: at - LENGTH for run, at in machine.runs.items()}
    session.expire_all()
    for row in (
        *session.exec(select(PrintJob)),
        *session.exec(select(ProductionAttempt)),
        *session.exec(select(PrinterDispatchLease)),
    ):
        for name in type(row).model_fields:
            value = getattr(row, name)
            if isinstance(value, datetime):
                setattr(row, name, value - LENGTH)
        if isinstance(row, PrintJob) and row.last_run_before_start is not None:
            before = dict(row.last_run_before_start)
            before["started_at"] -= LENGTH.total_seconds()
            row.last_run_before_start = before
        session.add(row)
    session.commit()


def _completed(session: Session) -> list[ProductionAttempt]:
    session.expire_all()
    return list(
        session.exec(
            select(ProductionAttempt)
            .where(ProductionAttempt.state == PrintJobState.COMPLETED)
            .order_by(col(ProductionAttempt.id))
        ).all()
    )


@pytest.fixture
def artifact(db_session: Session) -> File:
    return a_gcode_artifact(db_session, "Cube", filename=FILE)


def _machine(session: Session, clock: timedelta = timedelta(0)) -> Machine:
    printer = build_printer(
        session, provider=PrinterProvider.MOONRAKER, status=PrinterStatus.READY
    )
    assert printer.id is not None
    machine = Machine(printer.id, clock)
    machine.start(YESTERDAY, _now() - timedelta(days=1))
    return machine


class TestEveryPrintIsCountedOnce:
    @pytest.mark.parametrize("first", ["history", "live", "history-while-pending"])
    @pytest.mark.parametrize("answer", ["received", "late", "lost", "lost-then-closed"])
    @pytest.mark.parametrize("verified_spool", [False, True], ids=["plain", "spool"])
    @pytest.mark.parametrize("seen", [True, False], ids=["seen", "unseen"])
    @pytest.mark.parametrize("clock", CLOCKS)
    def test_two_prints_are_two_completed_attempts(
        self,
        db_session: Session,
        artifact: File,
        clock: str,
        seen: bool,
        verified_spool: bool,
        answer: str,
        first: str,
    ) -> None:
        machine = _machine(db_session, CLOCKS[clock])
        job, requested = _dispatch(
            db_session, machine, artifact, verified_spool=verified_spool
        )
        job_id = job.id
        assert job_id is not None

        def confirm() -> None:
            dispatch_leases.confirm_start(db_session, job_id, requested)
            db_session.commit()

        machine.report("complete", YESTERDAY, LENGTH)
        if first == "history-while-pending":
            machine.import_history(leave_out=TODAY)
            db_session.refresh(job)
            assert job.state is PrintJobState.UPLOADING
            assert db_session.get(PrinterDispatchLease, machine.printer_id)
        if answer == "received":
            confirm()
            machine.report("complete", YESTERDAY, LENGTH)
        if seen:
            machine.report("printing", TODAY, timedelta(seconds=2))
        if answer == "late":
            confirm()
        if answer.startswith("lost"):
            _lose_the_answer(db_session, job)
        if seen:
            machine.report("printing", TODAY, timedelta(seconds=30))
        else:
            machine.restart_server()

        _let_the_print_run(db_session, machine)
        db_session.refresh(job)
        if answer == "lost-then-closed" and job.error:
            _say_it_printed(db_session, job)
        steps = [
            machine.import_history,
            lambda: machine.report("complete", TODAY, LENGTH),
        ]
        for step in steps if first == "history" else reversed(steps):
            step()
        machine.report("complete", TODAY, LENGTH)
        machine.import_history()

        db_session.refresh(job)
        assert (job.state, job.provider_job_id) == (PrintJobState.COMPLETED, TODAY)
        assert sorted(row.provider_job_id or "" for row in _completed(db_session)) == [
            YESTERDAY,
            TODAY,
        ]
        assert db_session.get(PrinterDispatchLease, machine.printer_id) is None

    @pytest.mark.parametrize("verified_spool", [False, True], ids=["plain", "spool"])
    @pytest.mark.parametrize("seen", [True, False], ids=["seen", "unseen"])
    def test_a_clock_set_back_between_two_prints_adds_no_attempt(
        self, db_session: Session, artifact: File, seen: bool, verified_spool: bool
    ) -> None:
        """Its host booted without the time, so today's print looks the older one."""
        machine = _machine(db_session)
        machine.clock = -timedelta(days=3)
        job, requested = _dispatch(
            db_session, machine, artifact, verified_spool=verified_spool
        )
        assert job.id is not None
        dispatch_leases.confirm_start(db_session, job.id, requested)
        db_session.commit()
        if seen:
            machine.report("printing", TODAY, timedelta(seconds=30))

        _let_the_print_run(db_session, machine)
        machine.import_history()

        db_session.refresh(job)
        assert (job.state, job.provider_job_id) == (PrintJobState.COMPLETED, TODAY)
        assert sorted(row.provider_job_id or "" for row in _completed(db_session)) == [
            YESTERDAY,
            TODAY,
        ]

    def test_a_finished_run_in_history_settles_a_pending_start(
        self, db_session: Session, artifact: File
    ) -> None:
        """The server stopped before the answer, and the print is over."""
        machine = _machine(db_session, CLOCKS["slow-6h"])
        job, requested = _dispatch(db_session, machine, artifact)
        assert job.id is not None

        machine.import_history()

        assert not dispatch_leases.confirm_start(db_session, job.id, requested)
        assert {row.provider_job_id for row in _completed(db_session)} == {
            YESTERDAY,
            TODAY,
        }
        db_session.refresh(job)
        assert job.provider_job_id == TODAY

    @pytest.mark.parametrize("answer", ["pending", "received"])
    def test_a_late_progress_report_of_the_known_run_is_old(
        self, db_session: Session, artifact: File, answer: str
    ) -> None:
        machine = _machine(db_session)
        job, requested = _dispatch(db_session, machine, artifact)
        if answer == "received":
            assert job.id is not None
            dispatch_leases.confirm_start(db_session, job.id, requested)
            db_session.commit()

        machine.report("printing", YESTERDAY, LENGTH)
        machine.report("complete", YESTERDAY, LENGTH)

        db_session.refresh(job)
        assert (job.finished_at, job.provider_job_id) == (None, None)

    def test_a_closed_job_does_not_take_a_print_of_another_day(
        self, db_session: Session, artifact: File
    ) -> None:
        """Its own run was deleted from the printer before the next sync."""
        machine = _machine(db_session)
        job, _requested = _dispatch(db_session, machine, artifact)
        _lose_the_answer(db_session, job)
        _let_the_print_run(db_session, machine)
        db_session.refresh(job)
        _say_it_printed(db_session, job)
        del machine.runs[TODAY]
        machine.start("00000C", _now() + timedelta(days=21))

        machine.import_history()

        assert [row.provider_job_id for row in _completed(db_session)] == [
            None,
            YESTERDAY,
            "00000C",
        ]

    def test_a_reserved_spool_takes_no_print_of_another_day(
        self, db_session: Session, artifact: File
    ) -> None:
        """Its own run was deleted from the printer before the next sync."""
        machine = _machine(db_session)
        job, requested = _dispatch(db_session, machine, artifact, verified_spool=True)
        assert job.id is not None
        dispatch_leases.confirm_start(db_session, job.id, requested)
        db_session.commit()
        _let_the_print_run(db_session, machine)
        del machine.runs[TODAY]
        machine.start("00000C", _now() + timedelta(days=2))

        machine.import_history()

        db_session.refresh(job)
        assert job.provider_job_id is None
        assert job.state is not PrintJobState.COMPLETED

    def test_a_clock_ahead_of_the_print_does_not_stop_the_sync(
        self, db_session: Session, artifact: File
    ) -> None:
        """The sync reads only the runs after the last one it has read."""
        machine = _machine(db_session, CLOCKS["fast-6h"])
        machine.import_history()
        job, requested = _dispatch(db_session, machine, artifact)
        assert job.id is not None
        dispatch_leases.confirm_start(db_session, job.id, requested)
        db_session.commit()
        machine.report("printing", TODAY, timedelta(seconds=30))
        _let_the_print_run(db_session, machine)
        machine.report("complete", TODAY, LENGTH)

        machine.import_history(leave_out=YESTERDAY)

        assert [row.provider_job_id for row in _completed(db_session)] == [
            YESTERDAY,
            TODAY,
        ]

    def test_a_clock_more_than_a_day_ahead_follows_the_print_it_reports(
        self, db_session: Session, artifact: File
    ) -> None:
        machine = _machine(db_session, timedelta(hours=25))
        job, requested = _dispatch(db_session, machine, artifact)
        assert job.id is not None
        dispatch_leases.confirm_start(db_session, job.id, requested)
        db_session.commit()

        machine.report("printing", TODAY, timedelta(seconds=5))
        machine.report("complete", TODAY, LENGTH)

        db_session.refresh(job)
        assert (job.state, job.provider_job_id) == (PrintJobState.COMPLETED, TODAY)
        assert [row.job_id for row in _completed(db_session)] == [job.id]


class TestThePrinterDidNotSay:
    """The printer gave no last run, so the end of the print decides."""

    @pytest.mark.parametrize("first", ["history", "live"])
    @pytest.mark.parametrize("answer", ["received", "lost", "lost-then-closed"])
    @pytest.mark.parametrize("clock", ["right", "slow-20s", "slow-1min", "fast-1min"])
    def test_an_unseen_print_is_counted_once(
        self, db_session: Session, artifact: File, clock: str, answer: str, first: str
    ) -> None:
        machine = _machine(db_session, CLOCKS[clock])
        job, requested = _dispatch(db_session, machine, artifact, evidence=False)
        assert job.id is not None
        if answer == "received":
            dispatch_leases.confirm_start(db_session, job.id, requested)
        else:
            _lose_the_answer(db_session, job)
        db_session.commit()
        _let_the_print_run(db_session, machine)
        db_session.refresh(job)
        if answer == "lost-then-closed":
            _say_it_printed(db_session, job)

        if first == "history":
            machine.import_history()
        machine.report("complete", TODAY, LENGTH)
        machine.import_history()

        assert sorted(row.provider_job_id or "" for row in _completed(db_session)) == [
            YESTERDAY,
            TODAY,
        ]

    @pytest.mark.parametrize("command_sent", [True, False])
    def test_an_older_run_in_the_history_leaves_a_direct_send_open(
        self, db_session: Session, artifact: File, command_sent: bool
    ) -> None:
        machine = _machine(db_session)
        job = build_print_job(
            db_session,
            artifact,
            printer=db_session.get_one(Printer, machine.printer_id),
            state=PrintJobState.UPLOADING,
            source="vault",
            remote_filename=FILE,
            start_requested_at=_now() if command_sent else None,
        )
        assert job.id is not None
        assert dispatch_leases.acquire(db_session, machine.printer_id, job.id)
        db_session.commit()

        machine.import_history()

        db_session.expire_all()
        assert job.state is PrintJobState.UPLOADING
        lease = db_session.get_one(PrinterDispatchLease, machine.printer_id)
        assert lease.job_id == job.id
        assert [row.provider_job_id for row in _completed(db_session)] == [YESTERDAY]

    @pytest.mark.parametrize("seconds", [10, 25, 60, 74])
    def test_a_print_that_ended_just_before_the_start_is_not_its_result(
        self, db_session: Session, artifact: File, seconds: int
    ) -> None:
        """Someone cancels a first layer at the printer and sends the file again."""
        machine = _machine(db_session)
        began = _now() - timedelta(seconds=seconds)
        job, _requested = _dispatch(db_session, machine, artifact, evidence=False)
        _lose_the_answer(db_session, job)

        with get_session_factory().scoped_session() as session:
            job_import.import_runs(
                session,
                printer_id=machine.printer_id,
                runs=[
                    ProviderRun(
                        filename=FILE,
                        outcome=RunOutcome.CANCELLED,
                        status="cancelled",
                        run_id="first-layer",
                        started_at=began.replace(tzinfo=UTC),
                        finished_at=(began + timedelta(seconds=seconds / 2)).replace(
                            tzinfo=UTC
                        ),
                    )
                ],
            )

        db_session.refresh(job)
        assert (job.state, job.provider_job_id) == (PrintJobState.FAILED, None)
        lease = db_session.get_one(PrinterDispatchLease, machine.printer_id)
        assert lease.job_id == job.id

    def test_an_older_run_imported_later_does_not_hide_the_closed_job(
        self, db_session: Session, artifact: File
    ) -> None:
        machine = _machine(db_session)
        job, _requested = _dispatch(db_session, machine, artifact, evidence=False)
        machine.import_history(leave_out=TODAY)
        _lose_the_answer(db_session, job)
        _let_the_print_run(db_session, machine)
        db_session.refresh(job)
        _say_it_printed(db_session, job)

        machine.report("complete", TODAY, LENGTH)

        assert {row.job_id for row in _completed(db_session)} >= {job.id}
        assert len(_completed(db_session)) == 2

    @pytest.mark.parametrize("answer", ["pending", "lost"])
    @pytest.mark.parametrize("known", ["nothing", "state"])
    def test_a_fast_clock_does_not_turn_an_old_run_into_the_start(
        self, db_session: Session, artifact: File, known: str, answer: str
    ) -> None:
        """The start is printing, and the old run seems to follow the command."""
        machine = _machine(db_session, CLOCKS["fast-6h"])
        machine.start(YESTERDAY, _now() - timedelta(hours=2))
        if known == "state":
            machine.last_run = lambda: LastRun("complete", FILE)  # type: ignore[method-assign]
        job, _requested = _dispatch(
            db_session, machine, artifact, evidence=known == "state"
        )
        if answer == "lost":
            _lose_the_answer(db_session, job)

        machine.import_history(leave_out=TODAY)

        db_session.refresh(job)
        assert (job.provider_job_id, job.state) == (
            None,
            PrintJobState.UPLOADING if answer == "pending" else PrintJobState.FAILED,
        )
        lease = db_session.get_one(PrinterDispatchLease, machine.printer_id)
        assert lease.job_id == job.id

    def test_a_job_closed_by_hand_does_not_swallow_the_next_print(
        self, db_session: Session, artifact: File
    ) -> None:
        """The earlier job never learned which run was its own."""
        machine = _machine(db_session)
        yesterday = _now() - timedelta(days=1)
        build_print_job(
            db_session,
            artifact,
            printer=db_session.get_one(Printer, machine.printer_id),
            state=PrintJobState.COMPLETED,
            source="vault",
            remote_filename=FILE,
            started_at=yesterday,
            finished_at=yesterday + LENGTH,
        )
        machine.start(TODAY, _now() - LENGTH)

        machine.report("complete", TODAY, LENGTH)

        with get_session_factory().session() as session:
            states = session.exec(select(PrintJob.source, PrintJob.state)).all()
        assert sorted(states) == [
            ("external", PrintJobState.COMPLETED),
            ("vault", PrintJobState.COMPLETED),
        ]


@dataclass
class Reports:
    """What a provider shows before the start, and then about the new print."""

    before: LastRun
    printing: dict[str, object]
    complete: dict[str, object]


PROVIDERS = {
    PrinterProvider.PRUSALINK: Reports(
        LastRun("complete", FILE, "41"), {"run_id": "42"}, {"run_id": "42"}
    ),
    PrinterProvider.ELEGOO_CENTAURI: Reports(
        LastRun("complete", FILE, "task-a"), {"run_id": "task-b"}, {"run_id": "task-b"}
    ),
    PrinterProvider.BAMBU_LAN: Reports(
        LastRun("complete", FILE, None, 1_700_000_000),
        {"run_started_at": 1_700_009_000},
        {"run_started_at": 1_700_009_000},
    ),
    PrinterProvider.OCTOPRINT: Reports(LastRun("complete", FILE), {}, {}),
}


class TestEveryProvider:
    """What each provider reports, on a job whose start is still unanswered."""

    @staticmethod
    def _sent(
        session: Session, artifact: File, provider: PrinterProvider
    ) -> tuple[Printer, PrintJob]:
        printer = build_printer(session, provider=provider, status=PrinterStatus.READY)
        machine = Machine(int(printer.id or 0), timedelta(0))
        machine.last_run = lambda: PROVIDERS[provider].before  # type: ignore[method-assign]
        job, _requested = _dispatch(session, machine, artifact)
        return printer, job

    @staticmethod
    def _report(printer: Printer, state: str, identity: dict[str, object]) -> None:
        build_hub()._sync_active_job_db(
            printer.id,
            state,
            FILE,
            1.0 if state == "complete" else 0.5,
            {"state": state, **identity},
        )

    @pytest.mark.parametrize("provider", PROVIDERS)
    def test_the_previous_result_does_not_close_the_job(
        self, db_session: Session, artifact: File, provider: PrinterProvider
    ) -> None:
        printer, job = self._sent(db_session, artifact, provider)
        before = PROVIDERS[provider].before
        shown = {"run_id": before.run_id, "run_started_at": before.started_at}

        self._report(printer, "complete", shown)

        db_session.refresh(job)
        assert job.state is PrintJobState.UPLOADING
        assert db_session.get(PrinterDispatchLease, printer.id) is not None
        assert _completed(db_session) == []

    @pytest.mark.parametrize("provider", PROVIDERS)
    def test_a_lost_answer_that_an_operator_settles_is_one_print(
        self, db_session: Session, artifact: File, provider: PrinterProvider
    ) -> None:
        printer, job = self._sent(db_session, artifact, provider)
        reports = PROVIDERS[provider]
        _lose_the_answer(db_session, job)
        self._report(printer, "printing", reports.printing)
        self._report(printer, "complete", reports.complete)
        db_session.refresh(job)
        assert job.error == dispatch_leases.OUTCOME_UNKNOWN

        _say_it_printed(db_session, job)
        self._report(printer, "complete", reports.complete)

        assert [row.job_id for row in _completed(db_session)] == [job.id]

    @pytest.mark.parametrize(
        "provider", [PrinterProvider.PRUSALINK, PrinterProvider.ELEGOO_CENTAURI]
    )
    def test_the_next_print_after_a_job_closed_by_hand_is_recorded(
        self, db_session: Session, artifact: File, provider: PrinterProvider
    ) -> None:
        """The first report after the closure names the job's own run."""
        printer, job = self._sent(db_session, artifact, provider)
        db_session.refresh(job)
        dispatch_leases.settle_as_unknown(db_session, job)
        db_session.commit()
        _say_it_printed(db_session, job)
        self._report(printer, "complete", PROVIDERS[provider].complete)

        self._report(printer, "complete", {"run_id": "another"})

        assert [row.provider_job_id for row in _completed(db_session)] == [
            PROVIDERS[provider].complete["run_id"],
            "another",
        ]

    @pytest.mark.parametrize(
        "provider", [PrinterProvider.PRUSALINK, PrinterProvider.ELEGOO_CENTAURI]
    )
    def test_two_prints_seen_after_a_lost_answer_are_two(
        self, db_session: Session, artifact: File, provider: PrinterProvider
    ) -> None:
        """Someone started the second one at the printer."""
        printer, job = self._sent(db_session, artifact, provider)
        own = PROVIDERS[provider].complete
        _lose_the_answer(db_session, job)
        for identity in (own, {"run_id": "another"}):
            self._report(printer, "printing", identity)
            self._report(printer, "complete", identity)
        db_session.refresh(job)
        assert job.error == dispatch_leases.OUTCOME_UNKNOWN

        _say_it_printed(db_session, job)
        self._report(printer, "complete", {"run_id": "another"})

        assert {row.provider_job_id for row in _completed(db_session)} == {
            own["run_id"],
            "another",
        }

    def test_a_start_that_did_not_print_forgets_the_run(
        self, db_session: Session, artifact: File
    ) -> None:
        """Someone else started it, so another job may be named after it."""
        provider = PrinterProvider.PRUSALINK
        printer, job = self._sent(db_session, artifact, provider)
        _lose_the_answer(db_session, job)
        self._report(printer, "complete", PROVIDERS[provider].complete)
        db_session.refresh(job)
        assert job.provider_job_id == "42"

        fleet.resolve_dispatch(
            db_session,
            job,
            DispatchResolution.DID_NOT_PRINT,
            build_user(db_session, "operator"),
        )
        self._report(printer, "complete", PROVIDERS[provider].complete)

        assert [row.provider_job_id for row in _completed(db_session)] == ["42"]
        assert (job.provider_job_id, job.retryable) == (None, True)


class TestObserveLastRun:
    def test_a_printer_that_drips_its_answer_does_not_hold_the_queue(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class Dripping:
            async def query_status(self) -> dict[str, object]:
                await asyncio.Event().wait()
                raise AssertionError("the wait has no end")

        monkeypatch.setattr(start_evidence, "_LAST_RUN_DEADLINE_S", 0.01)

        assert asyncio.run(start_evidence.observe_last_run(Dripping())) is None

    @pytest.mark.parametrize("state", ["paused", "printing", "standby"])
    def test_a_slow_moonraker_still_says_what_it_does(self, state: str) -> None:
        """With the limits as they ship, which is why this test takes seconds."""

        async def answer(request: httpx.Request) -> httpx.Response:
            slow = request.url.path == "/server/history/list"
            await asyncio.sleep(3.0 if slow else 3.3)
            stats = {"state": state, "filename": FILE}
            return httpx.Response(
                200, json={"result": {"status": {"print_stats": stats}}}
            )

        async def observe() -> LastRun | None:
            client = MoonrakerClient(
                MoonrakerConfig("http://printer.test"),
                http_client_factory=lambda: httpx.AsyncClient(
                    transport=httpx.MockTransport(answer)
                ),
            )
            try:
                return await start_evidence.observe_last_run(client)
            finally:
                await client.aclose()

        observed = asyncio.run(observe())

        assert observed is not None
        assert observed.state == state

    def test_a_status_reply_names_the_run(self) -> None:
        class Status:
            async def query_status(self) -> dict[str, object]:
                stats = {"state": "Complete", "filename": FILE, "run_id": "41"}
                return {"result": {"status": {"print_stats": stats}}}

        observed = asyncio.run(start_evidence.observe_last_run(Status()))

        assert observed == LastRun("complete", FILE, "41")

    def test_a_printer_that_cannot_answer_does_not_stop_the_start(self) -> None:
        class Unreachable:
            async def query_status(self) -> dict[str, object]:
                raise ProviderError("offline", code="provider_transport_error")

        assert asyncio.run(start_evidence.observe_last_run(Unreachable())) is None
