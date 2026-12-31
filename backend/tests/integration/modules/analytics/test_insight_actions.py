"""Insight actions refuse changed, mismatched or conflicting confirmations."""

from datetime import timedelta

import pytest
from sqlmodel import select

from app.core.errors import OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    InsightDirection,
    InsightFeedback,
    InsightFinding,
    InsightKind,
)
from app.modules.analytics.catalog_findings import reconcile_catalog
from app.modules.analytics.insight_actions import (
    ConfirmDurationCorrection,
    ConfirmMaintenance,
    RateInsight,
    confirm_duration_correction,
    confirm_maintenance_window,
    record_feedback,
)
from app.modules.analytics.insight_catalog import ComparisonFinding, InsightComparison
from app.modules.analytics.insight_statistics import DurationFinding, PrinterCohort
from app.modules.analytics.insights import reconcile_duration
from app.modules.analytics.operational_insights import OperationalEvaluation
from tests.factories import build_filament_profile, build_printer


def _maintenance_finding(session, printer_id):
    at = utcnow()
    reconcile_catalog(
        session,
        at,
        [
            ComparisonFinding(
                InsightComparison(
                    InsightKind.MAINTENANCE_DRIFT,
                    printer_id,
                    None,
                    "nozzle",
                    40,
                    35,
                    40,
                    2,
                    (),
                ),
                0.001,
            )
        ],
        OperationalEvaluation(frozenset(), []),
    )
    session.commit()
    return _only(session, InsightKind.MAINTENANCE_DRIFT)


def _duration_finding(session, printer, profile, at):
    reconcile_duration(
        session,
        at,
        [
            DurationFinding(
                PrinterCohort(printer.id, profile.id, "OrcaSlicer"),
                InsightDirection.SLOWER,
                40,
                35,
                40,
                5,
                1.25,
                0.001,
            )
        ],
    )
    session.commit()


def _only(session, kind):
    session.expire_all()
    return session.exec(select(InsightFinding).where(InsightFinding.kind == kind)).one()


@pytest.fixture
def admin(make_user):
    return make_user(superuser=True)


class TestRecordFeedback:
    def test_updates_an_earlier_rating_of_the_same_episode(self, db_session, admin):
        printer = build_printer(db_session)
        _duration_finding(
            db_session, printer, build_filament_profile(db_session), utcnow()
        )
        finding = _only(db_session, InsightKind.DURATION_DRIFT)
        opened = ensure_utc(finding.opened_at)

        for helpful in (True, False):
            record_feedback(
                db_session,
                finding.id,
                admin,
                RateInsight(action="rate", opened_at=opened, helpful=helpful),
            )

        [feedback] = db_session.exec(select(InsightFeedback)).all()
        assert feedback.helpful is False

    def test_refuses_feedback_on_another_episode(self, db_session, admin):
        printer = build_printer(db_session)
        _duration_finding(
            db_session, printer, build_filament_profile(db_session), utcnow()
        )
        finding = _only(db_session, InsightKind.DURATION_DRIFT)

        with pytest.raises(OperationError, match="insight_changed"):
            record_feedback(
                db_session,
                finding.id,
                admin,
                RateInsight(
                    action="rate",
                    opened_at=ensure_utc(finding.opened_at) - timedelta(days=1),
                    helpful=True,
                ),
            )


class TestConfirmDurationCorrection:
    def test_moves_the_correction_to_a_later_observation(self, db_session, admin):
        printer = build_printer(db_session)
        profile = build_filament_profile(db_session)
        first = utcnow() - timedelta(hours=1)
        _duration_finding(db_session, printer, profile, first)
        finding = _only(db_session, InsightKind.DURATION_DRIFT)
        confirm_duration_correction(
            db_session,
            finding.id,
            admin,
            ConfirmDurationCorrection(
                observed_through=ensure_utc(finding.observed_through), confirmed=True
            ),
        )
        _duration_finding(db_session, printer, profile, utcnow())
        later = _only(db_session, InsightKind.DURATION_DRIFT)

        receipt = confirm_duration_correction(
            db_session,
            later.id,
            admin,
            ConfirmDurationCorrection(
                observed_through=ensure_utc(later.observed_through), confirmed=True
            ),
        )

        assert receipt.observed_through == ensure_utc(later.observed_through)
        assert receipt.factor == 1.25

    def test_refuses_a_finding_of_another_kind(self, db_session, admin):
        finding = _maintenance_finding(db_session, build_printer(db_session).id)

        with pytest.raises(OperationError, match="insight_not_found"):
            confirm_duration_correction(
                db_session,
                finding.id,
                admin,
                ConfirmDurationCorrection(
                    observed_through=ensure_utc(finding.observed_through),
                    confirmed=True,
                ),
            )


class TestConfirmMaintenanceWindow:
    def _command(
        self, finding, *, starts_in=timedelta(hours=1), length=timedelta(hours=2)
    ):
        starts = utcnow() + starts_in
        return ConfirmMaintenance(
            observed_through=ensure_utc(finding.observed_through),
            confirmed=True,
            starts_at=starts,
            ends_at=starts + length,
        )

    def test_refuses_a_finding_of_another_kind(self, db_session, admin):
        printer = build_printer(db_session)
        _duration_finding(
            db_session, printer, build_filament_profile(db_session), utcnow()
        )
        finding = _only(db_session, InsightKind.DURATION_DRIFT)

        with pytest.raises(OperationError, match="insight_not_found"):
            confirm_maintenance_window(
                db_session, finding.id, admin, self._command(finding)
            )

    def test_refuses_a_second_window_for_the_same_episode(self, db_session, admin):
        finding = _maintenance_finding(db_session, build_printer(db_session).id)
        confirm_maintenance_window(
            db_session, finding.id, admin, self._command(finding)
        )

        with pytest.raises(OperationError, match="insight_maintenance_exists"):
            confirm_maintenance_window(
                db_session,
                finding.id,
                admin,
                self._command(finding, starts_in=timedelta(days=1)),
            )

    def test_refuses_a_changed_observation(self, db_session, admin):
        finding = _maintenance_finding(db_session, build_printer(db_session).id)
        command = self._command(finding).model_copy(
            update={
                "observed_through": ensure_utc(finding.observed_through)
                - timedelta(minutes=1)
            }
        )

        with pytest.raises(OperationError, match="insight_changed"):
            confirm_maintenance_window(db_session, finding.id, admin, command)

    @pytest.mark.parametrize(
        ("starts_in", "length"),
        [(-timedelta(hours=1), timedelta(hours=2)), (timedelta(hours=1), timedelta(0))],
        ids=["starts-in-the-past", "empty"],
    )
    def test_refuses_an_invalid_window(self, db_session, admin, starts_in, length):
        finding = _maintenance_finding(db_session, build_printer(db_session).id)

        with pytest.raises(OperationError, match="maintenance_window_invalid"):
            confirm_maintenance_window(
                db_session,
                finding.id,
                admin,
                self._command(finding, starts_in=starts_in, length=length),
            )
