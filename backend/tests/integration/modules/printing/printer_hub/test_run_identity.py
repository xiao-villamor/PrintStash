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
from typing import Any

import pytest
from printstash_core.printers.moonraker_runs import RunTracker
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    Printer,
    PrinterDispatchLease,
    PrinterHistorySync,
    PrinterProvider,
    PrintJob,
    PrintJobState,
)
from app.db.session import get_session_factory
from app.modules.printing import dispatch_leases
from app.modules.printing.printer_hub import PrinterHub
from tests.factories import a_gcode_artifact, build_print_job, build_printer
from tests.fakes.printer_hub import build_hub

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


def _confirmed(session: Session, printer: Printer, requested: float) -> PrintJob:
    """A job whose start the printer accepted and has not reported since."""
    at = _naive(requested)
    return build_print_job(
        session,
        a_gcode_artifact(session, "Cube"),
        printer=printer,
        state=PrintJobState.STARTED,
        source="vault",
        remote_filename=FILE,
        started_at=at,
        start_requested_at=at,
        start_confirmed_at=at,
    )


def _admitted(session: Session, printer: Printer) -> PrintJob:
    """A job whose start was sent a moment ago and is still unanswered."""
    job = build_print_job(
        session,
        a_gcode_artifact(session, "Cube"),
        printer=printer,
        state=PrintJobState.UPLOADING,
        source="vault",
        remote_filename=FILE,
        start_requested_at=utcnow(),
    )
    assert printer.id is not None and job.id is not None
    assert dispatch_leases.acquire(session, printer.id, job.id)
    session.commit()
    return job


class TestPrusaLinkEstimates:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("filename", "run_id", "expected"),
        [
            pytest.param(FILE, "41", 25, id="same-job"),
            pytest.param(None, None, 25, id="retired-job"),
            pytest.param(FILE, "42", None, id="reprint"),
            pytest.param("other.gcode", "41", None, id="different-file"),
            pytest.param(FILE, None, None, id="unknown-id"),
        ],
    )
    async def test_keeps_estimates_with_their_run(
        self, hub, make_printer, filename, run_id, expected
    ):
        printer = make_printer(provider=PrinterProvider.PRUSALINK)
        active = {
            "filename": FILE,
            "run_id": "41",
            "state": "printing",
            "slicer_filament_g": 25,
        }
        await hub._handle_status(
            printer.id, {"print_stats": active}, provider=printer.provider
        )
        finished = {"filename": filename, "run_id": run_id, "state": "complete"}

        await hub._handle_status(
            printer.id, {"print_stats": finished}, provider=printer.provider
        )

        [completed] = [
            job
            for job in _recorded_attempts(printer)
            if job.state == PrintJobState.COMPLETED
        ]
        assert completed.filament_g_effective == expected
        assert completed.filament_used_g is None

    @pytest.mark.asyncio
    async def test_counts_rapid_prusalink_reprints(self, hub, make_printer):
        printer = make_printer(provider=PrinterProvider.PRUSALINK)
        first = {
            "state": "complete",
            "filename": FILE,
            "run_id": "41",
            "slicer_filament_g": 10,
        }
        second = {**first, "run_id": "42", "slicer_filament_g": 20}
        await hub._handle_status(
            printer.id, {"print_stats": first}, provider=printer.provider
        )

        await hub._handle_status(
            printer.id, {"print_stats": second}, provider=printer.provider
        )
        await hub._handle_status(
            printer.id, {"print_stats": second}, provider=printer.provider
        )

        assert [
            (job.provider_job_id, job.filament_g_effective)
            for job in _recorded_attempts(printer)
        ] == [("41", 10), ("42", 20)]

    @pytest.mark.asyncio
    async def test_forgets_estimate_when_elapsed_time_restarts(self, hub, make_printer):
        printer = make_printer(provider=PrinterProvider.PRUSALINK)
        start = {
            "state": "printing",
            "filename": FILE,
            "run_id": "41",
            "print_duration": 600,
            "slicer_filament_g": 25,
        }
        await hub._handle_status(
            printer.id, {"print_stats": start}, provider=printer.provider
        )
        restart = {
            "state": "printing",
            "filename": FILE,
            "run_id": "41",
            "print_duration": 1,
        }

        await hub._handle_status(
            printer.id, {"print_stats": restart}, provider=printer.provider
        )
        await hub._handle_status(
            printer.id,
            {"print_stats": {**restart, "state": "complete"}},
            provider=printer.provider,
        )

        [job] = _recorded_attempts(printer)
        assert job.state is PrintJobState.COMPLETED
        assert job.filament_g_effective is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("next_id", "terminal_id"),
        [
            pytest.param("42", None, id="unmatched-new-print"),
            pytest.param("41", "42", id="conflicting-finish"),
        ],
    )
    async def test_does_not_close_a_previous_run_on_an_unmatched_finish(
        self, hub, make_printer, monkeypatch, next_id, terminal_id
    ):
        from app.modules.printing import printer_hub

        monkeypatch.setattr(printer_hub, "_JOB_PROGRESS_WRITE_INTERVAL_S", 600)
        printer = make_printer(provider=PrinterProvider.PRUSALINK)
        first = {
            "state": "printing",
            "filename": FILE,
            "run_id": "41",
            "slicer_filament_g": 10,
        }
        second = {**first, "run_id": next_id, "slicer_filament_g": 20}
        await hub._handle_status(
            printer.id, {"print_stats": first}, provider=printer.provider
        )
        await hub._handle_status(
            printer.id, {"print_stats": second}, provider=printer.provider
        )

        finish = {"state": "complete", "filename": None, "run_id": terminal_id}
        await hub._handle_status(
            printer.id, {"print_stats": finish}, provider=printer.provider
        )

        [original] = _recorded_attempts(printer)
        assert original.provider_job_id == "41"
        assert original.finished_at is None
        assert original.filament_g_effective is None

    @pytest.mark.parametrize("state", ["cancelled", "failed"])
    def test_discards_an_unfinished_estimate(self, hub, make_printer, state):
        printer = make_printer(provider=PrinterProvider.PRUSALINK)
        _tick(hub, printer, "printing", run_id="41", slicer_filament_g=25)

        _tick(hub, printer, state, run_id="41", slicer_filament_g=25)

        [job] = _recorded_attempts(printer)
        assert job.finished_at is not None
        assert job.filament_g_effective is None
        assert job.filament_used_g is None


class TestFormerNames:
    """An OctoPrint job used to lose its folder and a PrusaLink one its long name."""

    async def _names(
        self, hub: PrinterHub, printer: Printer, *reports: dict[str, Any]
    ) -> list[tuple[str, PrintJobState]]:
        assert printer.id is not None
        for stats in reports:
            await hub._handle_status(
                printer.id, {"print_stats": stats}, provider=printer.provider
            )
        return [(job.remote_filename, job.state) for job in _recorded_attempts(printer)]

    @pytest.fixture
    def recorded(self, db_session, make_printer):
        def record(provider: PrinterProvider, **fields: Any) -> Printer:
            printer = make_printer(provider=provider)
            build_print_job(
                db_session,
                a_gcode_artifact(db_session),
                printer_id=printer.id,
                source="external",
                started_at=utcnow(),
                **fields,
            )
            return printer

        return record

    @pytest.mark.asyncio
    async def test_a_finished_octoprint_print_is_not_recorded_again(
        self, hub, recorded
    ):
        printer = recorded(
            PrinterProvider.OCTOPRINT,
            remote_filename="cube.gcode",
            state=PrintJobState.COMPLETED,
            finished_at=utcnow(),
        )

        assert await self._names(
            hub, printer, {"state": "complete", "filename": "parts/cube.gcode"}
        ) == [("parts/cube.gcode", PrintJobState.COMPLETED)]

    @pytest.mark.asyncio
    async def test_a_namesake_in_another_folder_is_its_own_print(self, hub, recorded):
        printer = recorded(
            PrinterProvider.OCTOPRINT,
            remote_filename="cube.gcode",
            state=PrintJobState.PRINTING,
        )

        names = await self._names(
            hub,
            printer,
            {"state": "printing", "filename": "cube.gcode"},
            {"state": "printing", "filename": "parts/cube.gcode"},
        )

        assert [name for name, _state in names] == ["cube.gcode", "parts/cube.gcode"]

    @pytest.mark.asyncio
    async def test_a_sent_print_also_captured_by_its_short_name_ends_once(
        self, db_session, hub, recorded
    ):
        """PrintStash could not match the upload, so it recorded the print again."""
        printer = recorded(
            PrinterProvider.PRUSALINK,
            remote_filename="CUBE~1.BGC",
            state=PrintJobState.PRINTING,
            provider_job_id="41",
        )
        sent = build_print_job(
            db_session,
            a_gcode_artifact(db_session),
            printer_id=printer.id,
            remote_filename="Cube on a plate.bgcode",
            state=PrintJobState.STARTED,
            started_at=utcnow(),
        )
        running = {
            "state": "printing",
            "filename": "Cube on a plate.bgcode",
            "short_filename": "CUBE~1.BGC",
            "run_id": "41",
        }

        await self._names(
            hub,
            printer,
            running,
            {**running, "state": "complete"},
            {"state": "standby", "filename": None, "short_filename": None},
        )

        shown = [
            (job.id, job.state)
            for job in _recorded_attempts(printer)
            if job.dedupe_absorbed_at is None
        ]
        assert shown == [(sent.id, PrintJobState.COMPLETED)]

    @pytest.mark.asyncio
    async def test_another_run_of_a_short_name_is_its_own_print(self, hub, recorded):
        printer = recorded(
            PrinterProvider.PRUSALINK,
            remote_filename="CUBE~1.BGC",
            state=PrintJobState.PRINTING,
            provider_job_id="41",
        )

        names = await self._names(
            hub,
            printer,
            {
                "state": "printing",
                "filename": "Cube on a plate.bgcode",
                "short_filename": "CUBE~1.BGC",
                "run_id": "42",
            },
        )

        assert [name for name, _state in names] == [
            "CUBE~1.BGC",
            "Cube on a plate.bgcode",
        ]


class TestLostConnection:
    @pytest.mark.asyncio
    async def test_a_failure_told_again_after_going_offline_is_one_print(
        self, hub, make_printer
    ):
        printer = make_printer(provider=PrinterProvider.OCTOPRINT)
        failed = {"print_stats": {"state": "error", "filename": FILE}}

        for frame in (
            {"print_stats": {"state": "printing", "filename": FILE}},
            failed,
            {"print_stats": {"state": "shutdown", "filename": None}},
            failed,
            {"print_stats": {"state": "shutdown", "filename": None}},
            {"print_stats": {"state": "standby", "filename": None}},
        ):
            await hub._handle_status(printer.id, frame, provider=printer.provider)

        assert [job.state for job in _recorded_attempts(printer)] == [
            PrintJobState.FAILED
        ]


class TestRunId:
    def test_a_reprint_finished_unseen_is_its_own_attempt(
        self, db_session: Session, hub: PrinterHub
    ) -> None:
        printer = build_printer(db_session, provider=PrinterProvider.PRUSALINK)
        _tick(hub, printer, "printing", run_id="41")
        _tick(hub, printer, "complete", run_id="41")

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

    @pytest.mark.parametrize(
        "provider", [PrinterProvider.MOONRAKER, PrinterProvider.BAMBU_LAN]
    )
    def test_a_run_older_than_the_command_does_not_close_the_new_dispatch(
        self, db_session: Session, hub: PrinterHub, provider: PrinterProvider
    ) -> None:
        """No row carries the older run: it was resolved by hand or restored away."""
        printer = build_printer(db_session, provider=provider)
        dispatched = _confirmed(db_session, printer, START + 3600)

        _tick(hub, printer, "complete", run_id="00000A", run_started_at=START)

        db_session.refresh(dispatched)
        assert dispatched.state is PrintJobState.STARTED
        assert dispatched.finished_at is None

    @pytest.mark.parametrize(
        ("age", "state"),
        [
            pytest.param(16, PrintJobState.STARTED, id="older"),
            pytest.param(15, PrintJobState.COMPLETED, id="within-clock-skew"),
            pytest.param(-3600, PrintJobState.COMPLETED, id="fast-clock"),
            pytest.param(None, PrintJobState.COMPLETED, id="no-start-reported"),
        ],
    )
    def test_an_outcome_closes_a_dispatch_unless_its_run_is_clearly_older(
        self,
        db_session: Session,
        hub: PrinterHub,
        age: int | None,
        state: PrintJobState,
    ) -> None:
        printer = build_printer(db_session)
        dispatched = _confirmed(db_session, printer, START)
        started = {} if age is None else {"run_started_at": START - age}

        _tick(hub, printer, "complete", **started)

        db_session.refresh(dispatched)
        assert dispatched.state is state

    @pytest.mark.parametrize(
        "provider", [PrinterProvider.MOONRAKER, PrinterProvider.BAMBU_LAN]
    )
    def test_a_print_watched_on_a_printer_with_a_slow_clock_is_recorded(
        self, db_session: Session, hub: PrinterHub, provider: PrinterProvider
    ) -> None:
        printer = build_printer(db_session, provider=provider)
        dispatched = _confirmed(db_session, printer, START + 6 * 3600)

        _tick(hub, printer, "printing", run_started_at=START)
        _tick(build_hub(), printer, "complete", run_started_at=START)

        db_session.refresh(dispatched)
        assert dispatched.state is PrintJobState.COMPLETED
        assert len(_recorded_attempts(printer)) == 1

    def test_a_print_nobody_watched_on_a_slow_clock_keeps_its_outcome(
        self, db_session: Session, hub: PrinterHub
    ) -> None:
        """Nothing tells it from an older run, so it is recorded beside the job."""
        printer = build_printer(db_session)
        dispatched = _confirmed(db_session, printer, START + 6 * 3600)

        _tick(hub, printer, "complete", run_id="00000A", run_started_at=START)

        assert [
            (job.id == dispatched.id, job.source, job.state)
            for job in _recorded_attempts(printer)
        ] == [
            (True, "vault", PrintJobState.STARTED),
            (False, "external", PrintJobState.COMPLETED),
        ]

    def test_a_slow_clock_does_not_split_a_print_seen_before_its_answer(
        self, db_session: Session, hub: PrinterHub
    ) -> None:
        """Moonraker often announces the run before it answers the start."""
        printer = build_printer(db_session)
        pending = _admitted(db_session, printer)
        assert pending.id is not None and pending.start_requested_at is not None
        run = {"run_id": "00000A", "run_started_at": START}

        _tick(hub, printer, "printing", **run)
        assert dispatch_leases.confirm_start(
            db_session, pending.id, pending.start_requested_at
        )
        db_session.commit()
        _tick(hub, printer, "printing", **run)
        _tick(hub, printer, "complete", **run)

        [job] = _recorded_attempts(printer)
        assert (job.id, job.state) == (pending.id, PrintJobState.COMPLETED)

    def test_an_older_print_is_recorded_once_the_new_start_is_refused(
        self, db_session: Session, hub: PrinterHub
    ) -> None:
        printer = build_printer(db_session)
        pending = _admitted(db_session, printer)
        run = {"run_id": "00000A", "run_started_at": START}
        _tick(hub, printer, "printing", **run)

        assert dispatch_leases.fail(
            db_session,
            dispatch_leases.DispatchAttempt.of(pending),
            "provider_command_rejected",
        )
        db_session.commit()
        _tick(hub, printer, "printing", **run)

        assert [(job.source, job.state) for job in _recorded_attempts(printer)] == [
            ("vault", PrintJobState.FAILED),
            ("external", PrintJobState.PRINTING),
        ]

    def test_a_run_older_than_the_command_does_not_free_the_printer(
        self, db_session: Session, hub: PrinterHub
    ) -> None:
        """The command is admitted and unanswered, so its reservation must stay."""
        printer = build_printer(db_session)
        pending = _admitted(db_session, printer)

        _tick(hub, printer, "printing", run_id="00000A", run_started_at=START)

        assert db_session.exec(select(PrinterDispatchLease.job_id)).all() == [
            pending.id
        ]
        db_session.refresh(pending)
        assert pending.state is PrintJobState.UPLOADING


class TestAnnouncedRun:
    """Moonraker can announce a print before its status leaves the last one."""

    def test_a_reprint_at_the_printer_keeps_its_own_measurements(
        self, db_session: Session, hub: PrinterHub
    ) -> None:
        printer = build_printer(db_session, provider=PrinterProvider.MOONRAKER)
        tracker = RunTracker()
        shown: dict[str, object] = {"filename": FILE}

        def report(**changes: object) -> None:
            tracker.observe_status({"print_stats": {**shown, **changes}})
            shown.update(changes, **(tracker.changed() or {}))
            _tick(hub, printer, str(shown.pop("state")), **shown)
            shown["state"] = changes.get("state")

        def announce(run_id: str, start: float, status: str) -> None:
            tracker.observe_history_job(
                {
                    "job_id": run_id,
                    "filename": FILE,
                    "start_time": start,
                    "status": status,
                }
            )
            run = tracker.changed()
            if run is not None:
                shown.update(run)
                state = shown.pop("state")
                _tick(hub, printer, str(state), **shown)
                shown["state"] = state

        report(state="printing", total_duration=1.0)
        announce("00001", START, "in_progress")
        report(state="complete", total_duration=100.0, filament_used=1000.0)
        announce("00001", START, "completed")

        announce("00002", START + 130, "in_progress")
        assert len(_recorded_attempts(printer)) == 1
        report(state="printing", total_duration=1.0, filament_used=0.0)
        assert _recorded_attempts(printer)[-1].state is PrintJobState.PRINTING
        report(state="cancelled", total_duration=50.0, filament_used=400.0)
        announce("00002", START + 130, "cancelled")

        assert [
            (job.provider_job_id, job.state, job.actual_duration_s)
            for job in _recorded_attempts(printer)
        ] == [
            ("00001", PrintJobState.COMPLETED, 100),
            ("00002", PrintJobState.CANCELLED, 50),
        ]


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

        asyncio.run(hub._provider_offline(printer.id, "lost"))
        asyncio.run(hub._request_history_after_connect(printer.id))
        assert _sync_request(printer).requested_at > first.requested_at  # type: ignore[union-attr,operator]
