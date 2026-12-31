"""Which recorded job a printer report is about, out of a long print history.

A printer that finished a print repeats its outcome until the next one, so the
job is looked up every few seconds for as long as the printer is on. The lookup
decides who owns a print: a job it overlooks is recorded a second time, and a
job it picks wrongly is closed by another print's result. These cases hold for
every provider, with the job buried in a history of the same file.

The rules ask the database only for the jobs they could accept. The random
histories compare every decision with the one taken over the whole history, so
a rule whose query leaves out a job it would have accepted fails here.
"""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from random import Random
from typing import Any

import pytest
from sqlalchemy import ColumnElement, event, true
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    File,
    PrinterProvider,
    PrintJob,
    PrintJobState,
)
from app.db.models.printing import ACTIVE_PRINT_STATES
from app.db.models.types import (
    DISPATCH_OUTCOME_UNKNOWN,
    MONITORING_PROVIDERS,
    FeedHoldReason,
)
from app.db.session import get_session_factory
from app.modules.printing import dispatch_leases, run_reconciliation
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.run_matching import Matched, RunReport
from app.modules.printing.run_reconciliation import PrinterJobs, RunMemory
from tests.factories.protocols import AGcodeArtifact, MakePrinter, MakePrintJob
from tests.fakes.sqlite_work import sqlite_work

FILE = "cube.gcode"
FIRST_PRINT = datetime(2026, 1, 1)
EARLIER_PRINTS = 40

IDENTITIES: dict[PrinterProvider, Callable[[int], dict[str, Any]]] = {
    PrinterProvider.MOONRAKER: lambda run: {
        "run_id": f"{run:06X}",
        "run_started_at": _epoch(run),
    },
    PrinterProvider.BAMBU_LAN: lambda run: {
        "external_task_id": f"task-{run}",
        "external_subtask_id": f"subtask-{run}",
        "external_project_id": "project",
    },
    PrinterProvider.PRUSALINK: lambda run: {"run_id": str(run)},
    PrinterProvider.ELEGOO_CENTAURI: lambda run: {"run_id": f"centauri-{run}"},
    PrinterProvider.OCTOPRINT: lambda run: {},
    PrinterProvider.CREALITY_LAN: lambda run: {
        "run_id": f"creality-{run}",
        "run_started_at": _epoch(run),
    },
    PrinterProvider.DUET: lambda run: {},
    PrinterProvider.FLASHFORGE: lambda run: {},
    PrinterProvider.RAISE3D: lambda run: {"run_id": f"{run:064x}"},
    PrinterProvider.ULTIMAKER: lambda run: {
        "run_id": f"00000000-0000-4000-8000-{run:012x}"
    },
}


def _printed_at(run: int) -> datetime:
    return FIRST_PRINT + timedelta(hours=run)


def _epoch(run: int) -> float:
    return _printed_at(run).replace(tzinfo=UTC).timestamp()


NAMES_ITS_RUNS = [provider for provider in PrinterProvider if IDENTITIES[provider](1)]


def _recorded_identity(provider: PrinterProvider, run: int) -> dict[str, Any]:
    reported = IDENTITIES[provider](run)
    typed = {key: value for key, value in reported.items() if key != "run_started_at"}
    run_id = typed.pop("run_id", None) or typed.get("external_task_id")
    started = _printed_at(run) if "run_started_at" in reported else None
    return {"provider_job_id": run_id, "provider_started_at": started, **typed}


@pytest.fixture
def artifact(a_gcode_artifact: AGcodeArtifact) -> File:
    return a_gcode_artifact("Cube")


@pytest.fixture
def reprinted(make_printer: MakePrinter, make_print_job: MakePrintJob, artifact: File):
    """A printer that already finished the same file many times."""

    def _reprinted(provider: PrinterProvider, prints: int = EARLIER_PRINTS) -> int:
        printer = make_printer(provider=provider)
        for run in range(prints):
            make_print_job(
                artifact,
                printer=printer,
                state=PrintJobState.COMPLETED,
                source="external",
                remote_filename=FILE,
                created_at=_printed_at(run),
                started_at=_printed_at(run),
                finished_at=_printed_at(run) + timedelta(minutes=30),
                **_recorded_identity(provider, run),
            )
        assert printer.id is not None
        return printer.id

    return _reprinted


@pytest.fixture
def waiting(db_session: Session, make_print_job: MakePrintJob, artifact: File):
    """A dispatched job older than every finished print on its printer."""

    def _waiting(
        printer_id: int,
        *,
        state: PrintJobState = PrintJobState.PRINTING,
        remote_filename: str = FILE,
        **fields: Any,
    ) -> int:
        fields.setdefault("started_at", utcnow() - timedelta(minutes=5))
        job = make_print_job(
            artifact,
            printer_id=printer_id,
            state=state,
            source="vault",
            remote_filename=remote_filename,
            created_at=FIRST_PRINT - timedelta(hours=1),
            **fields,
        )
        assert job.id is not None
        return job.id

    return _waiting


def _report(
    hub: PrinterHub, printer_id: int, state: str, **identity: Any
) -> int | None:
    outcome = hub._sync_active_job_db(
        printer_id,
        state,
        FILE,
        1.0 if state == "complete" else 0.5,
        {"state": state, "filename": FILE, **identity},
    )
    return outcome.active_job_id if outcome is not None else None


def _states(printer_id: int) -> dict[int, PrintJobState]:
    with get_session_factory().session() as session:
        rows = session.exec(
            select(PrintJob)
            .where(PrintJob.printer_id == printer_id)
            .order_by(col(PrintJob.id))
        ).all()
        return {row.id: row.state for row in rows if row.id is not None}


@pytest.mark.parametrize("provider", list(PrinterProvider), ids=lambda p: p.value)
class TestEveryProvider:
    def test_a_repeated_outcome_records_nothing(
        self, hub: PrinterHub, reprinted, provider: PrinterProvider
    ) -> None:
        printer_id = reprinted(provider)
        before = _states(printer_id)

        _report(hub, printer_id, "complete", **IDENTITIES[provider](EARLIER_PRINTS - 1))

        assert _states(printer_id) == before

    def test_the_running_job_is_found_behind_later_prints(
        self, hub: PrinterHub, reprinted, waiting, provider: PrinterProvider
    ) -> None:
        printer_id = reprinted(provider)
        job_id = waiting(printer_id)

        matched = _report(hub, printer_id, "printing")

        assert matched == job_id

    def test_an_upload_does_not_take_the_result_of_the_print_before(
        self, hub: PrinterHub, reprinted, waiting, provider: PrinterProvider
    ) -> None:
        printer_id = reprinted(provider)
        job_id = waiting(printer_id, state=PrintJobState.UPLOADING, started_at=None)
        before = _states(printer_id)

        matched = _report(
            hub, printer_id, "complete", **IDENTITIES[provider](EARLIER_PRINTS - 1)
        )

        assert matched != job_id
        assert _states(printer_id) == before

    @pytest.mark.parametrize(
        "fields",
        [
            pytest.param({"state": PrintJobState.QUEUED}, id="queued"),
            pytest.param({"hold_reason": FeedHoldReason.SLOT_EMPTY}, id="held"),
            pytest.param({"deleted_at": FIRST_PRINT}, id="trashed"),
            pytest.param({"dedupe_absorbed_at": FIRST_PRINT}, id="absorbed"),
        ],
    )
    def test_a_job_outside_the_dispatched_history_takes_no_report(
        self,
        hub: PrinterHub,
        make_printer: MakePrinter,
        waiting,
        provider: PrinterProvider,
        fields: dict[str, Any],
    ) -> None:
        printer = make_printer(provider=provider)
        assert printer.id is not None
        job_id = waiting(printer.id, **fields)

        matched = _report(hub, printer.id, "printing", **IDENTITIES[provider](1))

        assert matched not in (None, job_id)

    def test_another_printers_job_takes_no_report(
        self, hub: PrinterHub, reprinted, waiting, make_printer, provider
    ) -> None:
        job_id = waiting(reprinted(provider))
        other = make_printer(provider=provider)

        matched = _report(hub, other.id, "printing", **IDENTITIES[provider](1))

        assert matched not in (None, job_id)


class TestCopiesOfOneBatch:
    """Every copy of a batch is created at the same instant."""

    @pytest.mark.parametrize(
        ("state", "finished_at", "reported"),
        [
            pytest.param(PrintJobState.PRINTING, None, "printing", id="running"),
            pytest.param(
                PrintJobState.COMPLETED, FIRST_PRINT, "complete", id="finished"
            ),
        ],
    )
    def test_a_report_without_identity_is_about_the_last_copy(
        self, db_session: Session, make_printer, waiting, state, finished_at, reported
    ) -> None:
        printer = make_printer(provider=PrinterProvider.OCTOPRINT)
        copies = [
            waiting(printer.id, state=state, finished_at=finished_at) for _ in range(3)
        ]
        report = RunReport.from_print_stats(
            {},
            printer_id=printer.id,
            provider=printer.provider,
            state=reported,
            filename=FILE,
            observed_at=utcnow(),
        )

        decision = run_reconciliation._match_report(db_session, RunMemory(), report)

        assert isinstance(decision, Matched)
        assert decision.job.id == copies[-1]


class TestNamedRun:
    @pytest.mark.parametrize(
        "provider",
        [p for p in NAMES_ITS_RUNS if p not in MONITORING_PROVIDERS],
        ids=lambda p: p.value,
    )
    def test_a_run_nobody_recorded_is_recorded_once(
        self, hub: PrinterHub, reprinted, provider: PrinterProvider
    ) -> None:
        printer_id = reprinted(provider)
        unseen = IDENTITIES[provider](EARLIER_PRINTS)

        _report(hub, printer_id, "complete", **unseen)
        _report(hub, printer_id, "complete", **unseen)

        assert len(_states(printer_id)) == EARLIER_PRINTS + 1

    @pytest.mark.parametrize(
        "provider", sorted(MONITORING_PROVIDERS), ids=lambda p: p.value
    )
    def test_ignores_monitor_results_without_observation(
        self, hub: PrinterHub, reprinted, provider: PrinterProvider
    ) -> None:
        printer_id = reprinted(provider)
        before = _states(printer_id)
        unseen = IDENTITIES[provider](EARLIER_PRINTS)

        _report(hub, printer_id, "complete", **unseen)
        _report(hub, printer_id, "complete", **unseen)

        assert _states(printer_id) == before

    @pytest.mark.parametrize("provider", NAMES_ITS_RUNS, ids=lambda p: p.value)
    def test_the_oldest_run_is_still_recognised(
        self, hub: PrinterHub, reprinted, provider: PrinterProvider
    ) -> None:
        printer_id = reprinted(provider)
        before = _states(printer_id)

        _report(hub, printer_id, "complete", **IDENTITIES[provider](0))

        assert _states(printer_id) == before


class TestUnknownOutcome:
    @pytest.mark.parametrize(
        "provider",
        [p for p in PrinterProvider if p is not PrinterProvider.BAMBU_LAN],
        ids=lambda p: p.value,
    )
    def test_the_job_that_reserves_the_printer_keeps_its_print(
        self, hub: PrinterHub, db_session: Session, reprinted, waiting, provider
    ) -> None:
        printer_id = reprinted(provider)
        requested = _printed_at(EARLIER_PRINTS)
        job_id = waiting(
            printer_id,
            state=PrintJobState.FAILED,
            error=DISPATCH_OUTCOME_UNKNOWN,
            started_at=None,
            start_requested_at=requested,
            finished_at=requested,
        )
        assert dispatch_leases.acquire(db_session, printer_id, job_id)
        db_session.commit()
        before = _states(printer_id)

        _report(hub, printer_id, "complete", **IDENTITIES[provider](EARLIER_PRINTS + 1))

        assert _states(printer_id) == before

    def test_a_subtask_settles_the_start_that_sent_it(
        self, hub: PrinterHub, reprinted, waiting
    ) -> None:
        printer_id = reprinted(PrinterProvider.BAMBU_LAN)
        job_id = waiting(
            printer_id,
            state=PrintJobState.FAILED,
            error=DISPATCH_OUTCOME_UNKNOWN,
            started_at=None,
            finished_at=utcnow(),
            dispatch_claimed_at=utcnow() - timedelta(minutes=1),
            provider_job_id="subtask-99",
            remote_filename="sent-as.3mf",
        )

        matched = _report(hub, printer_id, "printing", external_subtask_id="subtask-99")

        assert matched == job_id


class TestStartIntent:
    @pytest.mark.parametrize(
        ("reserved", "found"),
        [
            pytest.param(True, True, id="holds-the-printer"),
            pytest.param(False, False, id="lost-the-printer"),
        ],
    )
    def test_an_upload_takes_a_named_run_only_while_it_holds_the_printer(
        self, hub: PrinterHub, db_session: Session, reprinted, waiting, reserved, found
    ) -> None:
        printer_id = reprinted(PrinterProvider.MOONRAKER)
        now = utcnow()
        job_id = waiting(
            printer_id,
            state=PrintJobState.UPLOADING,
            started_at=None,
            start_requested_at=now,
        )
        holder = job_id if reserved else waiting(printer_id, state=PrintJobState.QUEUED)
        assert dispatch_leases.acquire(db_session, printer_id, holder)
        db_session.commit()

        matched = _report(
            hub,
            printer_id,
            "printing",
            run_id="FFFFFF",
            run_started_at=now.replace(tzinfo=UTC).timestamp(),
        )

        assert (matched == job_id) is found


class TestNoFilename:
    @pytest.mark.parametrize("state", ["complete", "cancelled", "printing"])
    def test_an_unnamed_report_changes_no_job(
        self, hub: PrinterHub, reprinted, waiting, state: str
    ) -> None:
        printer_id = reprinted(PrinterProvider.MOONRAKER)
        waiting(printer_id)
        before = _states(printer_id)

        hub._sync_active_job_db(printer_id, state, None, 1.0, {"state": state})

        assert _states(printer_id) == before


class _WholeHistory(PrinterJobs):
    """Hands every rule all of the printer's jobs, whatever it asked for."""

    def every(self, condition: ColumnElement[bool]) -> Sequence[PrintJob]:
        return super().every(true())

    def newest(self, condition: ColumnElement[bool]) -> Iterator[PrintJob]:
        return super().newest(true())


HISTORIES = 60
REPORTS_PER_HISTORY = 6
REPORT_STATES = (
    *("printing", "paused", "complete", "complete", "cancelled"),
    *("cancelling", "error", "failed", "attention"),
)
BAMBU_FIELDS = ("external_task_id", "external_subtask_id", "external_project_id")
RUN_IDS = ("1", "2", "3")
FILES = (FILE, "bracket.gcode")
FINISHED = (PrintJobState.COMPLETED, PrintJobState.FAILED, PrintJobState.CANCELLED)


class _RandomPrints:
    """Jobs and reports that share few names, runs and times, so they collide."""

    def __init__(self, provider: PrinterProvider) -> None:
        self.random = Random(provider.value)
        self.provider = provider
        self.now = utcnow().replace(microsecond=0)

    def sometimes(self, value: Any, chance: float = 0.5) -> Any:
        return value if self.random.random() < chance else None

    def moment(self) -> datetime:
        minutes = self.random.choice([0, 0, 1, 2, 30, 90, 1500, 3000])
        return self.now - timedelta(
            minutes=minutes, seconds=self.random.choice([0, 1, 2, 3, 20, 40])
        )

    def last_run(self) -> dict[str, Any]:
        if self.random.random() < 0.3:
            return {"state": "standby", "filename": None, "history_empty": True}
        return {
            "state": self.random.choice([None, "standby", "complete", "printing"]),
            "filename": self.sometimes(self.random.choice(FILES)),
            "run_id": self.sometimes(self.random.choice(RUN_IDS)),
            "started_at": self.sometimes(self.moment().replace(tzinfo=UTC).timestamp()),
        }

    def fresh_start(self) -> dict[str, Any]:
        """A start sent moments ago, whose run the printer has not named yet."""
        at = self.now - timedelta(seconds=self.random.choice([5, 20]))
        lost = self.random.random() < 0.4
        return {
            "state": PrintJobState.FAILED
            if lost
            else self.random.choice(ACTIVE_PRINT_STATES),
            "source": "vault",
            "remote_filename": self.random.choice(FILES),
            "created_at": at,
            "started_at": at,
            "finished_at": self.now if lost else None,
            "error": DISPATCH_OUTCOME_UNKNOWN if lost else None,
            "provider_job_id": self.random.choice(RUN_IDS) if lost else None,
            "start_requested_at": at,
            "start_confirmed_at": at,
            "dispatch_claimed_at": at,
            "plate_index": self.sometimes(1),
            "spool_selection_target": self.sometimes("spoolman", 0.7),
        }

    def job(self) -> dict[str, Any]:
        if self.random.random() < 0.25:
            return self.fresh_start()
        state = self.random.choice([*PrintJobState, *FINISHED])
        ended = (state in FINISHED) is (self.random.random() < 0.95)
        requested = self.sometimes(self.moment(), 0.7)
        unknown = state is PrintJobState.FAILED and self.random.random() < 0.6
        identified = self.random.random() < 0.6
        return {
            "state": state,
            "source": self.random.choice(["vault", "vault", "external"]),
            "remote_filename": self.random.choice(FILES),
            "created_at": self.moment(),
            "started_at": self.sometimes(self.moment()),
            "finished_at": self.moment() if ended else None,
            "provider_job_id": self.sometimes(self.random.choice(RUN_IDS), identified),
            "provider_started_at": self.sometimes(self.moment(), identified * 0.6),
            "start_requested_at": requested,
            "start_confirmed_at": self.sometimes(requested, 0.7),
            "last_run_before_start": self.sometimes(self.last_run(), 0.4),
            "dispatch_claimed_at": self.sometimes(self.moment()),
            "error": DISPATCH_OUTCOME_UNKNOWN if unknown else None,
            "dedupe_absorbed_at": self.sometimes(self.now, 0.04),
            "deleted_at": self.sometimes(self.now, 0.04),
            "hold_reason": self.sometimes(FeedHoldReason.SLOT_EMPTY, 0.04),
            "plate_index": self.sometimes(1, 0.4),
            "spool_selection_target": self.sometimes("spoolman", 0.4),
            **{
                name: self.sometimes(self.random.choice(["0", *RUN_IDS]), 0.25)
                for name in BAMBU_FIELDS
            },
        }

    def report(self, printer_id: int, jobs: Sequence[PrintJob]) -> RunReport:
        state = self.random.choice(REPORT_STATES)
        filename = self.random.choice(FILES)
        subject = self.random.choice(jobs)
        began = subject.provider_started_at or subject.start_requested_at or self.now
        began += timedelta(seconds=self.random.choice([-3, -2, 0, 2, 3]))
        identified = self.provider in NAMES_ITS_RUNS
        stats: dict[str, Any] = {
            "total_duration": self.random.choice([None, 10.0, 120.0, 5000.0]),
            "run_id": self.sometimes(self.random.choice(RUN_IDS), identified * 0.5),
            "run_started_at": self.sometimes(
                began.replace(tzinfo=UTC).timestamp(), identified * 0.5
            ),
        }
        if self.provider is PrinterProvider.BAMBU_LAN:
            stats["external_gcode_file"] = self.sometimes(f"/cache/{filename}")
            stats |= {
                name: self.sometimes(self.random.choice(["0", *RUN_IDS]), 0.4)
                for name in BAMBU_FIELDS
            }
        if self.provider is PrinterProvider.MOONRAKER:
            stats["_moonraker_resume_active"] = self.random.random() < 0.4
            stats["_moonraker_pending_terminal"] = self.random.random() < 0.4
            stats["_moonraker_pending_start"] = self.sometimes(
                (subject.id, subject.start_requested_at), 0.3
            )
        return RunReport.from_print_stats(
            stats,
            printer_id=printer_id,
            provider=self.provider,
            state=state,
            filename=filename,
            observed_at=self.now,
        )


def _decision(session: Session, report: RunReport) -> tuple[Any, ...]:
    decision = run_reconciliation._match_report(session, RunMemory(), report)
    job = getattr(decision, "job", None)
    outcome = (
        type(decision).__name__,
        job.id if job is not None else None,
        getattr(decision, "pending_start", None),
        getattr(decision, "name", None),
    )
    session.rollback()
    return outcome


class TestRecordedJobs:
    @pytest.fixture
    def reports(
        self,
        db_session: Session,
        make_printer: MakePrinter,
        make_print_job: MakePrintJob,
        artifact: File,
    ):
        """Reports about printers with a random history, one of whose jobs may
        still keep the printer reserved."""

        def _reports(provider: PrinterProvider) -> list[RunReport]:
            prints = _RandomPrints(provider)
            reports = []
            for _ in range(HISTORIES):
                printer = make_printer(provider=provider)
                assert printer.id is not None
                jobs = [
                    make_print_job(artifact, printer=printer, **prints.job())
                    for _ in range(prints.random.randint(1, 12))
                ]
                unknown = [job for job in jobs if job.error is not None]
                holder = prints.random.choice(unknown or jobs)
                assert holder.id is not None
                if prints.random.random() < 0.7:
                    dispatch_leases.acquire(db_session, printer.id, holder.id)
                    db_session.commit()
                reports += [
                    prints.report(printer.id, jobs) for _ in range(REPORTS_PER_HISTORY)
                ]
            return reports

        return _reports

    @pytest.mark.parametrize("provider", list(PrinterProvider), ids=lambda p: p.value)
    def test_the_jobs_a_rule_asks_for_decide_like_the_whole_history(
        self,
        db_session: Session,
        reports,
        monkeypatch: pytest.MonkeyPatch,
        provider: PrinterProvider,
    ) -> None:
        given = reports(provider)
        asked_for = [_decision(db_session, report) for report in given]

        monkeypatch.setattr(run_reconciliation, "PrinterJobs", _WholeHistory)
        whole_history = [_decision(db_session, report) for report in given]

        assert asked_for == whole_history


@contextmanager
def _jobs_loaded() -> Generator[list[PrintJob]]:
    loaded: list[PrintJob] = []

    def record(job: PrintJob, _context: object) -> None:
        loaded.append(job)

    event.listen(PrintJob, "load", record)
    try:
        yield loaded
    finally:
        event.remove(PrintJob, "load", record)


def _outcome(provider: PrinterProvider, printer_id: int, run: int) -> RunReport:
    return RunReport.from_print_stats(
        IDENTITIES[provider](run),
        printer_id=printer_id,
        provider=provider,
        state="complete",
        filename=FILE,
        observed_at=_printed_at(run + 1),
    )


@pytest.mark.usefixtures("no_planner_statistics")
class TestLookupCost:
    @staticmethod
    def _instructions(session: Session, report: RunReport) -> int:
        session.expunge_all()
        with sqlite_work(session, exact=True) as work:
            decision = run_reconciliation._match_report(session, RunMemory(), report)
        assert isinstance(decision, Matched)
        return work.instructions

    @pytest.mark.parametrize("provider", list(PrinterProvider), ids=lambda p: p.value)
    def test_a_repeated_outcome_costs_the_same_in_a_longer_history(
        self, db_session: Session, reprinted, provider: PrinterProvider
    ) -> None:
        short = reprinted(provider, prints=20)
        long = reprinted(provider, prints=200)

        small = self._instructions(db_session, _outcome(provider, short, 19))
        large = self._instructions(db_session, _outcome(provider, long, 199))

        assert large <= small + 200

    @pytest.mark.parametrize(
        "provider",
        [
            PrinterProvider.MOONRAKER,
            PrinterProvider.PRUSALINK,
            PrinterProvider.ELEGOO_CENTAURI,
        ],
        ids=lambda p: p.value,
    )
    def test_a_run_missing_from_the_history_loads_no_other_print_of_its_file(
        self, db_session: Session, reprinted, provider: PrinterProvider
    ) -> None:
        printer_id = reprinted(provider)
        missing = _outcome(provider, printer_id, EARLIER_PRINTS)
        db_session.expunge_all()

        with _jobs_loaded() as jobs:
            run_reconciliation._match_report(db_session, RunMemory(), missing)

        assert jobs == []
