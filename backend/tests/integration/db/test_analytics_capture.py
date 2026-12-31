"""Transactional print-job capture covers direct SQL as well as ORM writes."""

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, delete, insert, text, update
from sqlmodel import SQLModel

from app.db import analytics_capture, analytics_statistics_capture_v2
from app.db.models import (
    FailureCategory,
    PrintJob,
    PrintJobState,
    PrintReview,
    PrintVerdict,
)

_LOOKUP = text(
    "SELECT revision, applied_revision FROM analytics_changes WHERE fact_kind = 'print_job' AND subject_id = :id"
)


class TestPrintJobCapture:
    def test_records_the_insert(
        self, db_session, make_file, make_model, make_print_job
    ):
        job = make_print_job(make_file(make_model()))

        assert db_session.execute(_LOOKUP, {"id": job.id}).one() == (1, 0)

    @pytest.mark.parametrize("operation", ["update", "delete"])
    def test_records_core_mutations(
        self, db_session, make_file, make_model, make_print_job, operation
    ):
        job = make_print_job(make_file(make_model()))
        params = {"id": job.id}
        statements = {
            "update": update(PrintJob)
            .where(PrintJob.id == job.id)
            .values(state=PrintJobState.COMPLETED),
            "delete": delete(PrintJob).where(PrintJob.id == job.id),
        }

        db_session.execute(statements[operation])
        db_session.commit()

        assert db_session.execute(_LOOKUP, params).one() == (2, 0)

    def test_rolls_back_the_revision(
        self, db_session, make_file, make_model, make_print_job
    ):
        job = make_print_job(make_file(make_model()))
        params = {"id": job.id}

        db_session.execute(update(PrintJob).where(PrintJob.id == job.id).values(cost=5))
        db_session.rollback()

        assert db_session.execute(_LOOKUP, params).one() == (1, 0)

    def test_ignores_a_noop(self, db_session, make_file, make_model, make_print_job):
        job = make_print_job(make_file(make_model()))

        db_session.execute(
            update(PrintJob).where(PrintJob.id == job.id).values(state=job.state)
        )
        db_session.commit()

        assert db_session.execute(_LOOKUP, {"id": job.id}).one() == (1, 0)


class TestPrintReviewCapture:
    """A verdict changes the facts of its print, whoever writes it."""

    @pytest.fixture
    def reviewed(self, db_session, make_file, make_model, make_print_job):
        job = make_print_job(make_file(make_model()), state=PrintJobState.COMPLETED)
        db_session.execute(
            insert(PrintReview).values(job_id=job.id, verdict=PrintVerdict.BAD)
        )
        db_session.commit()
        return job.id

    def test_records_a_new_verdict(self, db_session, reviewed):
        assert db_session.execute(_LOOKUP, {"id": reviewed}).one() == (2, 0)

    @pytest.mark.parametrize(
        ("values", "revision"),
        [
            ({"verdict": PrintVerdict.GOOD}, 3),
            ({"failure_category": FailureCategory.CLOG}, 3),
            ({"verdict": PrintVerdict.BAD}, 2),
        ],
        ids=["verdict", "reason", "same"],
    )
    def test_records_only_a_changed_verdict(
        self, db_session, reviewed, values, revision
    ):
        db_session.execute(
            update(PrintReview).where(PrintReview.job_id == reviewed).values(**values)
        )
        db_session.commit()

        assert db_session.execute(_LOOKUP, {"id": reviewed}).one() == (revision, 0)

    def test_records_a_removed_verdict(self, db_session, reviewed):
        db_session.execute(delete(PrintReview).where(PrintReview.job_id == reviewed))
        db_session.commit()

        assert db_session.execute(_LOOKUP, {"id": reviewed}).one() == (3, 0)


def _triggers(engine) -> set[str]:
    with engine.connect() as connection:
        return {
            name
            for (name,) in connection.execute(
                text("SELECT name FROM sqlite_master WHERE type = 'trigger'")
            )
        }


def _create(tables):
    """Create only *tables*, as a database from an older release would hold."""
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(
        engine, tables=[SQLModel.metadata.tables[name] for name in tables]
    )
    return engine


class TestCaptureInstallation:
    @pytest.mark.parametrize(
        "operation", [analytics_capture.install, analytics_capture.uninstall]
    )
    def test_rejects_an_unsupported_dialect(self, operation):
        connection = SimpleNamespace(dialect=SimpleNamespace(name="oracle"))

        with pytest.raises(ValueError, match="Unsupported analytics capture dialect"):
            operation(connection)  # type: ignore[arg-type]

    def test_installs_print_job_capture_on_a_schema_before_statistics(self):
        engine = _create(
            (
                "analytics_changes",
                "print_jobs",
                "files",
                "models",
                "collections",
                "printers",
                "metadata",
            )
        )

        triggers = _triggers(engine)

        assert {
            "ps_analytics_print_job_v1_insert",
            "ps_analytics_print_job_v1_update",
            "ps_analytics_print_job_v1_delete",
        } <= triggers
        assert any(name.startswith("ps_analytics_metadata_v1") for name in triggers)

    def test_installs_statistics_capture_without_failure_classification(self):
        engine = _create(
            (
                "analytics_changes",
                *sorted(analytics_statistics_capture_v2.SOURCE_TABLES),
            )
        )

        triggers = _triggers(engine)

        assert triggers
        assert not any(
            name.startswith("ps_analytics_print_failures_v1") for name in triggers
        )
