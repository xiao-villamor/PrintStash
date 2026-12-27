"""Existing unique lookup keys and their rows survive the secondary-index upgrade."""

import pytest
from sqlalchemy import inspect
from sqlmodel import Session, col, create_engine, select

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import MultipartModel, PrintJob, PrintJobState, ProvenanceCapture
from tests.containers import fresh_postgres_database
from tests.factories import (
    build_capture,
    build_file,
    build_model,
    build_multipart_model,
    build_print_job,
    build_printer,
    build_provenance_source,
)
from tests.factories.migration_rows import orm_writable

KEYS = {
    "external_library_checkpoints": ["library_id"],
    "multipart_models": ["slug"],
    "part_options": ["file_id", "model_id"],
    "restore_markers": ["backup_id", "operation_nonce"],
}


class TestRedundantIndexes:
    @pytest.mark.parametrize(
        "postgres", [False, pytest.param(True, marks=pytest.mark.postgres)]
    )
    def test_unique_lookup_keys_survive_index_upgrade(self, tmp_path, postgres):
        url = (
            fresh_postgres_database("lookup_keys")
            if postgres
            else f"sqlite:///{tmp_path / 'vault.db'}"
        )
        run_migrations(url)
        config = _alembic_config(url)
        engine = create_engine(url)
        try:
            for revision in ("fresh", "1abdc2e1a5b7", "f495a54a8a1a"):
                if revision == "1abdc2e1a5b7":
                    command.downgrade(config, revision)
                    with orm_writable(engine), Session(engine) as session:
                        build_multipart_model(session, "Assembly")
                        source = build_provenance_source(session, build_model(session))
                        for i in range(3):
                            build_capture(session, source, snapshot={"version": i})
                elif revision != "fresh":
                    command.upgrade(config, revision)
                    with Session(engine) as session:
                        assert (
                            session.exec(select(MultipartModel.name)).one()
                            == "Assembly"
                        )
                        assert session.exec(
                            select(ProvenanceCapture.snapshot_json).order_by(
                                col(ProvenanceCapture.id)
                            )
                        ).all() == [
                            '{"version": 0}',
                            '{"version": 1}',
                            '{"version": 2}',
                        ]
                schema = inspect(engine)
                lookup = {
                    i["name"]: i["column_names"]
                    for i in schema.get_indexes("provenance_captures")
                }
                if revision != "1abdc2e1a5b7":
                    assert lookup["ix_provenance_capture_source_time"] == [
                        "provenance_source_id",
                        "captured_at",
                    ]
                else:
                    assert "ix_provenance_capture_source_time" not in lookup
                for table, keys in KEYS.items():
                    indexes = {index["name"] for index in schema.get_indexes(table)}
                    unique = [
                        c["column_names"] for c in schema.get_unique_constraints(table)
                    ]
                    for key in keys:
                        assert [key] in unique
                        assert (f"ix_{table}_{key}" in indexes) == (
                            revision == "1abdc2e1a5b7"
                        )
        finally:
            engine.dispose()


class TestPrintHistoryIndexes:
    @pytest.mark.parametrize(
        "postgres", [False, pytest.param(True, marks=pytest.mark.postgres)]
    )
    def test_upgrades_populated_fleet_history(self, tmp_path, postgres):
        url = (
            fresh_postgres_database("history_upgrade")
            if postgres
            else f"sqlite:///{tmp_path / 'history.db'}"
        )
        run_migrations(url)
        engine = create_engine(url)
        config = _alembic_config(url)
        ordered = {
            "ix_print_jobs_model_history": ["model_id", "created_at"],
            "ix_print_jobs_printer_history": ["printer_id", "created_at"],
            "ix_print_jobs_fleet_history": ["finished_at", "created_at", "id"],
            "ix_print_jobs_active_queue": ["deleted_at", "printer_id"],
            "ix_print_jobs_printer_finished": [
                "printer_id",
                "finished_at",
                "created_at",
                "id",
            ],
            "ix_print_jobs_deleted_history": ["deleted_at"],
        }
        try:
            for stage in ("fresh", "previous", "upgraded"):
                if stage == "previous":
                    command.downgrade(config, "f495a54a8a1a")
                    with (
                        orm_writable(engine, seed_printers=True),
                        Session(engine) as session,
                    ):
                        model = build_model(session)
                        file = build_file(session, model)
                        printer = build_printer(session)
                        for state in (
                            PrintJobState.QUEUED,
                            PrintJobState.COMPLETED,
                            PrintJobState.FAILED,
                        ):
                            build_print_job(session, file, printer=printer, state=state)
                if stage == "upgraded":
                    command.upgrade(config, "head")
                    with Session(engine) as session:
                        assert session.exec(
                            select(PrintJob.state).order_by(col(PrintJob.id))
                        ).all() == [
                            PrintJobState.QUEUED,
                            PrintJobState.COMPLETED,
                            PrintJobState.FAILED,
                        ]
                installed = {
                    i["name"]: i for i in inspect(engine).get_indexes("print_jobs")
                }
                if stage == "previous":
                    assert ordered.keys().isdisjoint(installed)
                    assert {
                        "ix_print_jobs_model_id",
                        "ix_print_jobs_printer_id",
                        "ix_print_jobs_deleted_at",
                    } <= installed.keys()
                else:
                    for name, columns in ordered.items():
                        assert installed[name]["column_names"] == columns
                    for name in (
                        "ix_print_jobs_fleet_history",
                        "ix_print_jobs_printer_finished",
                        "ix_print_jobs_deleted_history",
                        "ix_print_jobs_active_queue",
                    ):
                        assert (
                            installed[name]["dialect_options"].get(
                                engine.name + "_where"
                            )
                            is not None
                        )
        finally:
            engine.dispose()
