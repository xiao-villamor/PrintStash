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

    printer = build_printer(db_session, provider=PrinterProvider.BAMBU_LAN)
    artifact = a_gcode_artifact(db_session)
    cost = {"total": 12}
    job = build_print_job(
        db_session,
        artifact,
        printer=printer,
        provider_job_id="425809",
        plate_index=2,
        state=PrintJobState.FAILED,
        error="dispatch_outcome_unknown",
        finished_at=utcnow(),
        production_cost=cost,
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
    assert job.production_cost == cost
    decision = db_session.exec(
        select(PrintDispatchResolution).where(PrintDispatchResolution.job_id == job.id)
    ).one()
    assert decision.resolution == DispatchResolution.REBOUND
