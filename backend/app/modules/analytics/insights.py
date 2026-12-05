"""Read comparable DuckDB cohorts and reconcile durable duration findings."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from sqlmodel import Session, col, select

from app.core.time import ensure_utc
from app.db.models import (
    InsightDirection,
    InsightEvaluation,
    InsightFinding,
    InsightKind,
    InsightResolution,
    Printer,
)
from app.db.scopes import live
from app.modules.analytics.duckdb_projection import connect
from app.modules.analytics.insight_statistics import (
    DurationCohort,
    DurationCounts,
    DurationFinding,
    PrinterCohort,
    detect_duration_drift,
    wilson_interval,
)

_OBSERVATION_WINDOW = timedelta(days=30)


@dataclass(frozen=True)
class InsightRate:
    numerator: int
    denominator: int
    value: float
    ci95: tuple[float, float]


@dataclass(frozen=True)
class DurationInsight:
    id: int
    printer_id: int
    filament_profile_id: int
    slicer_name: str
    direction: InsightDirection
    observed_from: datetime
    observed_through: datetime
    duration_factor: float
    q_value: float
    cohort: InsightRate
    reference: InsightRate


def evaluate_duration(path: Path, through: datetime) -> list[DurationFinding]:
    end = ensure_utc(through).replace(tzinfo=None)
    with connect(path) as engine:
        rows = engine.execute(
            """
            SELECT p.printer_id, p.spool_filament_id, p.slicer_name,
                   count(*), count_if(p.actual_duration_s / p.estimated_time_s >= 1.15),
                   count_if(p.actual_duration_s / p.estimated_time_s <= 0.85),
                   median(p.actual_duration_s / p.estimated_time_s)
            FROM print_job p
            JOIN analytics_printer printer ON printer.id = p.printer_id AND printer.present
            JOIN analytics_filament_profile profile ON profile.id = p.spool_filament_id AND profile.present
            WHERE p.state = 'completed' AND p.actual_duration_s >= 0 AND p.estimated_time_s > 0
              AND p.slicer_name IS NOT NULL AND p.slicer_name != ''
              AND p.occurred_at >= ? AND p.occurred_at < ?
            GROUP BY p.printer_id, p.spool_filament_id, p.slicer_name
            """,
            [end - _OBSERVATION_WINDOW, end],
        ).fetchall()
    return detect_duration_drift(
        DurationCohort(
            PrinterCohort(printer, profile, slicer),
            DurationCounts(n, slower, faster),
            factor,
        )
        for printer, profile, slicer, n, slower, faster, factor in rows
    )


def reconcile_duration(
    session: Session, through: datetime, findings: list[DurationFinding]
) -> bool:
    """Apply one evaluation using the caller's serialized write transaction."""
    kind = InsightKind.DURATION_DRIFT
    through = ensure_utc(through).replace(tzinfo=None)
    evaluation = session.exec(
        select(InsightEvaluation)
        .where(InsightEvaluation.kind == kind)
        .with_for_update()
    ).first()
    if evaluation is not None and evaluation.evaluated_through >= through:
        return False

    existing = {
        PrinterCohort(row.printer_id, row.filament_profile_id, row.slicer_name): row
        for row in session.exec(
            select(InsightFinding).where(InsightFinding.kind == kind)
        )
    }
    for evidence in findings:
        subject = evidence.subject
        values = dict(
            direction=evidence.direction,
            n=evidence.n,
            flagged=evidence.flagged,
            reference_n=evidence.reference_n,
            reference_flagged=evidence.reference_flagged,
            duration_factor=evidence.duration_factor,
            q_value=evidence.q_value,
            observed_through=through,
        )
        row = existing.pop(subject, None)
        if row is None:
            row = InsightFinding(
                kind=kind,
                printer_id=subject.printer_id,
                filament_profile_id=subject.filament_profile_id,
                slicer_name=subject.slicer_name,
                opened_at=through,
                **values,
            )
            session.add(row)
        else:
            if row.resolved_at is None and row.direction is not evidence.direction:
                _resolve(session, row, through)
            if row.resolved_at is not None:
                row.opened_at = through
                row.resolved_at = None
            row.sqlmodel_update(values)

    for row in existing.values():
        if row.resolved_at is None:
            _resolve(session, row, through)

    if evaluation is None:
        session.add(InsightEvaluation(kind=kind, evaluated_through=through))
    else:
        evaluation.evaluated_through = through
    return True


def _resolve(session: Session, row: InsightFinding, through: datetime) -> None:
    assert row.id is not None
    row.resolved_at = through
    session.add(
        InsightResolution(
            finding_id=row.id, opened_at=row.opened_at, resolved_at=through
        )
    )


def _rate(flagged: int, n: int) -> InsightRate:
    return InsightRate(flagged, n, flagged / n, wilson_interval(flagged, n))


def active_duration_findings(session: Session, limit: int) -> list[DurationInsight]:
    rows = session.exec(
        select(InsightFinding)
        .join(Printer, col(Printer.id) == col(InsightFinding.printer_id))
        .where(
            InsightFinding.kind == InsightKind.DURATION_DRIFT,
            col(InsightFinding.resolved_at).is_(None),
            live(Printer),
        )
        .order_by(col(InsightFinding.observed_through).desc(), col(InsightFinding.id))
        .limit(limit)
    )
    result = []
    for row in rows:
        assert row.id is not None
        end = ensure_utc(row.observed_through)
        result.append(
            DurationInsight(
                row.id,
                row.printer_id,
                row.filament_profile_id,
                row.slicer_name,
                row.direction,
                end - _OBSERVATION_WINDOW,
                end,
                row.duration_factor,
                row.q_value,
                _rate(row.flagged, row.n),
                _rate(row.reference_flagged, row.reference_n),
            )
        )
    return result
