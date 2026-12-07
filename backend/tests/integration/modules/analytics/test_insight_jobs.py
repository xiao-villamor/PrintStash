"""The insight scheduler defers evaluation until the projection is current."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr
from sqlmodel import select

from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import (
    AnalyticsProjectionState,
    InsightEvaluation,
    InsightFinding,
    InsightKind,
    JobKind,
    PrintJobState,
)
from app.modules.analytics import insight_jobs
from app.modules.analytics.insight_jobs import definition
from app.modules.analytics.operational_insights import (
    OperationalEvaluation,
    OperationalFinding,
    SpoolShortageEvidence,
)
from app.modules.work import nudge
from tests.factories import build_job, build_printer

_FUTURE_OCCURRENCE = datetime(2099, 3, 1, tzinfo=UTC)


class TestInsightSource:
    @pytest.mark.parametrize("stale", ["layout", "unapplied_print"])
    def test_defers_until_the_projection_is_current(
        self,
        db_session,
        work_engine,
        make_model,
        make_file,
        make_print_job,
        monkeypatch,
        tmp_path,
        stale,
    ):
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics/prints.duckdb")
        )
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        source = definition().source
        assert source is not None
        assert source.pending(db_session, now=_FUTURE_OCCURRENCE, limit=1)

        if stale == "layout":
            db_session.get_one(AnalyticsProjectionState, 1).layout_fingerprint = (
                "a" * 64
            )
            db_session.commit()
        else:
            make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED)

        assert source.pending(db_session, now=_FUTURE_OCCURRENCE, limit=1) == []


@pytest.fixture
def ready(db_session, work_engine, monkeypatch, tmp_path):
    """A configured analytics projection that has applied every source change."""
    monkeypatch.setitem(_overlay, "data_root", tmp_path)
    monkeypatch.setitem(
        _overlay, "analytics_url", SecretStr("duckdb:///analytics/prints.duckdb")
    )

    def current():
        """Apply every pending change and name the projection's generation."""
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        state = db_session.get_one(AnalyticsProjectionState, 1)
        db_session.refresh(state)
        return f"generation/{state.source_epoch}/{state.applied_generation}"

    current()
    return current


class _Context:
    def __init__(self, subject_key, *, cancelled_after=None):
        self.subject_key = subject_key
        self.checks = 0
        self.cancelled_after = cancelled_after
        self.fields = {}

    def cancelled(self):
        self.checks += 1
        return self.cancelled_after is not None and self.checks > self.cancelled_after

    def update(self, **fields):
        self.fields.update(fields)


def _watermarks(session):
    session.expire_all()
    return {
        row.kind: row.evaluated_through
        for row in session.exec(select(InsightEvaluation))
    }


def _evaluate(context):
    [step] = definition().steps
    step.fn(context)  # type: ignore[arg-type]


def _shortage(printer_id):
    return OperationalEvaluation(
        frozenset({InsightKind.SPOOL_SHORTAGE}),
        [
            OperationalFinding(
                printer_id,
                "spool/3",
                SpoolShortageEvidence(
                    spool_id=3, queued=3, required_grams=150, remaining_grams=100
                ),
            )
        ],
    )


class TestInsightRetry:
    def test_waits_out_the_retry_after_a_failure(self, db_session, ready):
        source = definition().source
        assert source is not None
        on_failure = definition().on_failure
        assert on_failure is not None
        now = utcnow().replace(tzinfo=UTC)

        on_failure(db_session, ready(), "boom")
        db_session.commit()

        due = source.next_due(db_session, now=now)
        assert source.pending(db_session, now=now, limit=1) == []
        assert due is not None
        assert now < due <= now + timedelta(seconds=31)
        assert source.pending(db_session, now=_FUTURE_OCCURRENCE, limit=1)

    def test_offers_nothing_while_an_evaluation_is_active(self, db_session, ready):
        ready()
        build_job(db_session, kind=JobKind.ANALYTICS_INSIGHTS)
        source = definition().source
        assert source is not None

        assert source.pending(db_session, now=_FUTURE_OCCURRENCE, limit=1) == []


class TestEvaluate:
    def test_does_nothing_without_analytics(self, db_session):
        context = _Context("generation/epoch/1")

        _evaluate(context)

        assert db_session.exec(select(InsightEvaluation)).all() == []
        assert context.fields == {}

    def test_skips_a_superseded_generation(self, db_session, ready):
        ready()
        before = _watermarks(db_session)

        _evaluate(_Context("generation/superseded/0"))

        assert _watermarks(db_session) == before

    @pytest.mark.parametrize("after", [0, 1], ids=["before", "while-evaluating"])
    def test_stops_when_cancelled(self, db_session, ready, after):
        context = _Context(ready(), cancelled_after=after)
        before = _watermarks(db_session)

        _evaluate(context)

        assert _watermarks(db_session) == before
        assert context.fields == {}

    def test_discards_results_when_the_projection_moves_during_evaluation(
        self, db_session, ready, make_model, make_file, make_print_job, monkeypatch
    ):
        printer = build_printer(db_session)
        subject = ready()

        def moved(session, path):
            # A print commits while the insights are being computed.
            make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED)
            return _shortage(printer.id)

        monkeypatch.setattr(insight_jobs, "evaluate_operations", moved)

        _evaluate(_Context(subject))

        assert db_session.exec(select(InsightFinding)).all() == []

    def test_publishes_a_catalog_only_change(self, db_session, ready, monkeypatch):
        printer = build_printer(db_session)
        monkeypatch.setattr(
            insight_jobs,
            "evaluate_operations",
            lambda session, path: _shortage(printer.id),
        )
        context = _Context(ready())

        _evaluate(context)

        [finding] = db_session.exec(select(InsightFinding)).all()
        assert finding.kind is InsightKind.SPOOL_SHORTAGE
        assert context.fields == {
            "result": {"active_duration_findings": 0, "active_comparison_findings": 0}
        }
