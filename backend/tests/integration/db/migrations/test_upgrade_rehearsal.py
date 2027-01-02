"""The populated upgrade check must seed the schema it actually measures."""

import pytest
from sqlmodel import Session, col, create_engine, select

from app.db.models import PrintJob, ProvenanceCapture
from benchmarks.database.upgrade_rehearsal import measure
from tests.containers import fresh_postgres_database


class TestMeasure:
    @pytest.mark.parametrize(
        "dialect", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
    )
    def test_rehearsal_keeps_history_across_the_index_upgrade(self, tmp_path, dialect):
        path = tmp_path / "rehearsal.db"
        url = (
            f"sqlite:///{path}"
            if dialect == "sqlite"
            else fresh_postgres_database("rehearsal")
        )
        engine = create_engine(url)
        try:
            # Keep a partial batch and a soft-deleted print in the source revision.
            measure(url, path, engine, 21)
            with Session(engine) as session:
                jobs = session.exec(
                    select(PrintJob).order_by(col(PrintJob.created_at))
                ).all()
                assert [job.remote_filename for job in jobs] == [
                    f"job-{i}.gcode" for i in range(21)
                ]
                assert [job.remote_filename for job in jobs if job.deleted_at] == [
                    "job-19.gcode"
                ]
                captures = session.exec(select(ProvenanceCapture)).all()
                assert {row.snapshot_sha256 for row in captures} == {
                    f"{i:064x}" for i in range(0, 21, 5)
                }
        finally:
            engine.dispose()
