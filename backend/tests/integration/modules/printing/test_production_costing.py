"""Connected printer jobs snapshot rates and settle using terminal evidence."""

from datetime import UTC, datetime, timedelta

import pytest
from printstash_core.printers import ProviderRun, RunOutcome
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import PrintJobState, ProductionAttempt
from app.modules.printing import job_import
from app.modules.printing.dispatch_leases import DispatchAttempt
from app.modules.printing.printer_jobs import _claim_next_sync
from app.modules.printing.production_costing import launch_job_cost
from tests.factories import (
    build_file,
    build_model,
    build_print_job,
    build_printer,
    build_printer_profile,
)

_EXPENSES = {
    "acquisition_cost": 500,
    "lifetime_hours": 1000,
    "lifetime_maintenance": 100,
    "power_watts": 200,
    "electricity_per_kwh": 0.25,
    "extra_per_hour": 1,
    "failure_rate_percent": 20,
}


class TestConnectedPrinterCosting:
    def test_claim_uses_the_assigned_printers_rates(self, db_session: Session) -> None:
        profile = build_printer_profile(db_session, expenses=_EXPENSES)
        printer = build_printer(db_session, cost_profile_id=profile.id)
        artifact = build_file(
            db_session,
            build_model(db_session),
            filename="hook.gcode",
            metadata={"estimated_time_s": 3600},
        )
        job = build_print_job(db_session, artifact, printer=printer)

        assert _claim_next_sync() == DispatchAttempt(job.id, 1)
        db_session.refresh(job)
        assert job.state is PrintJobState.UPLOADING
        assert job.production_cost == {
            "currency": "USD",
            "material": None,
            "machine": 1.65,
            "total": 1.65,
            "estimated": True,
        }

    @pytest.mark.parametrize(
        ("provider_state", "state"),
        [
            ("complete", PrintJobState.COMPLETED),
            ("error", PrintJobState.FAILED),
            ("cancelled", PrintJobState.CANCELLED),
        ],
    )
    def test_settles_a_managed_print_at_saved_rates(
        self, db_session: Session, hub, provider_state: str, state: PrintJobState
    ) -> None:
        profile = build_printer_profile(db_session, expenses=_EXPENSES)
        printer = build_printer(db_session, cost_profile_id=profile.id)
        artifact = build_file(
            db_session,
            build_model(db_session),
            filename="hook.gcode",
            metadata={
                "material_type": "PLA",
                "filament_weight_g": 100,
                "filament_cost": 2,
                "estimated_time_s": 3600,
            },
        )
        job = build_print_job(
            db_session, artifact, printer=printer, state=PrintJobState.STARTED
        )
        launch_job_cost(db_session, printer, job, artifact)
        assert job.production_cost == {
            "currency": "USD",
            "material": 2,
            "machine": 1.65,
            "total": 3.65,
            "estimated": True,
        }

        profile.expenses = {**_EXPENSES, "extra_per_hour": 50}
        db_session.add(profile)
        db_session.add(job)
        db_session.commit()
        progress = 1 if state == PrintJobState.COMPLETED else 0.4
        hub._sync_active_job_db(
            printer.id,
            provider_state,
            job.remote_filename,
            progress,
            {"total_duration": 1800, "filament_used": 1000},
        )
        db_session.refresh(job)
        assert job.state == state
        assert job.production_cost == {
            "currency": "USD",
            "material": 0.0596,
            "machine": 0.825,
            "total": 0.8846,
            "estimated": False,
        }

    @pytest.mark.asyncio
    async def test_charges_a_completed_print_for_the_time_it_was_seen_printing(
        self, db_session: Session, hub
    ) -> None:
        profile = build_printer_profile(db_session, expenses=_EXPENSES)
        printer = build_printer(db_session, cost_profile_id=profile.id)
        artifact = build_file(
            db_session,
            build_model(db_session),
            filename="hook.gcode",
            metadata={"estimated_time_s": 36000},
        )
        job = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.PRINTING,
            started_at=utcnow() - timedelta(minutes=30),
        )
        launch_job_cost(db_session, printer, job, artifact)
        db_session.add(job)
        db_session.commit()

        for state in ("printing", "complete"):
            await hub._handle_status(
                printer.id,
                {"print_stats": {"state": state, "filename": job.remote_filename}},
            )

        db_session.refresh(job)
        attempt = db_session.exec(
            select(ProductionAttempt).where(ProductionAttempt.job_id == job.id)
        ).one()
        assert job.state is PrintJobState.COMPLETED
        assert job.production_cost["machine"] == pytest.approx(0.825, abs=0.02)
        assert job.production_cost["estimated"] is True
        assert (job.actual_duration_s, attempt.actual_duration_s) == (None, None)

    def test_keeps_last_usage_when_stop_resets_telemetry(
        self, db_session: Session, hub
    ) -> None:
        profile = build_printer_profile(db_session, expenses=_EXPENSES)
        printer = build_printer(db_session, cost_profile_id=profile.id)
        artifact = build_file(
            db_session,
            build_model(db_session),
            filename="hook.gcode",
            metadata={
                "material_type": "PLA",
                "filament_weight_g": 100,
                "filament_cost": 2,
            },
        )
        job = build_print_job(
            db_session, artifact, printer=printer, state=PrintJobState.STARTED
        )
        launch_job_cost(db_session, printer, job, artifact)
        db_session.add(job)
        db_session.commit()
        hub._sync_active_job_db(
            printer.id,
            "printing",
            job.remote_filename,
            0.4,
            {"total_duration": 1800, "filament_used": 1000},
        )
        hub._sync_active_job_db(
            printer.id,
            "cancelled",
            job.remote_filename,
            0,
            {"total_duration": 0, "filament_used": 0},
        )
        db_session.refresh(job)
        assert job.state == PrintJobState.CANCELLED
        assert job.production_cost["total"] == 0.8846
        assert job.progress == pytest.approx(0.4)


class TestMeasuredEnergy:
    """A run whose energy the printer measured is charged for what it used.

    The frozen hourly rate includes an electricity estimate (power rating
    times hours). Measured kWh at the frozen price replaces that share.
    """

    @staticmethod
    def _launched(db_session: Session):
        profile = build_printer_profile(db_session, expenses=_EXPENSES)
        printer = build_printer(db_session, cost_profile_id=profile.id)
        artifact = build_file(
            db_session,
            build_model(db_session),
            filename="hook.gcode",
            metadata={"material_type": "PLA", "filament_weight_g": 100},
        )
        job = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.PRINTING,
            source="vault",
            started_at=datetime(2026, 1, 1, 12),
        )
        launch_job_cost(db_session, printer, job, artifact)
        db_session.add(job)
        db_session.commit()
        return printer, job

    @staticmethod
    def _finish_from_history(db_session: Session, printer, job) -> None:
        run = ProviderRun(
            filename=job.remote_filename,
            started_at=datetime(2026, 1, 1, 12, tzinfo=UTC),
            finished_at=datetime(2026, 1, 1, 12, 30, tzinfo=UTC),
            outcome=RunOutcome.COMPLETED,
            status="completed",
            print_duration_s=1800.0,
            energy_kwh=0.4,
        )
        job_import.import_runs(db_session, printer_id=printer.id, runs=[run])
        db_session.refresh(job)

    def test_measured_energy_replaces_the_estimated_share(
        self, db_session: Session
    ) -> None:
        printer, job = self._launched(db_session)
        assert job.production_rates["electricity_per_hour"] == pytest.approx(0.05)
        assert job.production_rates["electricity_per_kwh"] == pytest.approx(0.25)

        self._finish_from_history(db_session, printer, job)

        assert job.state is PrintJobState.COMPLETED
        assert job.energy_kwh == pytest.approx(0.4)
        # Half an hour at 1.60 without electricity, plus 0.4 kWh at 0.25.
        assert job.production_cost["machine"] == 0.9

    def test_a_snapshot_without_electricity_keeps_its_rate(
        self, db_session: Session
    ) -> None:
        printer, job = self._launched(db_session)
        # Rates frozen before electricity was recorded separately.
        job.production_rates = {
            key: value
            for key, value in job.production_rates.items()
            if not key.startswith("electricity_")
        }
        db_session.add(job)
        db_session.commit()

        self._finish_from_history(db_session, printer, job)

        assert job.production_cost["machine"] == 0.825
