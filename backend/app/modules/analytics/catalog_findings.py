"""Durable findings and current authorization on their subjects."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import and_, or_
from sqlmodel import Session, col, select
from sqlmodel.sql.expression import Select

from app.core.time import ensure_utc, utcnow
from app.db.models import (
    InsightEvaluation,
    InsightFeedback,
    InsightFinding,
    InsightKind,
    InsightMaintenance,
    Model,
    Printer,
    User,
)
from app.db.scopes import live
from app.modules.analytics.insight_buckets import encode_daily_evidence
from app.modules.analytics.insight_catalog import (
    DIRECT_INSIGHT_DEFINITIONS,
    INSIGHT_DEFINITIONS,
    ComparisonFinding,
    InsightAction,
    InsightAudience,
    catalog_kinds,
)
from app.modules.analytics.insights import InsightRate, close_episode, insight_rate
from app.modules.analytics.metric_catalog import MetricKind
from app.modules.analytics.operational_insights import (
    OPERATIONAL_EVIDENCE,
    OperationalEvaluation,
    OperationalEvidence,
)
from app.modules.library.model_views.access import accessible_live_model_ids_stmt

_OPERATION_KINDS = tuple(
    kind
    for kind, spec in DIRECT_INSIGHT_DEFINITIONS.items()
    if spec.audience is InsightAudience.ADMIN
)


@dataclass(frozen=True)
class _InsightSummary:
    id: int
    printer_id: int | None
    printer_name: str | None
    model_id: int | None
    model_name: str | None
    opened_at: datetime
    observed_through: datetime
    helpful: bool | None


@dataclass(frozen=True)
class CatalogInsight(_InsightSummary):
    kind: InsightKind
    label: str
    maintenance_window_id: int | None
    observed_from: datetime
    cohort: InsightRate
    reference: InsightRate
    q_value: float
    metric: MetricKind
    action: InsightAction | None


@dataclass(frozen=True)
class OperationalInsight(_InsightSummary):
    evidence: OperationalEvidence
    action: InsightAction


def reconcile_catalog(
    session: Session,
    through: datetime,
    comparisons: list[ComparisonFinding],
    operations: OperationalEvaluation,
) -> bool:
    through = ensure_utc(through).replace(tzinfo=None)
    results = defaultdict(dict)
    for finding in comparisons:
        row = finding.comparison
        results[row.kind][row.subject] = dict(
            printer_id=row.printer_id,
            model_id=row.model_id,
            label=row.label,
            n=row.n,
            flagged=row.flagged,
            reference_n=row.reference_n,
            reference_flagged=row.reference_flagged,
            q_value=finding.q_value,
            daily_evidence=encode_daily_evidence(row.daily_evidence),
        )
    for finding in operations.findings:
        results[finding.evidence.kind][finding.subject] = dict(
            printer_id=finding.printer_id,
            label="",
            operational_payload=finding.evidence.model_dump_json(),
        )
    watermarks = {row.kind: row for row in session.exec(select(InsightEvaluation))}
    kinds = tuple(
        kind
        for kind in sorted(set(catalog_kinds()) | operations.evaluated)
        if kind not in watermarks or watermarks[kind].evaluated_through < through
    )
    if not kinds:
        return False
    existing = defaultdict(dict)
    for row in session.exec(
        select(InsightFinding).where(col(InsightFinding.kind).in_(kinds))
    ):
        existing[row.kind][row.subject] = row
    for kind in kinds:
        for subject, values in results[kind].items():
            row = existing[kind].pop(subject, None)
            if row is None:
                session.add(
                    InsightFinding(
                        kind=kind,
                        subject=subject,
                        opened_at=through,
                        observed_through=through,
                        **values,
                    )
                )
            else:
                if row.resolved_at is not None:
                    row.opened_at = through
                    row.resolved_at = None
                row.observed_through = through
                row.sqlmodel_update(values)
        for row in existing[kind].values():
            if row.resolved_at is None:
                close_episode(session, row, through)
        watermark = watermarks.get(kind)
        if watermark is None:
            session.add(InsightEvaluation(kind=kind, evaluated_through=through))
        else:
            watermark.evaluated_through = through
    return True


def subject_permission(session: Session, user: User):
    visible_models = accessible_live_model_ids_stmt(session, user)
    visible_printers = select(Printer.id).where(live(Printer))
    pred = or_(
        col(InsightFinding.model_id).is_(None),
        col(InsightFinding.model_id).in_(visible_models),
    )
    if user.is_superuser:
        return and_(
            pred,
            or_(
                col(InsightFinding.printer_id).is_(None),
                col(InsightFinding.printer_id).in_(visible_printers),
            ),
        )
    model_kinds = [
        kind
        for kind, spec in INSIGHT_DEFINITIONS.items()
        if spec.audience is InsightAudience.MODEL_VIEW
    ]
    return and_(
        col(InsightFinding.kind).in_(model_kinds),
        col(InsightFinding.model_id).in_(visible_models),
    )


def active_catalog_findings(
    session: Session,
    user: User,
    limit: int,
    *,
    printer_id: int | None,
    model_id: int | None,
) -> list[CatalogInsight | OperationalInsight]:
    query = (
        Select[InsightFinding, str | None, str | None, bool | None, int | None](
            InsightFinding,
            col(Printer.name),
            col(Model.name),
            col(InsightFeedback.helpful),
            col(InsightMaintenance.window_id),
        )
        .outerjoin(Printer, col(Printer.id) == col(InsightFinding.printer_id))
        .outerjoin(Model, col(Model.id) == col(InsightFinding.model_id))
        .outerjoin(
            InsightFeedback,
            and_(
                col(InsightFeedback.finding_id) == col(InsightFinding.id),
                col(InsightFeedback.opened_at) == col(InsightFinding.opened_at),
                col(InsightFeedback.user_id) == user.id,
            ),
        )
        .outerjoin(
            InsightMaintenance,
            and_(
                col(InsightMaintenance.finding_id) == col(InsightFinding.id),
                col(InsightMaintenance.opened_at) == col(InsightFinding.opened_at),
            ),
        )
        .where(
            col(InsightFinding.kind).in_((*catalog_kinds(), *_OPERATION_KINDS)),
            subject_permission(session, user),
            col(InsightFinding.resolved_at).is_(None),
            col(InsightFeedback.dismissed_at).is_(None),
            or_(
                col(InsightFeedback.snoozed_until).is_(None),
                col(InsightFeedback.snoozed_until) <= utcnow(),
            ),
        )
    )
    if printer_id is not None:
        query = query.where(InsightFinding.printer_id == printer_id)
    if model_id is not None:
        query = query.where(InsightFinding.model_id == model_id)
    result: list[CatalogInsight | OperationalInsight] = []
    for finding, printer, model, helpful, maintenance_window_id in session.exec(
        query.order_by(
            col(InsightFinding.q_value).asc().nulls_last(), col(InsightFinding.id)
        ).limit(limit)
    ):
        assert finding.id is not None and finding.label is not None
        end = ensure_utc(finding.observed_through)
        common = (
            finding.id,
            finding.printer_id,
            printer,
            finding.model_id,
            model,
            ensure_utc(finding.opened_at),
            end,
            helpful,
        )
        if finding.operational_payload is not None:
            result.append(
                OperationalInsight(
                    *common,
                    OPERATIONAL_EVIDENCE.validate_json(finding.operational_payload),
                    DIRECT_INSIGHT_DEFINITIONS[finding.kind].action,
                )
            )
            continue
        spec = INSIGHT_DEFINITIONS[finding.kind]
        assert finding.flagged is not None and finding.n is not None
        assert (
            finding.reference_flagged is not None
            and finding.reference_n is not None
            and finding.q_value is not None
        )
        result.append(
            CatalogInsight(
                *common,
                finding.kind,
                finding.label,
                maintenance_window_id,
                end - timedelta(days=spec.window_days),
                insight_rate(finding.flagged, finding.n),
                insight_rate(finding.reference_flagged, finding.reference_n),
                finding.q_value,
                spec.metric,
                spec.action,
            )
        )
    return result
