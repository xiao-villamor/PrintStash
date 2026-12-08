from hashlib import sha256
from typing import Any

from sqlmodel import Session

from app.db.models import PrintJob
from app.modules.administration import runtime_config
from app.schemas.print_spools import (
    PlannedPrintSpool,
    PlannedSpoolSelection,
    ReportedPrintSpool,
)


def spool_catalog_key(base_url: str | None) -> str | None:
    if base_url is None:
        return None
    return sha256(base_url.rstrip("/").encode()).hexdigest()


def snapshot_selections(
    session: Session, selections: list[PlannedSpoolSelection] | None
) -> list[dict[str, Any]] | None:
    if selections is None:
        return None
    base_url = runtime_config.spoolman_config(session).get("base_url")
    catalog_key = spool_catalog_key(base_url)
    return [
        PlannedPrintSpool(**row.model_dump(), catalog_key=catalog_key).model_dump()
        for row in selections
    ]


def read_planned_spools(job: PrintJob) -> list[PlannedPrintSpool] | None:
    if job.planned_spools is not None:
        return [PlannedPrintSpool.model_validate(row) for row in job.planned_spools]
    if job.source == "manual" and job.spool_id is not None and job.spool_id > 0:
        return [PlannedPrintSpool(spool_id=job.spool_id, name=job.spool_name)]
    return None


def read_reported_spools(job: PrintJob) -> list[ReportedPrintSpool] | None:
    if job.reported_spools is None:
        return None
    return [ReportedPrintSpool.model_validate(row) for row in job.reported_spools]
