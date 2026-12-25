"""Which recorded job a printer report is about, out of a long print history.

A printer that finished a print repeats its outcome until the next one, so the
job is looked up every few seconds for as long as the printer is on. The lookup
decides who owns a print: a job it overlooks is recorded a second time, and a
job it picks wrongly is closed by another print's result. These cases hold for
every provider, with the job buried in a history of the same file.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    File,
    PrinterProvider,
    PrintJob,
    PrintJobState,
)
from app.db.models.types import DISPATCH_OUTCOME_UNKNOWN, FeedHoldReason
from app.db.session import get_session_factory
from app.modules.printing import dispatch_leases
from app.modules.printing.printer_hub import PrinterHub
from tests.factories.protocols import AGcodeArtifact, MakePrinter, MakePrintJob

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
}
NAMES_ITS_RUNS = [p for p in PrinterProvider if p is not PrinterProvider.OCTOPRINT]


def _printed_at(run: int) -> datetime:
    return FIRST_PRINT + timedelta(hours=run)


def _epoch(run: int) -> float:
    return _printed_at(run).replace(tzinfo=UTC).timestamp()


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

    def _reprinted(provider: PrinterProvider) -> int:
        printer = make_printer(provider=provider)
        for run in range(EARLIER_PRINTS):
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

    def _waiting(printer_id: int, **fields: Any) -> int:
        job = make_print_job(
            artifact,
            **{
                "printer_id": printer_id,
                "state": PrintJobState.PRINTING,
                "source": "vault",
                "remote_filename": FILE,
                "created_at": FIRST_PRINT - timedelta(hours=1),
                "started_at": utcnow() - timedelta(minutes=5),
                **fields,
            },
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


@pytest.mark.parametrize("provider", NAMES_ITS_RUNS, ids=lambda p: p.value)
class TestNamedRun:
    def test_a_run_nobody_recorded_is_recorded_once(
        self, hub: PrinterHub, reprinted, provider: PrinterProvider
    ) -> None:
        printer_id = reprinted(provider)
        unseen = IDENTITIES[provider](EARLIER_PRINTS)

        _report(hub, printer_id, "complete", **unseen)
        _report(hub, printer_id, "complete", **unseen)

        assert len(_states(printer_id)) == EARLIER_PRINTS + 1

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

        _report(
            hub, printer_id, "complete", **IDENTITIES[provider](EARLIER_PRINTS + 1)
        )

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
