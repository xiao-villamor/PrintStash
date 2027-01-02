"""Resolve physical output evidence without counting unconfirmed components."""

from collections import defaultdict
from datetime import datetime

from sqlmodel import Session, col, select

from app.core.time import ensure_utc
from app.db.models import (
    MultipartBuild,
    MultipartBuildAttempt,
    MultipartBuildPart,
    PrintJob,
)
from app.db.models.production_attempts import ProductionAttempt
from app.db.models.types import AttemptOutcome
from app.modules.printing.production_attempts import TERMINAL, attempt_outcome
from app.schemas.cost_lots import (
    LotAssembly,
    LotAttemptEvidence,
    LotComponent,
    LotComponentAttempt,
    LotOutputEvidence,
)


def _utc(moment: datetime | None) -> datetime | None:
    return ensure_utc(moment) if moment is not None else None


def _physical(row: ProductionAttempt) -> LotAttemptEvidence:
    assert row.id is not None
    return LotAttemptEvidence(
        attempt_id=row.id,
        historical_job_id=row.historical_job_id,
        ordinal=row.ordinal,
        model_id=row.model_id,
        file_id=row.file_id,
        printer_id=row.printer_id,
        plate_index=row.plate_index,
        state=row.state,
        outcome_unknown=attempt_outcome(row.state, row.error) is AttemptOutcome.UNKNOWN,
        started_at=_utc(row.started_at),
        finished_at=_utc(row.finished_at),
    )


def _component_attempt(
    row: MultipartBuildAttempt,
    current: ProductionAttempt | None,
) -> LotComponentAttempt:
    assert row.id is not None
    confirmed_at = _utc(row.confirmed_at)
    valid = None
    # The existing build confirmation follows a queue job. A reused job can
    # represent a newer execution, so never transfer confirmed yield to a retry.
    if current is not None and current.state in TERMINAL and confirmed_at is not None:
        finished_at = _utc(current.finished_at)
        if (
            finished_at is not None
            and max(finished_at, ensure_utc(current.created_at)) <= confirmed_at
        ):
            valid = row.valid_units
    return LotComponentAttempt(
        id=row.id,
        historical_job_id=row.historical_job_id,
        planned_units=row.planned_units,
        physical_attempt_id=current.id if current else None,
        version=row.version,
        valid_units=valid,
        confirmed_at=confirmed_at,
    )


def _assembly(
    build: MultipartBuild,
    components: list[MultipartBuildPart],
    build_attempts: list[MultipartBuildAttempt],
    physical: list[ProductionAttempt],
    selected: set[int],
) -> tuple[LotAssembly, set[str]]:
    assert build.id is not None
    blockers: set[str] = set()
    if {row.id for row in physical} != selected:
        blockers.add("cost_lot_build_selection_changed")

    current_by_job = {row.historical_job_id: row for row in physical if row.is_current}
    by_part: dict[int, list[LotComponentAttempt]] = defaultdict(list)
    for row in build_attempts:
        current = current_by_job.get(row.historical_job_id)
        evidence = _component_attempt(
            row, current if current and current.id in selected else None
        )
        if evidence.valid_units is None:
            blockers.add("cost_lot_build_components_unconfirmed")
        by_part[row.part_id].append(evidence)

    parts = []
    for part in components:
        assert part.id is not None
        attempts = by_part[part.id]
        parts.append(
            LotComponent(
                id=part.id,
                name=part.name,
                units_per_object=part.quantity,
                valid_units=sum(
                    row.valid_units for row in attempts if row.valid_units is not None
                ),
                attempts=tuple(attempts),
            )
        )
    # A component which was never queued contributes zero complete objects.
    maximum = min(
        (part.valid_units // part.units_per_object for part in parts), default=0
    )
    return LotAssembly(
        build_id=build.id,
        version=build.version,
        requested_units=build.object_quantity,
        max_complete_units=min(maximum, build.object_quantity),
        components=tuple(parts),
    ), blockers


def output_evidence(
    session: Session,
    attempt_ids: tuple[int, ...],
    build: MultipartBuild | None,
    *,
    lock: bool,
) -> LotOutputEvidence:
    selected = set(attempt_ids)
    predicate = col(ProductionAttempt.id).in_(attempt_ids)
    parts: list[MultipartBuildPart] = []
    build_attempts: list[MultipartBuildAttempt] = []
    jobs: set[int] = set()
    if build is not None:
        parts = list(
            session.exec(
                select(MultipartBuildPart)
                .where(MultipartBuildPart.build_id == build.id)
                .order_by(col(MultipartBuildPart.id))
                .execution_options(populate_existing=True)
            )
        )
        membership = col(MultipartBuildPart.id) == MultipartBuildAttempt.part_id
        owner = MultipartBuildPart.build_id == build.id
        build_attempts = list(
            session.exec(
                select(MultipartBuildAttempt)
                .join(MultipartBuildPart, membership)
                .where(owner)
                .order_by(col(MultipartBuildAttempt.id))
                .execution_options(populate_existing=True)
            )
        )
        jobs = {row.historical_job_id for row in build_attempts}
        job_ids = (
            select(col(MultipartBuildAttempt.historical_job_id))
            .join(MultipartBuildPart, membership)
            .where(owner)
        )
        if lock and jobs:
            # Printing owns new physical attempts under the PrintJob lock.
            session.exec(
                select(col(PrintJob.id))
                .where(col(PrintJob.id).in_(job_ids))
                .order_by(col(PrintJob.id))
                .with_for_update()
            ).all()
        predicate = predicate | col(ProductionAttempt.historical_job_id).in_(job_ids)

    query = (
        select(ProductionAttempt)
        .where(predicate)
        .order_by(col(ProductionAttempt.id))
        .execution_options(populate_existing=True)
    )
    rows = list(session.exec(query.with_for_update() if lock else query))
    attempts = [row for row in rows if row.id in selected]
    blockers: set[str] = set()
    if not attempts or len(attempts) != len(selected):
        blockers.add("cost_lot_attempts_required")
    if any(row.state not in TERMINAL for row in attempts):
        blockers.add("cost_lot_attempt_unfinished")

    assembly = None
    if build is not None:
        assembly, assembly_blockers = _assembly(
            build,
            parts,
            build_attempts,
            [row for row in rows if row.historical_job_id in jobs],
            selected,
        )
        blockers.update(assembly_blockers)
    return LotOutputEvidence(
        attempts=tuple(_physical(row) for row in attempts),
        assembly=assembly,
        blockers=tuple(sorted(blockers)),
    )
