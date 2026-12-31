"""Reconciling a fresh analytics occurrence preserves a finding's identity and history."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import select

from app.db.models import InsightDirection, InsightFinding, InsightResolution, Printer
from app.modules.analytics.insight_actions import RateInsight, record_feedback
from app.modules.analytics.insight_statistics import DurationFinding, PrinterCohort
from app.modules.analytics.insights import active_duration_findings, reconcile_duration

_START = datetime(2026, 3, 1, tzinfo=UTC)
_NEXT = _START + timedelta(hours=1)
_LATER = _NEXT + timedelta(hours=1)


@pytest.fixture
def evidence(make_printer, make_filament_profile):
    return DurationFinding(
        PrinterCohort(make_printer().id, make_filament_profile().id, "OrcaSlicer"),
        InsightDirection.SLOWER,
        40,
        35,
        40,
        1,
        1.2,
        0.001,
    )


class TestDurationReconciliation:
    def test_limits_duration_votes_to_the_current_episode(
        self, db_session, evidence, make_user
    ):
        viewer, other = make_user(superuser=True), make_user(superuser=True)
        reconcile_duration(db_session, _START, [evidence])
        db_session.commit()
        [finding] = active_duration_findings(db_session, 10, user_id=viewer.id)
        record_feedback(
            db_session,
            finding.id,
            viewer,
            RateInsight(action="rate", opened_at=finding.opened_at, helpful=False),
        )

        [rated] = active_duration_findings(db_session, 10, user_id=viewer.id)
        [unrated] = active_duration_findings(db_session, 10, user_id=other.id)
        assert rated.helpful is False
        assert unrated.helpful is None

        reconcile_duration(db_session, _NEXT, [])
        db_session.commit()
        reconcile_duration(db_session, _LATER, [evidence])
        db_session.commit()

        [reopened] = active_duration_findings(db_session, 10, user_id=viewer.id)
        assert reopened.id == finding.id
        assert reopened.opened_at == _LATER
        assert reopened.helpful is None

    def test_reconciles_the_same_subject_in_place(self, db_session, evidence):
        assert reconcile_duration(db_session, _START, [evidence])
        db_session.commit()
        [initial] = active_duration_findings(db_session, 10)

        updated = replace(evidence, flagged=36)
        assert reconcile_duration(db_session, _NEXT, [updated])
        db_session.commit()

        [current] = active_duration_findings(db_session, 10)
        assert current.id == initial.id
        assert current.cohort.numerator == 36

    def test_retries_leave_the_evidence_once(self, db_session, evidence):
        assert reconcile_duration(db_session, _START, [evidence])
        db_session.commit()

        assert not reconcile_duration(db_session, _START, [evidence])
        assert len(db_session.exec(select(InsightFinding)).all()) == 1

    def test_keeps_a_closed_episode_after_recurrence(self, db_session, evidence):
        reconcile_duration(db_session, _START, [evidence])
        db_session.commit()
        reconcile_duration(db_session, _NEXT, [])
        db_session.commit()
        assert active_duration_findings(db_session, 10) == []

        reconcile_duration(db_session, _LATER, [evidence])
        db_session.commit()

        [active] = active_duration_findings(db_session, 10)
        [history] = db_session.exec(select(InsightResolution)).all()
        assert history.finding_id == active.id
        assert (history.opened_at, history.resolved_at) == (
            _START.replace(tzinfo=None),
            _NEXT.replace(tzinfo=None),
        )

    def test_rejects_an_older_retry_after_an_empty_evaluation(
        self, db_session, evidence
    ):
        reconcile_duration(db_session, _NEXT, [])
        db_session.commit()

        assert not reconcile_duration(db_session, _START, [evidence])
        assert db_session.exec(select(InsightFinding)).all() == []

    def test_records_the_previous_episode_when_the_direction_changes(
        self, db_session, evidence
    ):
        reconcile_duration(db_session, _START, [evidence])
        db_session.commit()
        opposite = replace(
            evidence, direction=InsightDirection.FASTER, duration_factor=0.8
        )

        reconcile_duration(db_session, _NEXT, [opposite])
        db_session.commit()

        [current] = active_duration_findings(db_session, 10)
        [previous] = db_session.exec(select(InsightResolution)).all()
        assert current.direction is InsightDirection.FASTER
        assert previous.finding_id == current.id
        assert previous.resolved_at == _NEXT.replace(tzinfo=None)

    def test_hides_a_trashed_printer_before_the_next_evaluation(
        self, db_session, evidence
    ):
        reconcile_duration(db_session, _START, [evidence])
        db_session.commit()
        printer = db_session.get_one(Printer, evidence.subject.printer_id)
        printer.deleted_at = _NEXT
        db_session.commit()

        assert active_duration_findings(db_session, 10) == []
