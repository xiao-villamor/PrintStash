"""Physical execution evidence outlives mutable print queue state."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from printstash_core.printers import ProviderRun, RunOutcome, RunSpools
from sqlmodel import Session, col, select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    DispatchResolution,
    PrinterStatus,
    PrintJob,
    PrintJobState,
    RoutingStrategy,
)
from app.db.models.production_attempts import AttemptEnergySource, ProductionAttempt
from app.modules.printing import dispatch_leases, fleet, job_import, production_attempts
from app.modules.printing.printer_hub import PrinterHub
from app.schemas.fleet import QueueJobCreate
from tests.factories.protocols import (
    AGcodeArtifact,
    MakePrinter,
    MakePrinterFile,
    MakePrintJob,
    MakeUser,
)
from tests.fakes.sqlite_work import query_plans, sqlite_work

START = datetime(2026, 1, 1, 12, tzinfo=UTC)
END = START + timedelta(minutes=15)


def _attempts(session: Session) -> list[ProductionAttempt]:
    session.expire_all()
    return list(
        session.exec(select(ProductionAttempt).order_by(col(ProductionAttempt.id)))
    )


class TestProductionAttempts:
    @pytest.mark.usefixtures("no_planner_statistics")
    @pytest.mark.parametrize("legacy", [False, True])
    def test_bounds_retired_run_lookups_by_identity(
        self, db_session, make_printer, make_print_job, a_gcode_artifact, legacy
    ):
        printer = make_printer()
        job = make_print_job(
            a_gcode_artifact(),
            printer=printer,
            remote_filename="cube.gcode",
            state=PrintJobState.FAILED,
            started_at=START.replace(tzinfo=None),
            finished_at=END.replace(tzinfo=None),
            provider_started_at=START.replace(tzinfo=None),
        )
        provider = None if legacy else printer.provider
        printer_id = printer.id
        for index in range(500):
            attempt = production_attempts.historical_attempt(job, provider)
            attempt.ordinal = index + 1
            attempt.provider_job_id = f"run-{index}"
            attempt.is_current = False
            db_session.add(attempt)
        db_session.commit()

        with query_plans(db_session) as plans, sqlite_work(db_session) as work:
            for run_id, expected in (("run-499", True), ("other", False)):
                assert (
                    production_attempts.replays_retired_run(
                        db_session,
                        printer_id,
                        "cube.gcode",
                        run_id,
                        START,
                        terminal=True,
                    )
                    is expected
                )
        assert work.instructions < 1500, (work.instructions, plans)

    @pytest.mark.parametrize(
        ("told", "expected"),
        [
            pytest.param(timedelta(seconds=-20), timedelta(seconds=-20), id="agrees"),
            pytest.param(
                timedelta(minutes=-10), timedelta(minutes=-10), id="seen-late"
            ),
            pytest.param(timedelta(days=-3), timedelta(0), id="was-behind"),
            pytest.param(timedelta(hours=6), timedelta(0), id="was-ahead"),
        ],
    )
    def test_a_window_starts_when_the_print_did(
        self, db_session, make_printer, make_print_job, a_gcode_artifact, told, expected
    ):
        job = make_print_job(
            a_gcode_artifact(),
            printer=make_printer(),
            state=PrintJobState.COMPLETED,
            source="external",
            started_at=START.replace(tzinfo=None),
            finished_at=END.replace(tzinfo=None),
            provider_started_at=(START + told).replace(tzinfo=None),
            actual_duration_s=900,
        )

        attempt = production_attempts.record(db_session, job, end_observed=True)

        assert attempt is not None
        assert attempt.started_at == (START + expected).replace(tzinfo=None)

    def test_retry_clears_previous_execution(
        self,
        db_session: Session,
        a_gcode_artifact: AGcodeArtifact,
        make_printer: MakePrinter,
        make_user: MakeUser,
    ) -> None:
        operator = make_user()
        artifact = a_gcode_artifact()
        printer = make_printer()
        assert artifact.id is not None and printer.id is not None
        job = fleet.enqueue_job(
            db_session,
            QueueJobCreate(
                file_id=artifact.id,
                strategy=RoutingStrategy.MANUAL,
                printer_id=printer.id,
            ),
            operator,
        )
        job.state = PrintJobState.FAILED
        job.retryable = True
        job.started_at = START.replace(tzinfo=None)
        job.finished_at = END.replace(tzinfo=None)
        job.provider_job_id = "run-1"
        job.provider_started_at = job.started_at
        job.progress = 0.5
        job.energy_kwh = 0.25
        job.actual_duration_s = 900
        db_session.commit()
        assert job.id is not None

        retried = fleet.retry_queue_job(db_session, job.id, operator)

        assert retried.state == PrintJobState.QUEUED
        assert retried.started_at is None
        assert retried.finished_at is None
        assert retried.provider_job_id is None
        assert retried.provider_started_at is None
        assert retried.energy_kwh is None
        assert retried.actual_duration_s is None
        assert retried.progress == 0.0

    @pytest.mark.parametrize("identified_replay", [True, False])
    def test_history_updates_retired_execution(
        self,
        db_session: Session,
        hub: PrinterHub,
        client: TestClient,
        auth_headers: dict[str, str],
        identified_replay: bool,
        a_gcode_artifact: AGcodeArtifact,
        make_printer: MakePrinter,
        make_print_job: MakePrintJob,
    ) -> None:
        artifact = a_gcode_artifact()
        printer = make_printer(status=PrinterStatus.READY)
        assert printer.id is not None and artifact.id is not None
        printer_id = printer.id
        # Model the claimed job just before its first confirmed start.
        job = make_print_job(
            artifact,
            printer=printer,
            state=PrintJobState.STARTED,
            dispatch_claimed_at=START.replace(tzinfo=None),
            remote_filename="transport-path.gcode"
            if identified_replay
            else artifact.original_filename,
        )
        assert job.id is not None
        job_id = job.id
        remote_filename = job.remote_filename
        first = {"run_id": "job-01", "run_started_at": START.timestamp()}
        hub._sync_active_job_db(printer_id, "printing", remote_filename, 0.5, first)
        hub._sync_active_job_db(printer_id, "error", remote_filename, 0.5, first)

        response = client.post(
            f"/api/v1/fleet/queue/{job_id}/retry", headers=auth_headers
        )
        assert response.status_code == 200, response.text

        # A previous terminal tick can still arrive after retry. History then
        # supplies the old run's energy while the reused row is waiting to start.
        hub._sync_active_job_db(
            printer_id,
            "error",
            remote_filename,
            0.5,
            first if identified_replay else {},
        )
        report = ProviderRun(
            filename=artifact.original_filename,
            run_id="job-01",
            started_at=START,
            finished_at=END,
            outcome=RunOutcome.FAILED,
            status="error",
            print_duration_s=700,
            energy_kwh=0.0,
            spools=(RunSpools("spoolman", (7,)),),
        )
        for expected_update in (True, False):
            result = job_import.import_runs(
                db_session,
                printer_id=printer_id,
                runs=[report],
                model_id=artifact.model_id,
            )
            assert not result[0].imported
            assert result[0].updated is expected_update

        [previous] = _attempts(db_session)
        assert previous.job_id == job_id
        assert not previous.is_current
        assert previous.provider_job_id == "job-01"
        assert previous.actual_duration_s == 700
        assert previous.energy_kwh == previous.provider_energy_kwh == 0.0
        assert previous.material_evidence is not None
        assert previous.material_evidence["reported_spools"] == [
            {
                "provider": "spoolman",
                "spool": {"spool_id": 7, "spool_name": None, "spool_filament_id": None},
            }
        ]
        assert previous.energy_source == AttemptEnergySource.PROVIDER_HISTORY
        assert previous.finished_at == END.replace(tzinfo=None)
        assert job.state == PrintJobState.QUEUED
        assert job.energy_kwh is None

        # Reuse the same provider ID as well as the queue row. The next physical
        # start time distinguishes this execution from the archived one.
        job.state = PrintJobState.STARTED
        db_session.commit()
        second = {
            "run_id": "job-01",
            "run_started_at": (END + timedelta(minutes=1)).timestamp(),
        }
        hub._sync_active_job_db(printer_id, "printing", remote_filename, 0.5, second)
        hub._sync_active_job_db(printer_id, "complete", remote_filename, 1.0, second)
        hub._sync_active_job_db(printer_id, "complete", remote_filename, 1.0, second)
        previous, current = _attempts(db_session)
        assert [
            (row.historical_job_id, row.ordinal) for row in (previous, current)
        ] == [
            (job_id, 1),
            (job_id, 2),
        ]
        assert previous.state == PrintJobState.FAILED
        assert current.state == PrintJobState.COMPLETED
        assert current.started_at == (END + timedelta(minutes=1)).replace(tzinfo=None)
        assert current.energy_kwh is None
        assert len(db_session.exec(select(PrintJob)).all()) == 1

    @pytest.mark.parametrize(
        ("resolution", "state"),
        [
            (DispatchResolution.DID_NOT_PRINT, None),
            (DispatchResolution.PRINTED, PrintJobState.COMPLETED),
            (DispatchResolution.REBOUND, PrintJobState.STARTED),
        ],
    )
    def test_dispatch_resolution_records_only_execution(
        self,
        db_session: Session,
        resolution: DispatchResolution,
        state: PrintJobState | None,
        a_gcode_artifact: AGcodeArtifact,
        make_printer: MakePrinter,
        make_print_job: MakePrintJob,
        make_user: MakeUser,
    ) -> None:
        printer = make_printer()
        artifact = a_gcode_artifact()
        actor = make_user()
        job = make_print_job(artifact, printer=printer, state=PrintJobState.UPLOADING)
        assert job.id is not None and printer.id is not None
        assert dispatch_leases.acquire(db_session, printer.id, job.id)
        assert dispatch_leases.fail(
            db_session,
            dispatch_leases.DispatchAttempt.of(job),
            dispatch_leases.OUTCOME_UNKNOWN,
        )
        db_session.commit()

        assert _attempts(db_session) == []
        job = fleet.resolve_dispatch(db_session, job, resolution, actor)

        if state is None:
            assert _attempts(db_session) == []
            assert job.id is not None
            fleet.retry_queue_job(db_session, job.id, actor)
            assert _attempts(db_session) == []
        else:
            [attempt] = _attempts(db_session)
            assert attempt.job_id == job.id
            assert attempt.state == state
            assert attempt.started_at is None
            assert attempt.finished_at is None

    def test_history_recovers_unacknowledged_start(
        self,
        db_session: Session,
        a_gcode_artifact: AGcodeArtifact,
        make_printer: MakePrinter,
        make_print_job: MakePrintJob,
    ) -> None:
        artifact = a_gcode_artifact()
        printer = make_printer()
        assert printer.id is not None
        job = make_print_job(
            artifact,
            printer=printer,
            state=PrintJobState.UPLOADING,
            dispatch_claimed_at=START.replace(tzinfo=None),
            remote_filename=artifact.original_filename,
        )
        assert job.id is not None
        assert dispatch_leases.acquire(db_session, printer.id, job.id)
        assert dispatch_leases.fail(
            db_session,
            dispatch_leases.DispatchAttempt.of(job),
            dispatch_leases.OUTCOME_UNKNOWN,
        )
        db_session.commit()

        job_import.import_runs(
            db_session,
            printer_id=printer.id,
            runs=[
                ProviderRun(
                    filename=job.remote_filename,
                    started_at=START,
                    run_id="confirmed-in-history",
                    outcome=RunOutcome.COMPLETED,
                    status="completed",
                )
            ],
            model_id=artifact.model_id,
        )

        [attempt] = _attempts(db_session)
        assert attempt.job_id == job.id
        assert job.state == PrintJobState.COMPLETED
        assert attempt.started_at == START.replace(tzinfo=None)
        assert attempt.finished_at is None
        assert attempt.energy_kwh is None

    def test_terminal_without_start_stays_unbounded(
        self,
        db_session: Session,
        hub: PrinterHub,
        make_printer: MakePrinter,
    ) -> None:
        printer = make_printer()
        assert printer.id is not None
        for _ in range(2):
            hub._sync_active_job_db(printer.id, "complete", "unseen.gcode", 1.0, {})
        [attempt] = _attempts(db_session)
        assert attempt.state == PrintJobState.COMPLETED
        assert attempt.started_at is None
        assert attempt.observed_started_at is None
        assert attempt.finished_at is not None

    @pytest.mark.parametrize(
        ("registered", "start", "end", "has_start", "has_end"),
        [
            (False, START, END, False, True),
            (True, None, END, False, True),
            (True, START, None, True, False),
            (True, START, END, True, True),
        ],
    )
    def test_manual_execution_window(
        self,
        db_session: Session,
        client: TestClient,
        auth_headers: dict[str, str],
        registered: bool,
        start: datetime | None,
        end: datetime | None,
        has_start: bool,
        has_end: bool,
        a_gcode_artifact: AGcodeArtifact,
        make_printer: MakePrinter,
    ) -> None:
        artifact = a_gcode_artifact()
        printer = make_printer()
        response = client.post(
            f"/api/v1/models/{artifact.model_id}/print-jobs",
            headers=auth_headers,
            json={
                "file_id": artifact.id,
                **(
                    {"printer_id": printer.id}
                    if registered
                    else {"printer_name": "Ad hoc"}
                ),
                "started_at": start.isoformat() if start else None,
                "finished_at": end.isoformat() if end else None,
            },
        )
        assert response.status_code == 200, response.text
        [attempt] = _attempts(db_session)
        assert attempt.job_id == response.json()["id"]
        assert attempt.printer_id == (printer.id if registered else None)
        assert (attempt.started_at is not None) == has_start
        assert (attempt.finished_at is not None) == has_end
        assert attempt.energy_kwh is None
        history = client.get(
            f"/api/v1/print-jobs/{attempt.job_id}/attempts", headers=auth_headers
        )
        assert history.status_code == 200
        [run] = history.json()["items"]
        if start is None:
            assert run["started_at"] is None
        else:
            assert ensure_utc(datetime.fromisoformat(run["started_at"])) == start

    @pytest.mark.parametrize("energy", [None, 0.0, 0.25])
    def test_legacy_cost_survives_retry(
        self,
        db_session: Session,
        energy: float | None,
        a_gcode_artifact: AGcodeArtifact,
        make_printer: MakePrinter,
        make_print_job: MakePrintJob,
        make_user: MakeUser,
    ) -> None:
        artifact = a_gcode_artifact()
        printer = make_printer()
        actor = make_user()
        job = make_print_job(
            artifact,
            printer=printer,
            state=PrintJobState.FAILED,
            started_at=START.replace(tzinfo=None),
            finished_at=END.replace(tzinfo=None),
            energy_kwh=energy,
            cost=0.12,
            production_rates={"currency": "EUR", "hourly_rate": "1.65"},
            production_cost={"total": "0.91", "estimated": True},
            retryable=True,
        )
        assert job.id is not None
        fleet.retry_queue_job(db_session, job.id, actor)
        [attempt] = _attempts(db_session)
        assert attempt.historical_job_id == job.id
        assert attempt.production_rates == {"currency": "EUR", "hourly_rate": "1.65"}
        assert attempt.production_cost == {"total": "0.91", "estimated": True}
        assert attempt.cost == 0.12
        assert attempt.energy_kwh == energy
        assert attempt.energy_source is None
        assert job.cost is None
        assert job.production_cost is None

    def test_failed_transport_never_creates_production_attempt(
        self,
        db_session: Session,
        a_gcode_artifact: AGcodeArtifact,
        make_printer: MakePrinter,
        make_print_job: MakePrintJob,
        make_user: MakeUser,
    ) -> None:
        artifact = a_gcode_artifact()
        printer = make_printer()
        actor = make_user()
        job = make_print_job(
            artifact,
            printer=printer,
            state=PrintJobState.UPLOADING,
            dispatch_claimed_at=utcnow(),
            provider_job_id="allocated-before-start",
        )
        assert job.id is not None
        assert dispatch_leases.fail(
            db_session,
            dispatch_leases.DispatchAttempt.of(job),
            "connection_refused",
            queued=True,
        )
        db_session.commit()

        fleet.retry_queue_job(db_session, job.id, actor)

        assert _attempts(db_session) == []

    @pytest.mark.usefixtures("moonraker_that_has_not_printed")
    def test_acknowledged_remote_start_records_attempt(
        self,
        db_session: Session,
        client: TestClient,
        auth_headers: dict[str, str],
        make_printer: MakePrinter,
        make_printer_file: MakePrinterFile,
    ) -> None:
        printer = make_printer()
        assert printer.id is not None
        make_printer_file(
            printer, remote_filename="external.gcode", matched_by="external"
        )

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.start",
            new_callable=AsyncMock,
            return_value={"result": "ok"},
        ):
            response = client.post(
                f"/api/v1/printers/{printer.id}/start",
                headers=auth_headers,
                json={"remote_filename": "external.gcode"},
            )

        assert response.status_code == 200, response.text
        [attempt] = _attempts(db_session)
        assert attempt.job_id == response.json()["id"]
        assert attempt.state == PrintJobState.STARTED
        assert attempt.started_at is not None
        assert attempt.finished_at is None

    def test_retry_rolls_back_attempt_when_queue_write_fails(
        self,
        db_session: Session,
        a_gcode_artifact: AGcodeArtifact,
        make_printer: MakePrinter,
        make_print_job: MakePrintJob,
        make_user: MakeUser,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        printer = make_printer()
        actor = make_user()
        job = make_print_job(
            a_gcode_artifact(),
            printer=printer,
            state=PrintJobState.FAILED,
            retryable=True,
            started_at=START.replace(tzinfo=None),
            energy_kwh=0.25,
        )
        assert job.id is not None

        def fail_after_staging(session: Session, job_id: int) -> None:
            raise RuntimeError("interrupted requeue")

        monkeypatch.setattr(fleet, "clear_failure_category", fail_after_staging)
        with pytest.raises(RuntimeError, match="interrupted requeue"):
            fleet.retry_queue_job(db_session, job.id, actor)
        db_session.rollback()

        assert _attempts(db_session) == []
        assert job.state == PrintJobState.FAILED
        assert job.energy_kwh == 0.25

    def test_manual_attempt_reconciles_late_gcode(
        self,
        db_session: Session,
        client: TestClient,
        auth_headers: dict[str, str],
        stored,
    ) -> None:
        from app.db.models import DerivativeKind, DerivativeState
        from app.db.models.attempt_receipts import AttemptSettlement
        from app.modules.derivatives import producers
        from tests.paths import FIXTURES_DIR

        artifact = stored(
            "spatula.gcode",
            (FIXTURES_DIR / "real_prusa_mk4_spatula.gcode").read_bytes(),
        )
        response = client.post(
            f"/api/v1/models/{artifact.model_id}/print-jobs",
            headers=auth_headers,
            json={
                "file_id": artifact.id,
                "printer_name": "Ad hoc",
                "started_at": START.isoformat(),
            },
        )
        assert response.status_code == 200, response.text
        [attempt] = _attempts(db_session)
        assert attempt.material_revision_sha256 == artifact.sha256
        assert attempt.material_extraction_state == "pending"
        assert attempt.observed_started_at == START.replace(tzinfo=None)
        work = db_session.get(AttemptSettlement, attempt.id)
        assert work is not None
        work.due_at = None
        db_session.commit()

        outcome = producers.derive_gcode(artifact.id)
        assert outcome.kinds[DerivativeKind.METADATA] is DerivativeState.READY
        db_session.expire_all()
        assert attempt.material_extraction_state == "review"
        assert attempt.gcode_material_evidence is not None
        assert attempt.gcode_material_evidence["slicer_grams"] > 0
        assert attempt.gcode_material_evidence["review_reason"] == "currency_unknown"
        assert attempt.filament_used_g is None
        assert attempt.cost is None
        assert work.due_at is not None
