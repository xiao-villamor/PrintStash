"""An upload failure stays primary even when its empty Model cannot be removed."""

import pytest

from app.db.session import get_session_factory
from app.modules.ingestion.unused_models import withdrawn_on_failure


class TestWithdrawnOnFailure:
    def test_reports_cleanup_failure_on_original_error(
        self, db_session, make_model, monkeypatch
    ):
        def offline():
            raise OSError("database offline")

        factory = get_session_factory()
        monkeypatch.setattr(factory, "scoped_session", offline)

        model = make_model()
        failure = ValueError("invalid upload")
        with (
            pytest.raises(ValueError, match="invalid upload") as raised,
            withdrawn_on_failure(db_session, factory, model, keep_on=TimeoutError),
        ):
            raise failure
        assert raised.value is failure
        assert failure.__notes__ == ["unused model cleanup failed: database offline"]
