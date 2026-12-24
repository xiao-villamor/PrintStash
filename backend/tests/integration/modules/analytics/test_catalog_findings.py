"""Catalog findings open, close and reopen as episodes, and list by subject."""

from datetime import timedelta

from sqlmodel import select

from app.core.time import utcnow
from app.db.models import InsightFinding, InsightKind, InsightResolution
from app.modules.analytics.catalog_findings import (
    active_catalog_findings,
    reconcile_catalog,
)
from app.modules.analytics.insight_actions import RateInsight, record_feedback
from app.modules.analytics.insight_catalog import ComparisonFinding, InsightComparison
from app.modules.analytics.operational_insights import OperationalEvaluation
from tests.factories import build_model, build_printer

_NO_OPERATIONS = OperationalEvaluation(frozenset(), [])


def _degradation(printer_id):
    return ComparisonFinding(
        InsightComparison(
            InsightKind.PRINTER_DEGRADATION, printer_id, None, "", 40, 35, 40, 2, ()
        ),
        0.001,
    )


def _model_failure(model_id):
    return ComparisonFinding(
        InsightComparison(
            InsightKind.MODEL_FAILURE, None, model_id, "", 40, 35, 40, 2, ()
        ),
        0.001,
    )


def _finding(session):
    session.expire_all()
    return session.exec(
        select(InsightFinding).where(
            InsightFinding.kind == InsightKind.PRINTER_DEGRADATION
        )
    ).one()


class TestReconcileCatalog:
    def test_reopens_a_finding_that_returns_after_resolving(self, db_session):
        printer = build_printer(db_session)
        start = utcnow() - timedelta(hours=3)
        reconcile_catalog(db_session, start, [_degradation(printer.id)], _NO_OPERATIONS)
        reconcile_catalog(db_session, start + timedelta(hours=1), [], _NO_OPERATIONS)
        returned = start + timedelta(hours=2)

        reconcile_catalog(
            db_session, returned, [_degradation(printer.id)], _NO_OPERATIONS
        )
        db_session.commit()

        finding = _finding(db_session)
        assert (finding.opened_at, finding.resolved_at) == (
            returned.replace(tzinfo=None),
            None,
        )

    def test_extends_an_open_finding(self, db_session):
        printer = build_printer(db_session)
        start = utcnow() - timedelta(hours=2)
        reconcile_catalog(db_session, start, [_degradation(printer.id)], _NO_OPERATIONS)
        later = start + timedelta(hours=1)

        reconcile_catalog(db_session, later, [_degradation(printer.id)], _NO_OPERATIONS)
        db_session.commit()

        finding = _finding(db_session)
        assert (finding.opened_at, finding.observed_through) == (
            start.replace(tzinfo=None),
            later.replace(tzinfo=None),
        )

    def test_records_one_resolution_per_episode(self, db_session):
        printer = build_printer(db_session)
        start = utcnow() - timedelta(hours=3)
        reconcile_catalog(db_session, start, [_degradation(printer.id)], _NO_OPERATIONS)
        for hours in (1, 2):
            reconcile_catalog(
                db_session, start + timedelta(hours=hours), [], _NO_OPERATIONS
            )
        db_session.commit()

        assert len(db_session.exec(select(InsightResolution)).all()) == 1


class TestActiveCatalogFindings:
    def test_lists_only_the_requested_printer(self, db_session, make_user):
        first, second = build_printer(db_session), build_printer(db_session)
        reconcile_catalog(
            db_session,
            utcnow(),
            [_degradation(first.id), _degradation(second.id)],
            _NO_OPERATIONS,
        )
        db_session.commit()

        rows = active_catalog_findings(
            db_session,
            make_user(superuser=True),
            10,
            printer_id=second.id,
            model_id=None,
        )

        assert [row.printer_id for row in rows] == [second.id]

    def test_lists_only_the_requested_model(self, db_session, make_user):
        first, second = build_model(db_session), build_model(db_session)
        reconcile_catalog(
            db_session,
            utcnow(),
            [_model_failure(first.id), _model_failure(second.id)],
            _NO_OPERATIONS,
        )
        db_session.commit()

        rows = active_catalog_findings(
            db_session,
            make_user(superuser=True),
            10,
            printer_id=None,
            model_id=first.id,
        )

        assert [row.model_id for row in rows] == [first.id]

    def test_limits_tied_findings_by_finding_id(self, db_session, make_user):
        first, second = build_printer(db_session), build_printer(db_session)
        reconcile_catalog(
            db_session,
            utcnow(),
            [_degradation(second.id), _degradation(first.id)],
            _NO_OPERATIONS,
        )
        db_session.commit()

        rows = active_catalog_findings(
            db_session, make_user(superuser=True), 1, printer_id=None, model_id=None
        )

        assert [row.printer_id for row in rows] == [second.id]

    def test_shows_only_the_viewers_rating(self, db_session, make_user):
        viewer, other = make_user(superuser=True), make_user(superuser=True)
        printer = build_printer(db_session)
        opened = utcnow()
        reconcile_catalog(
            db_session, opened, [_degradation(printer.id)], _NO_OPERATIONS
        )
        db_session.commit()
        finding = _finding(db_session)
        record_feedback(
            db_session,
            finding.id,
            other,
            RateInsight(action="rate", opened_at=opened, helpful=True),
        )
        record_feedback(
            db_session,
            finding.id,
            viewer,
            RateInsight(action="rate", opened_at=opened, helpful=False),
        )

        rows = active_catalog_findings(
            db_session, viewer, 10, printer_id=None, model_id=None
        )

        [row] = rows
        assert row.helpful is False
