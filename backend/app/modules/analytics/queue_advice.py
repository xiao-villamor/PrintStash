"""Read scoped print history and a confirmed estimate during queue composition."""

from dataclasses import dataclass

from sqlmodel import Session, col, select

from app.db.models import (
    DurationCorrection,
    FilamentProfile,
    File,
    InsightFinding,
    Metadata,
)
from app.modules.analytics.configuration import configured_analytics
from app.modules.analytics.generation import needs_rebuild
from app.modules.analytics.insight_catalog import MIN_QUEUE_FAILURES
from app.modules.analytics.outbox import pending_query
from app.modules.analytics.outcomes import PrintCombination
from app.modules.derivatives.sliced_reads import plate_metadata
from app.modules.media.sliced_gcode import is_container
from app.schemas.plates import GcodePlateMetadata


@dataclass(frozen=True)
class QueueRisk:
    failed: int
    completed: int


@dataclass(frozen=True)
class QueueEstimate:
    slicer_seconds: int
    corrected_seconds: int
    factor: float


@dataclass(frozen=True)
class QueueAdvice:
    risk: QueueRisk | None
    estimate: QueueEstimate | None


def _metadata(
    session: Session, file: File, plate_index: int | None
) -> Metadata | GcodePlateMetadata | None:
    if is_container(file):
        plates = plate_metadata(session, file)
        if plate_index is None and len(plates) == 1:
            return plates[0].metadata
        return next(
            (plate.metadata for plate in plates if plate.number == plate_index), None
        )
    if plate_index is not None:
        return None
    return session.exec(select(Metadata).where(Metadata.file_id == file.id)).first()


def _risk(session: Session, combo: PrintCombination) -> QueueRisk | None:
    config = configured_analytics()
    if (
        config is None
        or needs_rebuild(session, config)
        or session.exec(pending_query().limit(1)).first() is not None
    ):
        return None

    from duckdb import Error as EngineError

    from app.modules.analytics.duckdb_projection import connect
    from app.modules.analytics.outcomes import duck_combination_outcomes

    try:
        with connect(config.path) as engine:
            outcomes = duck_combination_outcomes(engine, combo)
    except EngineError:
        # Advice is optional when the projection cannot be read.
        return None
    if (
        outcomes.failed < MIN_QUEUE_FAILURES
        or outcomes.failed * 2 <= outcomes.failed + outcomes.completed
    ):
        return None
    return QueueRisk(outcomes.failed, outcomes.completed)


def _correction(
    session: Session,
    printer_id: int,
    spool_filament_id: int | None,
    metadata: Metadata | GcodePlateMetadata,
) -> QueueEstimate | None:
    seconds = metadata.estimated_time_s
    slicer = metadata.slicer_name
    if seconds is None or seconds <= 0 or not slicer or spool_filament_id is None:
        return None
    matches = session.exec(
        select(DurationCorrection.factor)
        .join(
            InsightFinding, col(InsightFinding.id) == col(DurationCorrection.finding_id)
        )
        .join(
            FilamentProfile,
            col(FilamentProfile.id) == col(InsightFinding.filament_profile_id),
        )
        .where(
            InsightFinding.printer_id == printer_id,
            InsightFinding.slicer_name == slicer,
            FilamentProfile.spoolman_filament_id == spool_filament_id,
        )
        .limit(2)
    ).all()
    if len(matches) != 1:
        return None
    factor = matches[0]
    return QueueEstimate(seconds, round(seconds * factor), factor)


def read_queue_advice(
    session: Session,
    file: File,
    printer_id: int,
    plate_index: int | None,
    spool_filament_id: int | None,
) -> QueueAdvice:
    metadata = _metadata(session, file, plate_index)
    if metadata is None:
        return QueueAdvice(None, None)
    material_type = metadata.material_type
    risk = (
        _risk(session, PrintCombination(file.model_id, printer_id, material_type))
        if material_type
        else None
    )
    return QueueAdvice(
        risk, _correction(session, printer_id, spool_filament_id, metadata)
    )
