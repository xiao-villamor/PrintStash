"""Existing unique lookup keys and their rows survive the secondary-index upgrade."""

import pytest
from sqlalchemy import inspect
from sqlmodel import Session, create_engine, select

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import MultipartModel, ProvenanceCapture
from tests.containers import fresh_postgres_database
from tests.factories import (
    build_capture,
    build_model,
    build_multipart_model,
    build_provenance_source,
)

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
                    with Session(engine) as session:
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
                                ProvenanceCapture.id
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
