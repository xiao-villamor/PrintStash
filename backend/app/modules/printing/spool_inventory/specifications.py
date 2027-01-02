"""Physical properties and purchase rates for locally selected rolls."""

from sqlmodel import Session

from app.db.models import LocalSpool, PrintJob
from app.modules.printing import spoolman_editing
from app.modules.printing.spool_inventory import source
from app.schemas.spool_inventory import SpoolSpecifications


def selected_roll(session: Session, job: PrintJob) -> LocalSpool | None:
    if (
        job.spool_id is None
        or job.spool_selection_target is None
        or not source.is_local_target(job.spool_selection_target)
        or source.stock_target(*spoolman_editing.read(session))
        != job.spool_selection_target
    ):
        return None
    return session.get(LocalSpool, job.spool_id)


def properties(roll: LocalSpool) -> SpoolSpecifications | None:
    return (
        SpoolSpecifications.model_validate(roll.specifications)
        if roll.specifications is not None
        else None
    )


def price_per_kg(roll: LocalSpool | None) -> float | None:
    if roll is None:
        return None
    specs = properties(roll)
    if specs is None or specs.price is None:
        return None
    return specs.price * 1_000_000 / roll.initial_mg
