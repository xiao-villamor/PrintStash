"""Cost attempts for persisted printing workflows."""

from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import (
    PrintJobState,
)
from app.db.models.production_attempts import ProductionAttempt
from app.modules.printing.production_attempts import record
from app.schemas.production_costing import JobProductionCost
from tests.factories import a_gcode_artifact, build_print_job


def recorded_attempt(
    session: Session,
    *,
    failed: bool = False,
    production_cost: JobProductionCost | None = None,
) -> ProductionAttempt:
    job = build_print_job(
        session,
        a_gcode_artifact(session),
        state=PrintJobState.FAILED if failed else PrintJobState.COMPLETED,
        finished_at=utcnow(),
        production_cost=production_cost.model_dump(mode="json")
        if production_cost is not None
        else None,
    )
    row = record(session, job, observed=True)
    assert row is not None
    session.flush()
    return row
