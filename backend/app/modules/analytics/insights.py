"""Read comparable DuckDB cohorts and reconcile durable duration findings."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import and_, or_
from sqlmodel import Session, col, select
from sqlmodel.sql.expression import Select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    DurationCorrection,
    FilamentProfile,
    InsightDirection,
    InsightEvaluation,
    InsightFeedback,
    InsightFinding,
    InsightKind,
    InsightResolution,
    Printer,
)
from app.db.scopes import live
from app.modules.analytics.insight_buckets import daily_counts, encode_daily_evidence
from app.modules.analytics.insight_catalog import INSIGHT_DEFINITIONS
from app.modules.analytics.insight_statistics import (
    DurationCohort,
    DurationCounts,
    DurationFinding,
    PrinterCohort,
    detect_duration_drift,
    wilson_interval,
)

_OBSERVATION_WINDOW = timedelta(
    days=INSIGHT_DEFINITIONS[InsightKind.DURATION_DRIFT].window_days
)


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
    printer_name: str
    filament_profile_name: str
    spool_filament_id: int | None
    opened_at: datetime
    helpful: bool | None
    applied_factor: float | None


def evaluate_duration(path: Path, through: datetime) -> list[DurationFinding]:
    from app.modules.analytics.duckdb_projection import connect

    end = ensure_utc(through).replace(tzinfo=None)
    with connect(path) as engine:
        rows = engine.execute(
            """
            WITH measured AS (
                SELECT p.printer_id, profile.id AS profile_id, p.slicer_name,
                       p.occurred_at::DATE AS day, p.actual_duration_s / p.estimated_time_s AS factor
                FROM print_job p
                JOIN analytics_printer printer ON printer.id = p.printer_id AND printer.present
                JOIN (
                    SELECT spoolman_filament_id, min(id) AS id
                    FROM analytics_filament_profile
                    WHERE present AND spoolman_filament_id IS NOT NULL
                    GROUP BY spoolman_filament_id HAVING count(*) = 1
                ) profile ON profile.spoolman_filament_id = p.spool_filament_id
                WHERE p.state = 'completed' AND p.actual_duration_s >= 0 AND p.estimated_time_s > 0
                  AND p.slicer_name IS NOT NULL AND p.slicer_name != ''
                  AND p.occurred_at >= ? AND p.occurred_at < ?
            )
            SELECT printer_id, profile_id, slicer_name,
                   count(*), count_if(factor >= 1.15), count_if(factor <= 0.85), median(factor),
                   histogram(day), histogram(day) FILTER (WHERE factor >= 1.15),
                   histogram(day) FILTER (WHERE factor <= 0.85)
            FROM measured GROUP BY printer_id, profile_id, slicer_name
            """,
            [end - _OBSERVATION_WINDOW, end],
        ).fetchall()
    cohorts = []
    histograms = {}
    for (
        printer,
        profile,
        slicer,
        n,
        slower,
        faster,
        factor,
        days,
        slow_days,
        fast_days,
    ) in rows:
        cohort = PrinterCohort(printer, profile, slicer)
        cohorts.append(
            DurationCohort(cohort, DurationCounts(n, slower, faster), factor)
        )
        histograms[cohort] = (days, slow_days, fast_days)
    findings = []
    for finding in detect_duration_drift(cohorts):
        days, slow_days, fast_days = histograms[finding.subject]
        evidence = daily_counts(
            days,
            slow_days if finding.direction is InsightDirection.SLOWER else fast_days,
        )
        findings.append(replace(finding, daily_evidence=evidence))
    return findings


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

    existing = {}
    for row in session.exec(select(InsightFinding).where(InsightFinding.kind == kind)):
        assert (
            row.printer_id is not None
            and row.filament_profile_id is not None
            and row.slicer_name is not None
        )
        existing[
            PrinterCohort(row.printer_id, row.filament_profile_id, row.slicer_name)
        ] = row
    for evidence in findings:
        subject = evidence.subject
        row = existing.pop(subject, None)
        if row is None:
            row = InsightFinding(
                kind=kind,
                printer_id=subject.printer_id,
                filament_profile_id=subject.filament_profile_id,
                slicer_name=subject.slicer_name,
                opened_at=through,
                observed_through=through,
            )
        else:
            if row.resolved_at is None and row.direction is not evidence.direction:
                close_episode(session, row, through)
            if row.resolved_at is not None:
                row.opened_at = through
                row.resolved_at = None
        row.direction = evidence.direction
        row.n = evidence.n
        row.flagged = evidence.flagged
        row.reference_n = evidence.reference_n
        row.reference_flagged = evidence.reference_flagged
        row.duration_factor = evidence.duration_factor
        row.q_value = evidence.q_value
        row.daily_evidence = encode_daily_evidence(evidence.daily_evidence)
        row.observed_through = through
        session.add(row)

    for row in existing.values():
        if row.resolved_at is None:
            close_episode(session, row, through)

    if evaluation is None:
        session.add(InsightEvaluation(kind=kind, evaluated_through=through))
    else:
        evaluation.evaluated_through = through
    return True


def close_episode(session: Session, row: InsightFinding, through: datetime) -> None:
    assert row.id is not None
    row.resolved_at = through
    session.add(
        InsightResolution(
            finding_id=row.id, opened_at=row.opened_at, resolved_at=through
        )
    )


def insight_rate(flagged: int, n: int) -> InsightRate:
    return InsightRate(flagged, n, flagged / n, wilson_interval(flagged, n))


def active_duration_findings(
    session: Session,
    limit: int,
    *,
    user_id: int | None = None,
    printer_id: int | None = None,
    filament_profile_id: int | None = None,
) -> list[DurationInsight]:
    query = (
        Select[InsightFinding, str, str, int | None, bool | None, float | None](
            InsightFinding,
            col(Printer.name),
            col(FilamentProfile.name),
            col(FilamentProfile.spoolman_filament_id),
            col(InsightFeedback.helpful),
            col(DurationCorrection.factor),
        )
        .join(Printer, col(Printer.id) == col(InsightFinding.printer_id))
        .join(
            FilamentProfile,
            col(FilamentProfile.id) == col(InsightFinding.filament_profile_id),
        )
        .outerjoin(
            InsightFeedback,
            and_(
                col(InsightFeedback.finding_id) == col(InsightFinding.id),
                col(InsightFeedback.opened_at) == col(InsightFinding.opened_at),
                col(InsightFeedback.user_id) == user_id,
            ),
        )
        .outerjoin(
            DurationCorrection,
            col(DurationCorrection.finding_id) == col(InsightFinding.id),
        )
        .where(
            InsightFinding.kind == InsightKind.DURATION_DRIFT,
            col(InsightFinding.resolved_at).is_(None),
            col(InsightFeedback.dismissed_at).is_(None),
            or_(
                col(InsightFeedback.snoozed_until).is_(None),
                col(InsightFeedback.snoozed_until) <= utcnow(),
            ),
            live(Printer),
        )
    )
    if printer_id is not None:
        query = query.where(InsightFinding.printer_id == printer_id)
    if filament_profile_id is not None:
        query = query.where(InsightFinding.filament_profile_id == filament_profile_id)
    rows = session.exec(
        query.order_by(
            col(InsightFinding.observed_through).desc(), col(InsightFinding.id)
        ).limit(limit)
    )
    result = []
    for (
        row,
        printer_name,
        profile_name,
        spool_filament_id,
        helpful,
        applied_factor,
    ) in rows:
        assert (
            row.id is not None
            and row.printer_id is not None
            and row.filament_profile_id is not None
        )
        assert (
            row.slicer_name is not None
            and row.direction is not None
            and row.duration_factor is not None
        )
        assert row.flagged is not None and row.n is not None
        assert (
            row.reference_flagged is not None
            and row.reference_n is not None
            and row.q_value is not None
        )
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
                insight_rate(row.flagged, row.n),
                insight_rate(row.reference_flagged, row.reference_n),
                printer_name,
                profile_name,
                spool_filament_id,
                ensure_utc(row.opened_at),
                helpful,
                applied_factor,
            )
        )
    return result
