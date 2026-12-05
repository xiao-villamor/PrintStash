"""The insight scheduler defers evaluation until the projection is current."""

from datetime import UTC, datetime

import pytest
from pydantic import SecretStr

from app.core.config import _overlay
from app.db.models import AnalyticsProjectionState, JobKind, PrintJobState
from app.modules.analytics.insight_jobs import definition
from app.modules.work import nudge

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
