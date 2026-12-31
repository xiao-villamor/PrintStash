"""A printer report lands on the job it is about, and on nothing else.

These cases cover the reports the ordinary print lifecycle never sends: a
restarted process that has to find the running job again, a provider that
reuses its run IDs, a filename two jobs share, a print whose first report is
already its last, a job another writer takes back while the report is being
recorded, a provisional match that later evidence disproves, and a printer that
keeps repeating the outcome of a print whose file is gone.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from itertools import count
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import String, event
from sqlalchemy import cast as sql_cast
from sqlmodel import Session, col, delete, select, update

from app.core.config import settings
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    FailureCategory,
    File,
    FileType,
    OperatorGateState,
    Printer,
    PrinterDispatchLease,
    PrinterHistorySync,
    PrinterProvider,
    PrinterRole,
    PrintFailure,
    PrintJob,
    PrintJobState,
    ProductionAttempt,
    SpoolConsumptionReceipt,
)
from app.db.models.attempt_receipts import AttemptSettlement
from app.db.session import get_session_factory
from app.db.stored_ids import stored_id
from app.modules.identity.auth import create_access_token
from app.modules.printing import (
    dispatch_leases,
    failure_categories,
    printer_hub,
    production_attempts,
    run_reconciliation,
)
from app.modules.printing.printer_hub import PrinterHub
from app.modules.printing.run_matching import Matched, RunReport
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import build_stored_file, build_user, grant_printer_role
from tests.factories.print_history_scale import build_print_history_at_scale
from tests.factories.protocols import (
    AGcodeArtifact,
    MakeModel,
    MakePrinter,
    MakePrintJob,
)
from tests.fakes.sqlite_work import query_plans, sqlite_work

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
def history(client: TestClient, auth_headers: dict[str, str]):
    """What a user reads in a printer's print history, newest first."""

    def _history(printer_id: int) -> list[tuple[str, str]]:
        response = client.get(
            f"/api/v1/printers/{printer_id}/jobs", headers=auth_headers
        )
        assert response.status_code == 200, response.text
        return [(job["remote_filename"], job["state"]) for job in response.json()]

    return _history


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
    @pytest.mark.parametrize("cached", [False, True])
    def test_scopes_a_reused_run_id_to_its_original_print(
        self, hub, make_printer, running, cached
    ) -> None:
        printer = make_printer()
        other = make_printer()
        started = utcnow() - timedelta(minutes=5)
        target = running(printer, provider_job_id="A", provider_started_at=started)
        stats = {"run_id": "A", "run_started_at": started.timestamp()}
        if cached:
            hub._sync_active_job_db(printer.id, "printing", FILE, 0.6, stats)
        reused = running(
            printer,
            provider_job_id="A",
            provider_started_at=started + timedelta(minutes=2),
        )
        foreign = running(other, provider_job_id="A", provider_started_at=started)

        for _ in range(2):
            hub._sync_active_job_db(printer.id, "complete", FILE, 1.0, stats)

        assert {job.id: job.state for job in _recorded_on(printer)} == {
            target.id: PrintJobState.COMPLETED,
            reused.id: PrintJobState.PRINTING,
        }
        [untouched] = _recorded_on(other)
        assert (untouched.id, untouched.state) == (foreign.id, PrintJobState.PRINTING)

    @pytest.mark.usefixtures("no_planner_statistics")
    @pytest.mark.parametrize("statistics", ["absent", "fresh", "stale"])
    @pytest.mark.parametrize(
        "provider", [PrinterProvider.MOONRAKER, PrinterProvider.BAMBU_LAN]
    )
    def test_named_run_lookup_stays_flat_as_history_grows(
        self, db_session, make_printer, make_model, running, statistics, provider
    ) -> None:
        printer = make_printer(provider=provider)
        started = utcnow() - timedelta(seconds=30)
        if provider == PrinterProvider.BAMBU_LAN:
            facts = {"external_task_id": "A"}
            identity = facts
        else:
            facts = {"run_id": "A", "run_started_at": started.timestamp()}
            identity = {"provider_job_id": "A", "provider_started_at": started}
        job = running(printer)
        expected = stored_id(job)
        report = RunReport.from_print_stats(
            facts,
            printer_id=stored_id(printer),
            provider=printer.provider,
            state="complete",
            filename=FILE,
            observed_at=utcnow(),
        )

        def lookup(name: str, extra: int) -> tuple[int, list[str]]:
            model_id = stored_id(make_model(name))
            build_print_history_at_scale(
                db_session,
                model_ids=[model_id],
                printer_ids=[report.printer_id],
                prints=extra,
                start=started - timedelta(days=2),
                spacing=timedelta(seconds=1),
            )
            if name == "Initial":
                if statistics == "stale":
                    db_session.connection().exec_driver_sql("ANALYZE print_jobs")
                db_session.exec(
                    update(PrintJob).where(PrintJob.id == expected).values(**identity)
                )
            db_session.exec(
                update(PrintJob)
                .where(PrintJob.model_id == model_id)
                .values(
                    provider_job_id=sql_cast(col(PrintJob.id), String),
                    external_task_id=sql_cast(col(PrintJob.id), String),
                )
            )
            if statistics == "fresh":
                db_session.connection().exec_driver_sql("ANALYZE")
            db_session.commit()
            db_session.expire_all()
            with query_plans(db_session) as plans, sqlite_work(db_session) as work:
                decision = run_reconciliation._match_report(
                    db_session, run_reconciliation.RunMemory(), report
                )
            assert isinstance(decision, Matched)
            assert decision.job.id == expected
            return work.instructions, plans

        small, _ = lookup("Initial", 100)
        large, plans = lookup("Extended", 900)
        assert large - small < 500, (small, large, plans)
        assert large < 1500, (large, plans)

    @pytest.mark.usefixtures("no_planner_statistics")
    @pytest.mark.parametrize("analyzed", [False, True])
    def test_finding_the_last_run_costs_the_same_in_a_longer_history(
        self, db_session, bambu, running, make_model, analyzed
    ) -> None:
        printer_id = stored_id(bambu)
        ended = utcnow() - timedelta(days=30)
        vanished = running(bambu, state=PrintJobState.FAILED, finished_at=ended)
        production_attempts.record(db_session, vanished)
        db_session.commit()
        expected = stored_id(vanished)

        def lookup(name: str, extra: int) -> tuple[int, list[str]]:
            build_print_history_at_scale(
                db_session,
                model_ids=[stored_id(make_model(name))],
                printer_ids=[printer_id],
                prints=extra,
                start=ended - timedelta(days=2),
                spacing=timedelta(seconds=1),
            )
            if analyzed:
                db_session.connection().exec_driver_sql("ANALYZE")
            db_session.commit()
            db_session.expire_all()
            jobs = run_reconciliation.PrinterJobs(db_session, printer_id)
            with query_plans(db_session) as plans, sqlite_work(db_session) as work:
                last = jobs.last_ended()
            assert last is not None
            assert last.id == expected
            return work.instructions, plans

        small, _ = lookup("Initial", 100)
        large, plans = lookup("Extended", 900)
        assert large - small < 500, (small, large, plans)

    @pytest.mark.parametrize("history_size", [10, 100])
    @pytest.mark.parametrize("evidence", ["filename", "moonraker-run", "bambu-task"])
    def test_loads_only_candidates_for_the_report(
        self,
        hub,
        make_printer,
        make_print_job,
        running,
        db_session,
        history_size,
        evidence,
    ) -> None:
        if evidence == "bambu-task":
            printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
            stats = {"external_task_id": "task-7"}
            job = running(printer, remote_filename="old.gcode", **stats)
        else:
            printer = make_printer()
            if evidence == "moonraker-run":
                started = utcnow() - timedelta(minutes=5)
                stats = {"run_id": "00000A", "run_started_at": started.timestamp()}
                job = running(
                    printer,
                    remote_filename="old.gcode",
                    provider_job_id="00000A",
                    provider_started_at=started,
                )
            else:
                stats = {}
                job = running(printer)
        artifact = db_session.get_one(File, job.file_id)
        for i in range(history_size):
            make_print_job(
                artifact,
                printer=printer,
                remote_filename=f"unrelated-{i}.gcode",
                state=PrintJobState.COMPLETED,
                finished_at=utcnow(),
            )
        db_session.commit()
        loaded = set()

        def remember(row, context):
            loaded.add(row.id)

        event.listen(PrintJob, "load", remember)
        try:
            hub._sync_active_job_db(printer.id, "complete", FILE, 1.0, stats)
        finally:
            event.remove(PrintJob, "load", remember)

        assert loaded == {job.id}
        db_session.refresh(job)
        assert job.state == PrintJobState.COMPLETED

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
    @pytest.mark.parametrize(
        "duration,expected",
        [
            (True, 27),
            (-1, 27),
            (2**31, 27),
            ("1e400", 27),
            (10**400, 27),
            (0, 0),
            (12.7, 12),
        ],
        ids=["boolean", "negative", "overflow", "infinity", "large", "zero", "seconds"],
    )
    def test_completion_survives_an_unusable_total_duration(
        self, make_printer, running, hub, duration, expected
    ):
        printer = make_printer()
        job = running(printer, provider_job_id="A")
        stats = {"run_id": "A", "total_duration": duration, "print_duration": 27.1}

        hub._sync_active_job_db(printer.id, "complete", FILE, 1.0, stats)

        [recorded] = _recorded_on(printer)
        assert recorded.id == job.id
        assert recorded.state == PrintJobState.COMPLETED
        assert recorded.actual_duration_s == expected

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

    @pytest.mark.parametrize("state", ["cancelled", "error", "printing"])
    def test_a_result_somebody_recorded_is_kept(
        self, hub: PrinterHub, make_printer: MakePrinter, running, state: str
    ) -> None:
        printer = make_printer(provider=PrinterProvider.PRUSALINK)
        job = running(
            printer,
            state=PrintJobState.COMPLETED,
            source="manual",
            finished_at=None,
            provider_job_id="41",
        )

        hub._sync_active_job_db(printer.id, state, FILE, 0.5, {"run_id": "41"})

        recorded = _recorded_on(printer)[0]
        assert (recorded.id, recorded.state) == (job.id, PrintJobState.COMPLETED)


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

    @pytest.mark.parametrize("source", ["external", "vault"])
    @pytest.mark.parametrize(
        ("provider", "identity"),
        [
            pytest.param(
                PrinterProvider.BAMBU_LAN, {"external_task_id": "42"}, id="bambu"
            ),
            pytest.param(PrinterProvider.PRUSALINK, {"run_id": "42"}, id="prusalink"),
            pytest.param(PrinterProvider.DUET, {}, id="duet"),
            pytest.param(PrinterProvider.FLASHFORGE, {}, id="flashforge"),
            pytest.param(PrinterProvider.RAISE3D, {"run_id": "42"}, id="raise3d"),
        ],
    )
    def test_the_next_print_ends_an_open_one_no_history_can_settle(
        self,
        hub: PrinterHub,
        make_printer: MakePrinter,
        running,
        provider: PrinterProvider,
        identity: dict[str, object],
        source: str,
    ) -> None:
        printer = make_printer(provider=provider)
        assert printer.id is not None
        running(printer, provider_job_id="41", source=source)

        for progress in (0.1, 0.2):
            hub._sync_active_job_db(
                printer.id, "printing", "next.gcode", progress, identity
            )

        first, second = _recorded_on(printer)
        assert (first.state, first.error, first.operator_gate_state) == (
            PrintJobState.FAILED,
            "provider_job_disappeared",
            OperatorGateState.NOT_REQUIRED,
        )
        assert (second.state, second.remote_filename) == (
            PrintJobState.PRINTING,
            "next.gcode",
        )

    def test_a_started_job_ends_the_open_one_before_it(
        self, hub: PrinterHub, bambu: Printer, running
    ) -> None:
        assert bambu.id is not None
        running(bambu, external_task_id="41")
        started = running(
            bambu,
            state=PrintJobState.STARTED,
            source="vault",
            remote_filename="next.gcode",
            started_at=utcnow(),
        )

        for progress in (0.1, 0.2):
            hub._sync_active_job_db(bambu.id, "printing", "next.gcode", progress, {})

        first, second = _recorded_on(bambu)
        assert first.state is PrintJobState.FAILED
        assert (second.id, second.state) == (started.id, PrintJobState.PRINTING)

    @pytest.mark.parametrize(
        ("sync", "state"),
        [
            pytest.param({}, PrintJobState.PRINTING, id="not-asked-yet"),
            pytest.param(
                {
                    "attempted_at": utcnow(),
                    "synced_at": utcnow(),
                    "last_error": "provider_transport_error",
                },
                PrintJobState.PRINTING,
                id="history",
            ),
            pytest.param(
                {"attempted_at": utcnow(), "last_error": "history_unsupported"},
                PrintJobState.FAILED,
                id="no-history",
            ),
            pytest.param(
                {"attempted_at": utcnow(), "last_error": "provider_busy"},
                PrintJobState.PRINTING,
                id="busy-at-first",
            ),
            pytest.param(
                {"last_error": "history_unsupported"},
                PrintJobState.FAILED,
                id="no-history-asked-again",
            ),
        ],
    )
    def test_the_next_klipper_print_leaves_the_open_one_to_a_readable_history(
        self,
        hub: PrinterHub,
        db_session: Session,
        make_printer: MakePrinter,
        running,
        sync: dict[str, Any],
        state: PrintJobState,
    ) -> None:
        printer = make_printer(provider=PrinterProvider.MOONRAKER)
        assert printer.id is not None
        db_session.add(PrinterHistorySync(printer_id=printer.id, **sync))
        db_session.commit()
        running(printer)

        for progress in (0.1, 0.2):
            hub._sync_active_job_db(printer.id, "printing", "next.gcode", progress, {})

        assert _recorded_on(printer)[0].state is state

    def test_one_report_out_of_order_ends_nothing(
        self, hub: PrinterHub, bambu: Printer, running
    ) -> None:
        assert bambu.id is not None
        job = running(bambu, source="vault", remote_filename="next.gcode")

        hub._sync_active_job_db(bambu.id, "printing", "previous.gcode", 0.9, {})
        for progress in (0.5, 0.6):
            hub._sync_active_job_db(bambu.id, "printing", "next.gcode", progress, {})

        [kept] = [row for row in _recorded_on(bambu) if row.id == job.id]
        assert (kept.state, kept.progress) == (PrintJobState.PRINTING, 0.6)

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
    @pytest.mark.parametrize(
        ("ended", "error", "recorded"),
        [
            pytest.param(PrintJobState.COMPLETED, None, 1, id="completed"),
            pytest.param(PrintJobState.FAILED, "jam", 1, id="failed"),
            pytest.param(
                PrintJobState.FAILED, "provider_job_disappeared", 2, id="vanished"
            ),
        ],
    )
    def test_a_late_status_of_an_ended_run_is_not_another_print(
        self,
        hub: PrinterHub,
        db_session: Session,
        make_printer: MakePrinter,
        running,
        ended: PrintJobState,
        error: str | None,
        recorded: int,
    ) -> None:
        printer = make_printer(provider=PrinterProvider.ELEGOO_CENTAURI)
        assert printer.id is not None
        job = running(
            printer,
            state=ended,
            error=error,
            provider_job_id="run-a",
            finished_at=utcnow(),
        )

        hub._sync_active_job_db(printer.id, "printing", FILE, 0.98, {"run_id": "run-a"})

        jobs = _recorded_on(printer)
        assert len(jobs) == recorded
        assert (jobs[0].id, jobs[0].state) == (job.id, ended)

    @pytest.mark.parametrize("ended", [PrintJobState.CANCELLED, PrintJobState.FAILED])
    def test_a_centauri_print_that_goes_on_after_its_job_holds_the_bed(
        self,
        hub: PrinterHub,
        make_printer: MakePrinter,
        running,
        ended: PrintJobState,
    ) -> None:
        printer = make_printer(
            provider=PrinterProvider.ELEGOO_CENTAURI, operator_release_required=True
        )
        assert printer.id is not None
        running(
            printer,
            state=ended,
            source="vault",
            provider_job_id="run-a",
            finished_at=utcnow() - timedelta(minutes=30),
            operator_gate_state=OperatorGateState.RELEASED,
        )

        for state, progress in (("printing", 0.98), ("complete", 1.0)):
            hub._sync_active_job_db(
                printer.id, state, FILE, progress, {"run_id": "run-a"}
            )

        _, second = _recorded_on(printer)
        assert (second.state, second.operator_gate_state) == (
            PrintJobState.COMPLETED,
            OperatorGateState.PENDING,
        )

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


@pytest.fixture
def cancel(client: TestClient, auth_headers: dict[str, str], monkeypatch):
    """Cancel the current print in PrintStash. The printer accepts the command."""
    for provider in ("MoonrakerProvider", "OctoPrintProvider"):
        monkeypatch.setattr(
            f"app.modules.printing.printer_provider.{provider}.cancel",
            AsyncMock(return_value={"ok": True}),
        )

    def _cancel(printer: Printer) -> None:
        response = client.post(
            f"/api/v1/printers/{printer.id}/cancel", headers=auth_headers
        )
        assert response.status_code == 200, response.text

    return _cancel


class TestCancelledHere:
    """The job is closed before the printer says what the print had used."""

    RUN = {"run_id": "00000A", "run_started_at": 1_700_000_000.0}
    FINAL = {"total_duration": 90.0, "filament_used": 1000.0}

    @pytest.fixture
    def printer(self, make_printer: MakePrinter) -> Printer:
        return make_printer(
            moonraker_url="http://10.0.0.1:7125", operator_release_required=True
        )

    @pytest.fixture
    def octoprint(self, make_printer: MakePrinter) -> Printer:
        return make_printer(
            provider=PrinterProvider.OCTOPRINT,
            octoprint_url="http://10.0.0.2",
            octoprint_api_key="key",
        )

    def _report(self, hub: PrinterHub, printer: Printer, state: str, **stats) -> None:
        hub._sync_active_job_db(printer.id, state, FILE, 0.5, stats)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "sequence",
        ["delayed-start", "split", "new-run", "new-terminal", "changed-id"],
    )
    async def test_history_arriving_after_cancel_identifies_the_print(
        self, hub, printer, running, cancel, db_session, sequence
    ) -> None:
        connection = object()
        hub._status_connections[printer.id] = connection

        async def report(**stats) -> None:
            await hub._handle_status(
                printer.id,
                {"print_stats": stats},
                connection=connection,
                provider=PrinterProvider.MOONRAKER,
            )

        await report(state="standby")
        requested = utcnow() - timedelta(seconds=5)
        job = running(
            printer,
            source="vault",
            state=PrintJobState.STARTED,
            started_at=None,
            spool_selection_target="target",
            start_requested_at=requested,
            start_confirmed_at=requested + timedelta(seconds=1),
            last_run_before_start=(
                {"state": "standby", "filename": None, "history_empty": True}
                if sequence == "new-terminal"
                else None
            ),
        )
        previous = {"run_id": "000009"} if sequence == "changed-id" else {}
        await report(state="printing", filename=FILE, **previous)
        [observed] = _recorded_on(printer)
        assert (observed.id, observed.state) == (job.id, PrintJobState.PRINTING)
        cancel(printer)

        later = sequence in {"new-run", "new-terminal"}
        started = utcnow() if later else requested + timedelta(milliseconds=100)
        identity = {"run_id": "00000A", "run_started_at": started.timestamp()}
        if sequence == "split":
            await report(state="paused", run_id=identity["run_id"])
            await report(run_started_at=identity["run_started_at"])
        elif sequence == "changed-id":
            await report(state="paused", **identity)
        elif sequence != "new-terminal":
            await report(**identity)
        await report(state="cancelled", **identity, **self.FINAL)

        cancelled, *others = _recorded_on(printer)
        assert (cancelled.id, cancelled.state) == (job.id, PrintJobState.CANCELLED)
        if later or sequence == "changed-id":
            [measured] = others
            assert (cancelled.provider_job_id, cancelled.filament_used_mm) == (
                None,
                None,
            )
            assert measured.source == "external"
        else:
            assert others == []
            measured = cancelled
        assert measured.provider_job_id == "00000A"
        assert (measured.actual_duration_s, measured.filament_used_mm) == (90, 1000.0)
        assert db_session.exec(select(SpoolConsumptionReceipt)).all() == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("restarted", [False, True], ids=["same-run", "next-run"])
    async def test_a_first_report_after_the_cancel_opens_no_second_record(
        self, hub, printer, running, cancel, restarted
    ) -> None:
        connection = object()
        hub._status_connections[printer.id] = connection

        async def report(**stats) -> None:
            await hub._handle_status(
                printer.id,
                {"print_stats": stats},
                connection=connection,
                provider=PrinterProvider.MOONRAKER,
            )

        await report(state="standby")
        requested = utcnow() - timedelta(seconds=5)
        job = running(
            printer,
            source="vault",
            state=PrintJobState.STARTED,
            started_at=requested + timedelta(seconds=1),
            spool_selection_target="target",
            start_requested_at=requested,
            start_confirmed_at=requested + timedelta(seconds=1),
        )
        cancel(printer)

        await report(state="printing", filename=FILE)
        assert [recorded.id for recorded in _recorded_on(printer)] == [job.id]

        started = utcnow() if restarted else requested + timedelta(milliseconds=100)
        identity = {"run_id": "00000A", "run_started_at": started.timestamp()}
        await report(**identity)
        await report(state="cancelled", **identity, **self.FINAL)

        cancelled, *others = _recorded_on(printer)
        assert (cancelled.id, cancelled.state) == (job.id, PrintJobState.CANCELLED)
        if restarted:
            [measured] = others
            assert cancelled.provider_job_id is None
        else:
            assert others == []
            measured = cancelled
        assert measured.provider_job_id == "00000A"
        assert (measured.actual_duration_s, measured.filament_used_mm) == (90, 1000.0)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("first", ["seen-late", "never-seen"])
    async def test_an_unnamed_print_of_the_file_right_after_a_cancel_is_recorded(
        self, hub, printer, running, cancel, first
    ) -> None:
        connection = object()
        hub._status_connections[printer.id] = connection

        async def report(**stats) -> None:
            await hub._handle_status(
                printer.id,
                {"print_stats": stats},
                connection=connection,
                provider=PrinterProvider.MOONRAKER,
            )

        await report(state="standby")
        requested = utcnow() - timedelta(seconds=5)
        job = running(
            printer,
            source="vault",
            state=PrintJobState.STARTED,
            started_at=requested + timedelta(seconds=1),
            spool_selection_target="target",
            start_requested_at=requested,
            start_confirmed_at=requested + timedelta(seconds=1),
        )
        cancel(printer)
        if first == "seen-late":
            await report(state="printing", filename=FILE)
        await report(state="cancelled", filename=FILE)
        assert [recorded.id for recorded in _recorded_on(printer)] == [job.id]

        await report(state="printing", filename=FILE)

        cancelled, external = _recorded_on(printer)
        assert (cancelled.id, cancelled.state) == (job.id, PrintJobState.CANCELLED)
        assert (external.source, external.state) == ("external", PrintJobState.PRINTING)

    @pytest.mark.asyncio
    async def test_a_print_that_outlasts_the_cancel_unnamed_is_recorded(
        self, hub, printer, running, cancel, db_session
    ) -> None:
        connection = object()
        hub._status_connections[printer.id] = connection

        async def report(**stats) -> None:
            await hub._handle_status(
                printer.id,
                {"print_stats": stats},
                connection=connection,
                provider=PrinterProvider.MOONRAKER,
            )

        await report(state="standby")
        requested = utcnow() - timedelta(seconds=5)
        job = running(
            printer,
            source="vault",
            state=PrintJobState.STARTED,
            started_at=requested + timedelta(seconds=1),
            spool_selection_target="target",
            start_requested_at=requested,
            start_confirmed_at=requested + timedelta(seconds=1),
        )
        cancel(printer)
        await report(state="printing", filename=FILE)
        assert len(_recorded_on(printer)) == 1
        db_session.exec(
            update(PrintJob)
            .where(col(PrintJob.id) == job.id)
            .values(finished_at=utcnow() - timedelta(minutes=11))
        )
        db_session.commit()

        await report(state="paused")

        [_, external] = _recorded_on(printer)
        assert (external.source, external.state) == ("external", PrintJobState.PAUSED)

    @pytest.fixture
    def unnamed(self, hub, printer, running, cancel, db_session):
        """A start cancelled ``ago`` before any report, and what the printer says next."""
        connection = object()
        hub._status_connections[printer.id] = connection

        async def report(**stats) -> None:
            await hub._handle_status(
                printer.id,
                {"print_stats": stats},
                connection=connection,
                provider=PrinterProvider.MOONRAKER,
            )

        async def start(*, ago: timedelta) -> PrintJob:
            requested = utcnow() - timedelta(seconds=5)
            job = running(
                printer,
                source="vault",
                state=PrintJobState.STARTED,
                started_at=requested + timedelta(seconds=1),
                spool_selection_target="target",
                start_requested_at=requested,
                start_confirmed_at=requested + timedelta(seconds=1),
            )
            cancel(printer)
            db_session.exec(
                update(PrintJob)
                .where(col(PrintJob.id) == job.id)
                .values(
                    start_requested_at=requested - ago,
                    started_at=requested - ago,
                    finished_at=utcnow() - ago,
                )
            )
            db_session.commit()
            return job

        return start, report

    @pytest.mark.asyncio
    async def test_a_short_print_after_the_cancel_is_recorded_by_its_elapsed_time(
        self, printer, unnamed
    ) -> None:
        start, report = unnamed
        job = await start(ago=timedelta(seconds=40))

        await report(state="printing", filename=FILE, total_duration=2.0)
        final = {"state": "complete", "total_duration": 20.0, "filament_used": 50.0}
        await report(**final)
        await report(**final)

        cancelled, external = _recorded_on(printer)
        assert (cancelled.id, cancelled.state) == (job.id, PrintJobState.CANCELLED)
        assert cancelled.actual_duration_s is None
        assert (external.source, external.state) == (
            "external",
            PrintJobState.COMPLETED,
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("elapsed", [(44.0,), (0.0, 6.0)], ids=["old", "late"])
    async def test_a_print_older_than_the_cancel_stays_the_cancelled_one(
        self, printer, unnamed, elapsed
    ) -> None:
        start, report = unnamed
        ago = timedelta(seconds=40 if len(elapsed) == 1 else 0)
        job = await start(ago=ago)

        for seconds in elapsed:
            await report(state="printing", filename=FILE, total_duration=seconds)
        await report(state="cancelled", total_duration=elapsed[-1])

        assert [recorded.id for recorded in _recorded_on(printer)] == [job.id]

    @pytest.mark.asyncio
    async def test_an_unnamed_print_without_elapsed_time_is_left_to_the_history(
        self, printer, unnamed, db_session
    ) -> None:
        start, report = unnamed
        job = await start(ago=timedelta(seconds=40))
        await report(state="printing", filename=FILE)
        db_session.exec(delete(PrinterHistorySync))
        db_session.commit()

        await report(state="complete")

        assert [recorded.id for recorded in _recorded_on(printer)] == [job.id]
        db_session.expire_all()
        assert db_session.get(PrinterHistorySync, printer.id).requested_at is not None

    @pytest.mark.asyncio
    async def test_a_cancel_reported_only_once_over_is_left_to_the_history(
        self, printer, unnamed, db_session
    ) -> None:
        start, report = unnamed
        job = await start(ago=timedelta(0))
        db_session.exec(delete(PrinterHistorySync))
        db_session.commit()

        await report(state="cancelled", filename=FILE, total_duration=7.0)

        assert [recorded.id for recorded in _recorded_on(printer)] == [job.id]
        db_session.expire_all()
        assert db_session.get(PrinterHistorySync, printer.id).requested_at is not None

    def test_an_unnamed_run_long_after_a_cancel_is_another_print(
        self, hub, printer, running
    ) -> None:
        finished = utcnow() - timedelta(minutes=5)
        job = running(
            printer,
            source="vault",
            state=PrintJobState.CANCELLED,
            start_requested_at=finished - timedelta(seconds=5),
            start_confirmed_at=finished - timedelta(seconds=4),
            started_at=finished - timedelta(seconds=4),
            finished_at=finished,
        )

        self._report(hub, printer, "printing")

        cancelled, other = _recorded_on(printer)
        assert cancelled.id == job.id
        assert (other.source, other.state) == ("external", PrintJobState.PRINTING)

    @pytest.mark.parametrize(
        ("offset", "known"),
        [
            (timedelta(0), False),
            (timedelta(microseconds=1), False),
            (timedelta(hours=1), False),
            (timedelta(hours=1), True),
        ],
    )
    def test_reconnect_respects_cancelled_run_identity(
        self, hub, printer, running, db_session, offset, known
    ) -> None:
        finished = utcnow() - timedelta(minutes=2)
        started = finished + offset
        job = running(
            printer,
            source="vault",
            state=PrintJobState.CANCELLED,
            start_requested_at=finished - timedelta(seconds=5),
            start_confirmed_at=finished - timedelta(seconds=4),
            started_at=finished - timedelta(seconds=4),
            finished_at=finished,
            last_run_before_start={
                "state": "standby",
                "filename": None,
                "history_empty": True,
            },
            provider_job_id="00000A" if known else None,
            provider_started_at=started if known else None,
        )
        for _ in range(2):
            self._report(
                hub,
                printer,
                "cancelled",
                run_id="00000A",
                run_started_at=started.timestamp(),
                **self.FINAL,
            )

        original, *others = _recorded_on(printer)
        assert (original.id, original.state) == (job.id, PrintJobState.CANCELLED)
        if known or not offset:
            assert others == []
            measured = original
        else:
            assert original.provider_job_id is None
            assert original.filament_used_mm is None
            [measured] = others
            assert measured.source == "external"
        assert measured.provider_job_id == "00000A"
        assert (measured.actual_duration_s, measured.filament_used_mm) == (90, 1000.0)
        assert db_session.exec(select(SpoolConsumptionReceipt)).all() == []

    def test_cancelled_run_identity_rolls_back_with_its_measurement(
        self, hub, printer, running, cancel
    ) -> None:
        requested = utcnow() - timedelta(seconds=10)
        job = running(
            printer,
            source="vault",
            start_requested_at=requested,
            start_confirmed_at=requested + timedelta(seconds=1),
            started_at=requested + timedelta(seconds=1),
            last_run_before_start={
                "state": "standby",
                "filename": None,
                "history_empty": True,
            },
        )
        cancel(printer)
        stats = {
            "run_id": "00000A",
            "run_started_at": (requested + timedelta(milliseconds=100)).timestamp(),
            "total_duration": 5.0,
            "filament_used": 0.0,
        }

        def reject_measurement(session):
            if session.get_one(PrintJob, job.id).filament_used_mm is not None:
                raise RuntimeError("measurement commit refused")

        def recorded():
            with get_session_factory().session() as session:
                return (
                    session.get_one(PrintJob, job.id),
                    session.exec(select(ProductionAttempt)).one(),
                )

        event.listen(Session, "before_commit", reject_measurement)
        try:
            with pytest.raises(RuntimeError, match="measurement commit refused"):
                self._report(hub, printer, "cancelled", **stats)
        finally:
            event.remove(Session, "before_commit", reject_measurement)

        for row in recorded():
            assert row.state == PrintJobState.CANCELLED
            assert (row.provider_job_id, row.provider_started_at) == (None, None)
            assert (row.actual_duration_s, row.filament_used_mm) == (None, None)

        self._report(hub, printer, "cancelled", **stats)

        for row in recorded():
            assert row.state == PrintJobState.CANCELLED
            assert row.provider_job_id == stats["run_id"]
            assert row.provider_started_at == (
                requested + timedelta(milliseconds=100)
            ).replace(tzinfo=None)
            assert (row.actual_duration_s, row.filament_used_mm) == (5, 0.0)

    def test_the_final_report_records_what_the_print_used(
        self, hub, printer, running, cancel, db_session
    ) -> None:
        job = running(printer, source="vault")
        self._report(hub, printer, "printing", **self.RUN)
        cancel(printer)

        self._report(hub, printer, "cancelled", **self.RUN, **self.FINAL)

        [recorded] = _recorded_on(printer)
        assert (recorded.id, recorded.state) == (job.id, PrintJobState.CANCELLED)
        assert (recorded.actual_duration_s, recorded.filament_used_mm) == (90, 1000.0)
        assert recorded.filament_used_g == pytest.approx(2.98, abs=0.01)
        attempt = db_session.exec(select(ProductionAttempt)).one()
        assert (attempt.actual_duration_s, attempt.filament_used_mm) == (90, 1000.0)

    def test_the_final_report_leaves_the_cancellation_as_it_was(
        self, hub, printer, running, cancel, db_session
    ) -> None:
        running(printer, source="vault")
        self._report(hub, printer, "printing", **self.RUN)
        cancel(printer)
        [before] = _recorded_on(printer)

        self._report(hub, printer, "cancelled", **self.RUN, **self.FINAL)

        [after] = _recorded_on(printer)
        assert after.finished_at == before.finished_at
        assert after.operator_gate_state is OperatorGateState.PENDING
        assert db_session.get(PrinterDispatchLease, printer.id) is None

    def test_a_repeated_final_report_changes_nothing(
        self, hub, printer, running, cancel
    ) -> None:
        running(printer)
        self._report(hub, printer, "printing", **self.RUN)
        cancel(printer)
        self._report(hub, printer, "cancelled", **self.RUN, **self.FINAL)
        [before] = _recorded_on(printer)

        self._report(hub, printer, "cancelled", **self.RUN, **self.FINAL)

        [after] = _recorded_on(printer)
        assert after.model_dump() == before.model_dump()

    def test_the_final_report_draws_on_no_spool(
        self, hub, printer, running, cancel, db_session
    ) -> None:
        running(printer, source="vault", spool_id=1)
        self._report(hub, printer, "printing", **self.RUN)
        cancel(printer)

        for _ in range(2):
            reconciled = hub._sync_active_job_db(
                printer.id, "cancelled", FILE, 0.5, {**self.RUN, **self.FINAL}
            )
            assert reconciled is None

        assert db_session.exec(select(SpoolConsumptionReceipt)).all() == []

    def test_the_final_report_corrects_the_cost_of_the_print(
        self, hub, printer, running, cancel
    ) -> None:
        running(
            printer,
            actual_duration_s=30,
            filament_used_mm=100.0,
            filament_used_g=0.3,
            production_rates={
                "currency": "USD",
                "machine_per_hour": 40,
                "material_per_kg": 1000,
                "slicer_seconds": 7200,
                "slicer_grams": 200,
            },
        )
        self._report(hub, printer, "printing", **self.RUN)
        cancel(printer)

        self._report(hub, printer, "cancelled", **self.RUN, **self.FINAL)

        [recorded] = _recorded_on(printer)
        assert recorded.production_cost is not None
        assert recorded.production_cost["machine"] == pytest.approx(1.0)
        assert recorded.production_cost["material"] == pytest.approx(2.98, abs=0.01)

    def test_the_final_report_reopens_a_settled_expense(
        self, hub, printer, running, cancel, db_session
    ) -> None:
        running(printer)
        self._report(hub, printer, "printing", **self.RUN)
        cancel(printer)
        settlement = db_session.exec(select(AttemptSettlement)).one()
        settlement.due_at = None
        db_session.commit()

        self._report(hub, printer, "cancelled", **self.RUN, **self.FINAL)

        db_session.refresh(settlement)
        assert settlement.due_at is not None

    def test_another_print_of_the_file_lends_it_nothing(
        self, hub, printer, running, cancel
    ) -> None:
        job = running(printer)
        self._report(hub, printer, "printing", **self.RUN)
        cancel(printer)

        self._report(
            hub,
            printer,
            "cancelled",
            run_id="00000B",
            run_started_at=1_700_005_000.0,
            **self.FINAL,
        )

        cancelled, other = _recorded_on(printer)
        assert (cancelled.id, cancelled.filament_used_mm) == (job.id, None)
        assert other.filament_used_mm == 1000.0

    def test_a_job_cancelled_before_it_ran_takes_no_measurement(
        self, hub, printer, running
    ) -> None:
        running(
            printer,
            source="vault",
            state=PrintJobState.CANCELLED,
            started_at=None,
            finished_at=utcnow(),
        )

        self._report(hub, printer, "cancelled", **self.FINAL)

        assert _recorded_on(printer)[0].filament_used_mm is None

    def test_a_restarted_process_does_not_guess_without_an_identity(
        self, hub, octoprint, running, cancel
    ) -> None:
        running(octoprint)
        cancel(octoprint)

        self._report(hub, octoprint, "cancelled", **self.FINAL)

        [recorded] = _recorded_on(octoprint)
        assert (recorded.actual_duration_s, recorded.filament_used_mm) == (None, None)

    @pytest.mark.asyncio
    async def test_an_unnamed_later_run_leaves_the_watched_cancellation_intact(
        self, hub, printer, running, cancel
    ) -> None:
        job = running(printer)
        await hub._sync_active_job(printer.id, "printing", FILE, 0.5, {})
        cancel(printer)

        await hub._sync_active_job(
            printer.id,
            "cancelled",
            None,
            1.0,
            {"run_id": "00000B", "run_started_at": utcnow().timestamp(), **self.FINAL},
        )

        [recorded] = _recorded_on(printer)
        assert (recorded.id, recorded.state) == (job.id, PrintJobState.CANCELLED)
        assert (recorded.provider_job_id, recorded.provider_started_at) == (None, None)
        assert (recorded.actual_duration_s, recorded.filament_used_mm) == (None, None)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("filename", [FILE, None], ids=["named", "unnamed"])
    async def test_a_watched_print_needs_no_identity(
        self, hub, octoprint, running, cancel, filename
    ) -> None:
        running(octoprint)
        await hub._sync_active_job(octoprint.id, "printing", FILE, 0.5, {})
        cancel(octoprint)

        for stats in (self.FINAL, {"total_duration": 500.0, "filament_used": 9000.0}):
            await hub._sync_active_job(
                octoprint.id, "cancelled", filename, 0.5, stats, force_reconcile=True
            )

        [recorded] = _recorded_on(octoprint)
        assert (recorded.actual_duration_s, recorded.filament_used_mm) == (90, 1000.0)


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


class TestBedAfterAPrintStartedAtThePrinter:
    """The part is on the bed whoever started the print."""

    @pytest.fixture
    def printer(self, make_printer: MakePrinter) -> Printer:
        return make_printer(operator_release_required=True)

    @pytest.fixture
    def watched(self, make_printer: MakePrinter) -> Printer:
        """A printer of a brand PrintStash only watches until told otherwise."""
        return make_printer(provider=PrinterProvider.DUET)

    @pytest.fixture
    def grant_queue(self, monkeypatch: pytest.MonkeyPatch):
        def grant(printer: Printer) -> None:
            monkeypatch.setitem(
                settings.frozen.native_printer_queues,
                f"duet:{printer.id}:{printer.duet_url}",
                SecretStr("enabled"),
            )

        return grant

    @staticmethod
    def _gates(printer: Printer) -> list[OperatorGateState]:
        return [job.operator_gate_state for job in _recorded_on(printer)]

    @pytest.mark.parametrize("ending", ["complete", "cancelled", "error"])
    def test_every_ending_holds_the_bed(
        self, hub: PrinterHub, printer: Printer, ending: str
    ) -> None:
        hub._sync_active_job_db(printer.id, "printing", FILE, 0.5, {})

        hub._sync_active_job_db(printer.id, ending, FILE, 1.0, {})

        [job] = _recorded_on(printer)
        assert (job.source, job.operator_gate_state) == (
            "external",
            OperatorGateState.PENDING,
        )

    def test_an_end_reported_after_a_restart_holds_the_bed(
        self, hub: PrinterHub, printer: Printer, running
    ) -> None:
        running(printer)

        hub._sync_active_job_db(printer.id, "complete", FILE, 1.0, {})

        assert self._gates(printer) == [OperatorGateState.PENDING]

    def test_a_print_that_vanishes_holds_the_bed(
        self, hub: PrinterHub, printer: Printer, running
    ) -> None:
        running(printer)

        hub._sync_active_job_db(printer.id, "standby", None, 0.0, {})

        [job] = _recorded_on(printer)
        assert (job.error, job.operator_gate_state) == (
            "provider_job_disappeared",
            OperatorGateState.PENDING,
        )

    def test_a_print_another_replaced_asks_nothing(
        self, hub: PrinterHub, watched: Printer, grant_queue
    ) -> None:
        """Somebody cleared the bed to start the later one."""
        grant_queue(watched)
        hub._sync_active_job_db(watched.id, "printing", FILE, 0.5, {})

        hub._sync_active_job_db(watched.id, "printing", "next.gcode", 0.1, {})

        first, second = _recorded_on(watched)
        assert (first.state, second.state) == (
            PrintJobState.FAILED,
            PrintJobState.PRINTING,
        )
        assert self._gates(watched) == [OperatorGateState.NOT_REQUIRED] * 2

    @pytest.fixture
    def waiting(self, running):
        """A print that ended an hour ago, with what the operator said of its bed."""

        def _waiting(printer: Printer, gate: OperatorGateState) -> PrintJob:
            ended = utcnow() - timedelta(hours=1)
            return running(
                printer,
                state=PrintJobState.COMPLETED,
                source="vault",
                started_at=ended - timedelta(hours=1),
                finished_at=ended,
                operator_gate_state=gate,
            )

        return _waiting

    @pytest.mark.parametrize("ending", ["complete", "cancelled", "error"])
    def test_one_bed_waits_for_one_release(
        self, hub: PrinterHub, printer: Printer, waiting, ending: str
    ) -> None:
        waiting(printer, OperatorGateState.PENDING)

        for state in ("printing", ending):
            hub._sync_active_job_db(printer.id, state, "next.gcode", 0.5, {})

        assert self._gates(printer) == [
            OperatorGateState.NOT_REQUIRED,
            OperatorGateState.PENDING,
        ]

    def test_a_later_print_that_vanishes_takes_over_the_release(
        self, hub: PrinterHub, printer: Printer, waiting
    ) -> None:
        waiting(printer, OperatorGateState.PENDING)
        hub._sync_active_job_db(printer.id, "printing", "next.gcode", 0.5, {})

        hub._sync_active_job_db(printer.id, "standby", None, 0.0, {})

        assert self._gates(printer) == [
            OperatorGateState.NOT_REQUIRED,
            OperatorGateState.PENDING,
        ]

    @pytest.mark.parametrize(
        "gate", [OperatorGateState.HELD, OperatorGateState.RELEASED]
    )
    def test_a_later_print_keeps_what_the_operator_decided(
        self, hub: PrinterHub, printer: Printer, waiting, gate: OperatorGateState
    ) -> None:
        waiting(printer, gate)

        for state in ("printing", "complete"):
            hub._sync_active_job_db(printer.id, state, "next.gcode", 0.5, {})

        assert self._gates(printer) == [gate, OperatorGateState.PENDING]

    def test_a_later_print_that_asks_nothing_leaves_the_release_waiting(
        self, hub: PrinterHub, printer: Printer, waiting, db_session: Session
    ) -> None:
        waiting(printer, OperatorGateState.PENDING)
        printer.operator_release_required = False
        db_session.add(printer)
        db_session.commit()

        for state in ("printing", "complete"):
            hub._sync_active_job_db(printer.id, state, "next.gcode", 0.5, {})

        assert self._gates(printer) == [
            OperatorGateState.PENDING,
            OperatorGateState.NOT_REQUIRED,
        ]

    def test_a_print_on_another_printer_leaves_the_release_waiting(
        self, hub: PrinterHub, printer: Printer, make_printer: MakePrinter, waiting
    ) -> None:
        waiting(printer, OperatorGateState.PENDING)
        other = make_printer(operator_release_required=True)

        for state in ("printing", "complete"):
            hub._sync_active_job_db(other.id, state, "next.gcode", 0.5, {})

        assert self._gates(printer) == [OperatorGateState.PENDING]

    def test_a_print_first_seen_already_ended_asks_nothing(
        self, hub: PrinterHub, printer: Printer
    ) -> None:
        """A printer repeats its last result for days."""
        hub._sync_active_job_db(printer.id, "complete", FILE, 1.0, {})

        assert self._gates(printer) in ([], [OperatorGateState.NOT_REQUIRED])

    def test_a_printer_that_asks_for_no_release_is_left_free(
        self, hub: PrinterHub, make_printer: MakePrinter, running
    ) -> None:
        printer = make_printer(operator_release_required=False)
        running(printer)

        hub._sync_active_job_db(printer.id, "complete", FILE, 1.0, {})

        assert self._gates(printer) == [OperatorGateState.NOT_REQUIRED]

    @pytest.mark.parametrize(
        ("granted", "gate"),
        [
            pytest.param(False, OperatorGateState.NOT_REQUIRED, id="only-watched"),
            pytest.param(True, OperatorGateState.PENDING, id="queue-granted"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_watched_printer_holds_only_where_the_queue_may_start(
        self,
        hub: PrinterHub,
        watched: Printer,
        grant_queue,
        granted: bool,
        gate: OperatorGateState,
    ) -> None:
        if granted:
            grant_queue(watched)

        for state in ("printing", "complete"):
            await hub._handle_status(
                watched.id, {"print_stats": {"state": state, "filename": FILE}}
            )

        assert self._gates(watched) == [gate]

    @pytest.mark.parametrize(
        ("role", "status", "gate"),
        [
            pytest.param(None, 403, OperatorGateState.PENDING, id="stranger"),
            pytest.param(PrinterRole.VIEW, 403, OperatorGateState.PENDING, id="view"),
            pytest.param(
                PrinterRole.PRINT, 200, OperatorGateState.RELEASED, id="print"
            ),
        ],
    )
    def test_releasing_it_needs_the_print_role_only(
        self,
        hub: PrinterHub,
        client: TestClient,
        db_session: Session,
        printer: Printer,
        role: PrinterRole | None,
        status: int,
        gate: OperatorGateState,
    ) -> None:
        """No Model stands behind it, so no collection can decide who answers."""
        hub._sync_active_job_db(printer.id, "printing", FILE, 0.5, {})
        hub._sync_active_job_db(printer.id, "complete", FILE, 1.0, {})
        [job] = _recorded_on(printer)
        member = build_user(db_session, "member", superuser=False)
        if role is not None:
            grant_printer_role(db_session, member, printer, role)
        token = create_access_token(
            member.id, member.username, "write", auth_version=member.auth_version
        )

        response = client.post(
            f"/api/v1/fleet/queue/{job.id}/operator-decision",
            headers={"Authorization": f"Bearer {token}"},
            json={"action": "release"},
        )

        assert response.status_code == status, response.text
        assert self._gates(printer) == [gate]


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

    @pytest.fixture
    def report_run(self, hub: PrinterHub, monkeypatch):
        """Name the run only after the printer was matched to the command."""
        ticks = count(100.0, 10.0)
        monkeypatch.setattr(
            printer_hub, "time", SimpleNamespace(monotonic=lambda: next(ticks))
        )

        async def _report_run(
            printer: Printer, state: str, started: datetime, run_id: str
        ) -> None:
            connection = object()
            hub._status_connections[printer.id] = connection
            for frame in (
                {"state": "printing", "filename": FILE},
                {
                    "state": state,
                    "run_id": run_id,
                    "run_started_at": started.replace(tzinfo=UTC).timestamp(),
                },
            ):
                await hub._handle_status(
                    printer.id,
                    {"print_stats": frame, "virtual_sdcard": {"progress": 0.5}},
                    connection=connection,
                    provider=PrinterProvider.MOONRAKER,
                )

        return _report_run

    @pytest.fixture
    def commanded(self, running):
        def _commanded(printer: Printer) -> PrintJob:
            now = utcnow().replace(tzinfo=None)
            return running(
                printer,
                source="vault",
                state=PrintJobState.STARTED,
                progress=0.0,
                spool_selection_target="target",
                start_requested_at=now - timedelta(seconds=5),
                start_confirmed_at=now - timedelta(seconds=4),
            )

        return _commanded

    @pytest.mark.asyncio
    async def test_the_command_waits_again_when_the_run_was_retried(
        self,
        hub: PrinterHub,
        client: TestClient,
        auth_headers: dict[str, str],
        make_printer: MakePrinter,
        running,
        commanded,
        report_run,
        history,
    ) -> None:
        printer = make_printer()
        run_start = utcnow().replace(tzinfo=None) - timedelta(hours=1)
        retried = running(
            printer, source="vault", dispatch_claimed_at=run_start, plate_index=None
        )
        hub._sync_active_job_db(
            printer.id,
            "error",
            FILE,
            0.5,
            {
                "run_id": "00000A",
                "run_started_at": run_start.replace(tzinfo=UTC).timestamp(),
            },
        )
        response = client.post(
            f"/api/v1/fleet/queue/{retried.id}/retry", headers=auth_headers
        )
        assert response.status_code == 200, response.text
        commanded(printer)

        await report_run(printer, "printing", run_start, "00000A")

        assert sorted(history(printer.id)) == [(FILE, "queued"), (FILE, "started")]

    @pytest.mark.asyncio
    async def test_the_command_waits_again_when_the_state_proves_no_run(
        self, make_printer: MakePrinter, commanded, report_run, history
    ) -> None:
        printer = make_printer()
        commanded(printer)

        await report_run(printer, "failed", utcnow() - timedelta(hours=1), "00000A")

        assert history(printer.id) == [(FILE, "started")]

    def test_the_command_waits_again_when_the_actual_run_is_requeued(
        self,
        hub: PrinterHub,
        make_printer: MakePrinter,
        running,
        provisional,
        history,
        monkeypatch,
    ) -> None:
        printer = make_printer()
        commanded = provisional(printer)
        running(printer, provider_job_id="00000A", provider_started_at=self.RUN_START)
        lock_job = production_attempts.lock_job

        def requeued_first(session: Session, job_id: int) -> PrintJob | None:
            job = lock_job(session, job_id)
            assert job is not None
            job.state = PrintJobState.QUEUED
            return job

        monkeypatch.setattr(production_attempts, "lock_job", requeued_first)

        hub._sync_active_job_db(
            printer.id, "printing", FILE, 0.5, self._report(commanded)
        )

        assert (FILE, "started") in history(printer.id)


RUN_START = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC).timestamp()
IDENTITIES = [
    pytest.param(
        PrinterProvider.MOONRAKER,
        {"run_id": "00000A", "run_started_at": RUN_START},
        id="run-id-with-start",
    ),
    pytest.param(PrinterProvider.PRUSALINK, {"run_id": "41"}, id="run-id"),
    pytest.param(
        PrinterProvider.BAMBU_LAN,
        {"external_subtask_id": "425809", "run_started_at": RUN_START},
        id="typed-identity",
    ),
    pytest.param(PrinterProvider.OCTOPRINT, {}, id="filename-only"),
]
NEXT_RUN: dict[PrinterProvider, dict[str, object]] = {
    PrinterProvider.MOONRAKER: {
        "run_id": "00000B",
        "run_started_at": RUN_START + 3600,
    },
    PrinterProvider.PRUSALINK: {"run_id": "42"},
    PrinterProvider.BAMBU_LAN: {
        "external_subtask_id": "425810",
        "run_started_at": RUN_START + 3600,
    },
    PrinterProvider.OCTOPRINT: {},
}


class TestRunOutsideHistory:
    """A printer still showing a finished print does not bring it back."""

    @pytest.fixture
    def report(self, hub: PrinterHub, monkeypatch):
        """Deliver one status report, ten seconds after the previous one."""
        clock = SimpleNamespace(now=100.0)
        monkeypatch.setattr(
            printer_hub, "time", SimpleNamespace(monotonic=lambda: clock.now)
        )

        async def _report(
            printer: Printer, state: str, filename: str = FILE, **run: object
        ) -> None:
            clock.now += 10
            await hub._handle_status(
                printer.id,
                {
                    "print_stats": {"state": state, "filename": filename, **run},
                    "virtual_sdcard": {"progress": 1.0 if state == "complete" else 0.5},
                },
                provider=printer.provider,
            )

        return _report

    @pytest.fixture
    def dispatched(
        self, db_session: Session, make_model: MakeModel, make_print_job: MakePrintJob
    ) -> Callable[..., tuple[PrintJob, File]]:
        """A started Library print whose file can really be purged."""

        def _dispatched(
            printer: Printer, filename: str = FILE, **overrides: Any
        ) -> tuple[PrintJob, File]:
            file = build_stored_file(
                db_session,
                get_backend(),
                make_model(filename),
                filename=filename,
                file_type=FileType.GCODE,
                data=b"G28",
            )
            job = make_print_job(
                file,
                printer=printer,
                state=PrintJobState.STARTED,
                source="vault",
                started_at=utcnow(),
                **overrides,
            )
            return job, file

        return _dispatched

    @pytest.fixture
    def purge(self, client: TestClient, auth_headers: dict[str, str]):
        def _purge(file: File) -> None:
            url = f"/api/v1/models/{file.model_id}"
            assert client.delete(url, headers=auth_headers).is_success
            purged = client.delete(f"{url}/purge", headers=auth_headers)
            assert purged.status_code == 200, purged.text

        return _purge

    @pytest.fixture
    def attempts(self, db_session: Session):
        def _attempts() -> list[tuple[str, PrintJobState]]:
            db_session.expire_all()
            rows = db_session.exec(
                select(ProductionAttempt).order_by(col(ProductionAttempt.id))
            )
            return [(row.remote_filename, row.state) for row in rows]

        return _attempts

    @staticmethod
    def _bound(identity: dict[str, object]) -> dict[str, Any]:
        """What dispatch stores so that a typed Bambu report finds its job."""
        subtask = identity.get("external_subtask_id")
        return {"provider_job_id": subtask, "plate_index": 1} if subtask else {}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("provider", "identity"), IDENTITIES)
    async def test_a_purged_print_is_not_recorded_again(
        self,
        make_printer: MakePrinter,
        report,
        dispatched,
        purge,
        history,
        attempts,
        provider: PrinterProvider,
        identity: dict[str, object],
    ) -> None:
        printer = make_printer(provider=provider)
        _job, file = dispatched(printer, **self._bound(identity))
        await report(printer, "printing", **identity)
        await report(printer, "complete", **identity)
        assert history(printer.id) == [(FILE, "completed")]
        purge(file)

        for _ in range(3):
            await report(printer, "complete", **identity)

        assert history(printer.id) == []
        assert attempts() == [(FILE, PrintJobState.COMPLETED)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("provider", "identity"), IDENTITIES)
    async def test_the_next_print_shows_on_its_first_report(
        self,
        make_printer: MakePrinter,
        report,
        dispatched,
        purge,
        history,
        provider: PrinterProvider,
        identity: dict[str, object],
    ) -> None:
        printer = make_printer(provider=provider)
        _job, file = dispatched(printer, **self._bound(identity))
        await report(printer, "printing", **identity)
        await report(printer, "complete", **identity)
        purge(file)
        for _ in range(3):
            await report(printer, "complete", **identity)

        await report(printer, "printing", "next.gcode", **NEXT_RUN[provider])

        assert history(printer.id) == [("next.gcode", "printing")]

    @pytest.mark.asyncio
    async def test_a_print_deleted_from_history_stays_deleted(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        make_printer: MakePrinter,
        report,
        dispatched,
        history,
    ) -> None:
        printer = make_printer()
        run = {"run_id": "00000A", "run_started_at": RUN_START}
        job, _file = dispatched(printer)
        await report(printer, "printing", **run)
        await report(printer, "complete", **run)
        deleted = client.delete(
            f"/api/v1/admin/print_jobs/{job.id}", headers=auth_headers
        )
        assert deleted.status_code == 204, deleted.text

        for _ in range(3):
            await report(printer, "complete", **run)
        assert history(printer.id) == []

        await report(printer, "printing", "next.gcode", **NEXT_RUN[printer.provider])

        assert history(printer.id) == [("next.gcode", "printing")]

    @pytest.mark.asyncio
    async def test_an_identity_that_arrives_late_names_the_same_print(
        self, make_printer: MakePrinter, report, dispatched, purge, history
    ) -> None:
        printer = make_printer()
        _job, file = dispatched(printer)
        await report(printer, "printing")
        await report(printer, "complete")
        purge(file)

        await report(printer, "complete", run_id="00000A", run_started_at=RUN_START)

        assert history(printer.id) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("provider", "first", "second"),
        [
            pytest.param(
                PrinterProvider.MOONRAKER,
                {"run_id": "00000A", "run_started_at": RUN_START},
                {"run_id": "00000A", "run_started_at": RUN_START + 3600},
                id="another-start",
            ),
            pytest.param(
                PrinterProvider.PRUSALINK,
                {"run_id": "41"},
                {"run_id": "42"},
                id="another-run-id",
            ),
            pytest.param(
                PrinterProvider.BAMBU_LAN,
                {"external_subtask_id": "425809"},
                {"external_subtask_id": "425810"},
                id="another-typed-identity",
            ),
        ],
    )
    async def test_a_reprint_finished_unseen_is_recorded(
        self,
        make_printer: MakePrinter,
        report,
        dispatched,
        purge,
        history,
        provider: PrinterProvider,
        first: dict[str, object],
        second: dict[str, object],
    ) -> None:
        printer = make_printer(provider=provider)
        _job, file = dispatched(printer, **self._bound(first))
        await report(printer, "printing", **first)
        await report(printer, "complete", **first)
        purge(file)

        await report(printer, "complete", **second)

        assert history(printer.id) == [(FILE, "completed")]

    @pytest.mark.asyncio
    async def test_a_filename_alone_names_only_the_last_print(
        self, make_printer: MakePrinter, report, dispatched, purge, history
    ) -> None:
        printer = make_printer(provider=PrinterProvider.OCTOPRINT)
        _job, file = dispatched(printer)
        await report(printer, "printing")
        await report(printer, "complete")
        dispatched(printer, "other.gcode")
        await report(printer, "printing", "other.gcode")
        await report(printer, "complete", "other.gcode")
        purge(file)

        await report(printer, "complete")

        assert sorted(history(printer.id)) == [
            (FILE, "completed"),
            ("other.gcode", "completed"),
        ]

    @pytest.mark.asyncio
    async def test_a_finished_print_is_not_the_cancelled_one(
        self, make_printer: MakePrinter, report, dispatched, purge, history
    ) -> None:
        printer = make_printer(provider=PrinterProvider.OCTOPRINT)
        _job, file = dispatched(printer)
        await report(printer, "printing")
        await report(printer, "cancelled")
        purge(file)

        await report(printer, "complete")

        assert history(printer.id) == [(FILE, "completed")]

    @pytest.mark.asyncio
    async def test_a_typed_identity_with_another_start_is_recorded(
        self, make_printer: MakePrinter, report, dispatched, purge, history
    ) -> None:
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        run = {"external_subtask_id": "425809", "run_started_at": RUN_START}
        _job, file = dispatched(printer, **self._bound(run))
        await report(printer, "printing", **run)
        await report(printer, "complete", **run)
        purge(file)

        await report(printer, "complete", **{**run, "run_started_at": RUN_START + 3600})

        assert history(printer.id) == [(FILE, "completed")]

    @pytest.mark.asyncio
    async def test_a_print_that_reappears_without_a_run_id_is_followed(
        self, make_printer: MakePrinter, report, dispatched, purge, history
    ) -> None:
        printer = make_printer(provider=PrinterProvider.BAMBU_LAN)
        run = {"external_task_id": "0", "run_started_at": RUN_START}
        _job, file = dispatched(printer)
        await report(printer, "printing", **run)
        await report(printer, "standby", **run)
        purge(file)

        await report(printer, "printing", **run)
        assert history(printer.id) == [(FILE, "printing")]
        await report(printer, "complete", **run)

        assert history(printer.id) == [(FILE, "completed")]

    @pytest.mark.asyncio
    async def test_another_file_finished_unseen_is_recorded(
        self, make_printer: MakePrinter, report, dispatched, purge, history
    ) -> None:
        printer = make_printer(provider=PrinterProvider.OCTOPRINT)
        _job, file = dispatched(printer)
        await report(printer, "printing")
        await report(printer, "complete")
        purge(file)

        await report(printer, "complete", "other.gcode")

        assert history(printer.id) == [("other.gcode", "completed")]

    @pytest.mark.asyncio
    async def test_the_same_file_on_another_printer_is_recorded(
        self, make_printer: MakePrinter, report, dispatched, purge, history
    ) -> None:
        printer = make_printer(provider=PrinterProvider.OCTOPRINT)
        other = make_printer(provider=PrinterProvider.OCTOPRINT)
        _job, file = dispatched(printer)
        await report(printer, "printing")
        await report(printer, "complete")
        purge(file)

        await report(other, "complete")

        assert history(other.id) == [(FILE, "completed")]

    @pytest.mark.asyncio
    async def test_a_live_reprint_of_the_same_file_is_followed(
        self, make_printer: MakePrinter, report, dispatched, purge, history
    ) -> None:
        printer = make_printer(provider=PrinterProvider.OCTOPRINT)
        _job, file = dispatched(printer)
        await report(printer, "printing")
        await report(printer, "complete")
        purge(file)

        await report(printer, "printing")

        assert history(printer.id) == [(FILE, "printing")]

    @pytest.mark.asyncio
    async def test_a_known_run_reported_live_again_raises_no_error(
        self, hub: PrinterHub, make_printer: MakePrinter, report, dispatched, purge
    ) -> None:
        printer = make_printer()
        run = {"run_id": "00000A", "run_started_at": RUN_START}
        _job, file = dispatched(printer)
        await report(printer, "printing", **run)
        await report(printer, "complete", **run)
        purge(file)

        for _ in range(3):
            await report(printer, "printing", **run)

        assert hub._job_sync_breakers == {}


class TestEndNobodyWatched:
    """A print that ended while PrintStash was away ended before it came back."""

    AWAY = timedelta(hours=2)
    PRINTED = timedelta(minutes=30)

    @pytest.fixture
    def left(self, running):
        """A print PrintStash last heard of when it had just begun."""

        def _left(printer: Printer, **overrides: Any) -> PrintJob:
            began = utcnow() - self.AWAY
            return running(
                printer, **{"started_at": began, "updated_at": began, **overrides}
            )

        return _left

    @pytest.mark.parametrize("ending", ["complete", "cancelled", "error"])
    @pytest.mark.parametrize("clock", [-6, 0, 6])
    def test_it_ended_when_the_printer_had_counted_its_time(
        self, hub: PrinterHub, make_printer: MakePrinter, left, clock: int, ending: str
    ) -> None:
        """The hour the printer shows can be wrong, the seconds it counted are not."""
        printer = make_printer()
        shown = utcnow() - self.AWAY + timedelta(hours=clock)
        job = left(printer, provider_job_id="00001A", provider_started_at=shown)

        hub._sync_active_job_db(
            printer.id,
            ending,
            FILE,
            1.0,
            {
                "run_id": "00001A",
                "run_started_at": shown.replace(tzinfo=UTC).timestamp(),
                "total_duration": self.PRINTED.total_seconds(),
            },
        )

        [ended] = _recorded_on(printer)
        assert ended.finished_at == job.started_at + self.PRINTED

    def test_it_never_ended_before_it_was_last_seen(
        self, hub: PrinterHub, make_printer: MakePrinter, left
    ) -> None:
        printer = make_printer()
        seen = utcnow() - timedelta(minutes=20)
        left(printer, updated_at=seen)

        hub._sync_active_job_db(
            printer.id,
            "complete",
            FILE,
            1.0,
            {"total_duration": self.PRINTED.total_seconds()},
        )

        [ended] = _recorded_on(printer)
        assert ensure_utc(ended.finished_at) == seen

    @pytest.mark.parametrize(
        "stats",
        [
            pytest.param({}, id="no-duration"),
            pytest.param({"total_duration": 86_400.0}, id="longer-than-away"),
        ],
    )
    def test_it_ended_by_the_report_when_nothing_tells_more(
        self, hub: PrinterHub, make_printer: MakePrinter, left, stats
    ) -> None:
        printer = make_printer()
        left(printer)
        before = utcnow()

        hub._sync_active_job_db(printer.id, "complete", FILE, 1.0, stats)

        [ended] = _recorded_on(printer)
        assert before <= ensure_utc(ended.finished_at) <= utcnow()

    @pytest.mark.asyncio
    async def test_a_watched_end_is_the_moment_it_was_reported(
        self, hub: PrinterHub, make_printer: MakePrinter, left
    ) -> None:
        printer = make_printer()
        left(printer)
        stats = {"filename": FILE, "total_duration": self.PRINTED.total_seconds()}
        await hub._handle_status(
            printer.id, {"print_stats": {"state": "printing", **stats}}
        )
        before = utcnow()

        await hub._handle_status(
            printer.id, {"print_stats": {"state": "complete", **stats}}
        )

        [ended] = _recorded_on(printer)
        assert before <= ensure_utc(ended.finished_at) <= utcnow()

    @pytest.mark.asyncio
    async def test_an_end_heard_after_reconnecting_is_not_the_moment_it_was_reported(
        self, hub: PrinterHub, make_printer: MakePrinter, left
    ) -> None:
        """The hub followed this print, but not when it ended."""
        printer = make_printer()
        left(printer)
        stats = {"filename": FILE, "total_duration": self.PRINTED.total_seconds()}
        await hub._handle_status(
            printer.id, {"print_stats": {"state": "printing", **stats}}
        )
        [seen] = _recorded_on(printer)

        await hub._provider_offline(printer.id, "connection lost")
        await hub._handle_status(
            printer.id, {"print_stats": {"state": "complete", **stats}}
        )

        [ended] = _recorded_on(printer)
        assert ended.finished_at == seen.updated_at
