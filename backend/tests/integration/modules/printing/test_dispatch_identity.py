"""Project attempts keep new identities distinct from historical printer runs."""

from app.db.models import PrinterProvider
from app.modules.printing import printer_jobs
from tests.factories import a_gcode_artifact, build_print_job, build_printer


def test_rejects_stored_subtask_candidates(db_session, monkeypatch):
    printer = build_printer(db_session, provider=PrinterProvider.BAMBU_LAN)
    artifact = a_gcode_artifact(db_session)
    build_print_job(
        db_session,
        artifact,
        printer=printer,
        provider_job_id="2147483647",
        external_subtask_id="2147483646",
    )
    build_print_job(db_session, artifact, printer=printer, provider_job_id="42")
    proposed = iter([2147483645, 41, 104])
    limits = []

    def next_candidate(limit):
        limits.append(limit)
        return next(proposed)

    monkeypatch.setattr(printer_jobs.secrets, "randbelow", next_candidate)
    assert printer_jobs.project_subtask_id(db_session, printer.id) == "105"
    assert limits == [2147483646] * 3


def test_recent_ambiguous_project_rebinds_to_reported_subtask(db_session):
    from sqlmodel import select

    from app.core.time import utcnow
    from app.db.models import DispatchResolution, PrintDispatchResolution, PrintJobState
    from app.modules.printing.printer_hub import PrinterHub
    from app.schemas.production_costing import JobCostRates

    printer = build_printer(db_session, provider=PrinterProvider.BAMBU_LAN)
    artifact = a_gcode_artifact(db_session)
    rates = JobCostRates(
        currency="USD",
        machine_per_hour=12,
        material_per_kg=None,
        slicer_seconds=3600,
        slicer_grams=None,
    )
    job = build_print_job(
        db_session,
        artifact,
        printer=printer,
        provider_job_id="425809",
        plate_index=2,
        state=PrintJobState.FAILED,
        error="dispatch_outcome_unknown",
        finished_at=utcnow(),
        production_rates=rates.model_dump(),
    )
    PrinterHub()._sync_active_job_db(
        printer.id,
        "printing",
        job.remote_filename,
        0.1,
        {"external_subtask_id": "425809"},
    )
    db_session.refresh(job)
    assert job.state == PrintJobState.PRINTING
    assert job.finished_at is None
    assert job.error is None
    assert job.production_cost["total"] == 12
    assert job.production_cost["estimated"] is True
    decision = db_session.exec(
        select(PrintDispatchResolution).where(PrintDispatchResolution.job_id == job.id)
    ).one()
    assert decision.resolution == DispatchResolution.REBOUND


def test_stale_immediate_attempt_retains_the_dispatch_lease(db_session):
    from datetime import timedelta

    from app.core.time import utcnow
    from app.db.models import PrinterDispatchLease, PrintJobState
    from app.modules.printing import dispatch_leases

    printer = build_printer(db_session, provider=PrinterProvider.BAMBU_LAN)
    artifact = a_gcode_artifact(db_session)
    job = build_print_job(
        db_session, artifact, printer=printer, state=PrintJobState.UPLOADING
    )
    assert dispatch_leases.acquire(db_session, printer.id, job.id)
    lease = db_session.get(PrinterDispatchLease, printer.id)
    lease.acquired_at = utcnow() - timedelta(minutes=31)
    db_session.commit()

    assert printer_jobs.reconcile_stranded_dispatches() == 1
    db_session.refresh(job)
    assert job.error == "dispatch_outcome_unknown"
    assert job.state == PrintJobState.FAILED
    assert job.retryable is False
    assert db_session.get(PrinterDispatchLease, printer.id).job_id == job.id


def test_operator_can_confirm_the_printed_outcome(db_session):
    from sqlmodel import select

    from app.core.time import utcnow
    from app.db.models import (
        DispatchResolution,
        PrintDispatchResolution,
        PrinterDispatchLease,
        PrintJobState,
    )
    from app.modules.printing import dispatch_leases, fleet
    from tests.factories import build_user

    printer = build_printer(db_session, provider=PrinterProvider.BAMBU_LAN)
    artifact = a_gcode_artifact(db_session)
    actor = build_user(db_session, username="dispatch-resolver")
    job = build_print_job(
        db_session,
        artifact,
        printer=printer,
        state=PrintJobState.FAILED,
        error="dispatch_outcome_unknown",
        finished_at=utcnow(),
    )
    assert dispatch_leases.acquire(db_session, printer.id, job.id)
    db_session.commit()
    resolved = fleet.resolve_dispatch(
        db_session, job, DispatchResolution.PRINTED, actor
    )
    assert resolved.state == PrintJobState.COMPLETED
    assert resolved.progress == 1
    assert db_session.get(PrinterDispatchLease, printer.id) is None
    decision = db_session.exec(
        select(PrintDispatchResolution).where(PrintDispatchResolution.job_id == job.id)
    ).one()
    assert decision.resolved_by == actor.id
