"""Recording what happened to a start whose outcome the printer never confirmed."""

from app.db.models import PrinterProvider
from tests.factories import a_gcode_artifact, build_print_job, build_printer


class TestResolveDispatch:
    def test_operator_can_confirm_the_printed_outcome(self, db_session):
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
            select(PrintDispatchResolution).where(
                PrintDispatchResolution.job_id == job.id
            )
        ).one()
        assert decision.resolved_by == actor.id
