"""Upgrading a populated library into Design Versions loses nothing and invents nothing.

Every Model with Artifacts becomes one migrated v1 holding all of them: a
single-source Model, a multi-source one, a G-code-only one and one in the
trash alike. Ancestry is never reconstructed from upload order or filenames,
so v1 has no parents. Recommendations, print history and share links keep
pointing at the same rows, and the database stays consistent on the way
back down.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import create_engine

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.url import normalize_database_url
from tests.containers import fresh_postgres_database
from tests.factories.migration_rows import seed_schema_row

PREVIOUS = "b261c83808ab"
REVISION = "6095e19284ad"

# (model id, label) for each shape a library can be in before the upgrade.
SINGLE, MULTI, GCODE_ONLY, TRASHED, EMPTY = 1, 2, 3, 4, 5


def _seed(connection) -> None:
    for model_id, trashed in (
        (SINGLE, False),
        (MULTI, False),
        (GCODE_ONLY, False),
        (TRASHED, True),
        (EMPTY, False),
    ):
        seed_schema_row(
            connection,
            "models",
            id=model_id,
            name=f"Model {model_id}",
            slug=f"model-{model_id}",
            hash=f"{model_id}" * 64,
            deleted_at=datetime(2026, 1, 2) if trashed else None,
        )
    files = (
        # id, model, type, filename, recommended
        (1, SINGLE, "STL", "single.stl", False),
        (2, SINGLE, "GCODE", "single.gcode", True),
        (3, MULTI, "STL", "body.stl", False),
        (4, MULTI, "STL", "lid.stl", False),
        (5, MULTI, "GCODE", "body.gcode", False),
        (6, MULTI, "GCODE", "lid.gcode", True),
        (7, GCODE_ONLY, "GCODE", "found.gcode", True),
        (8, TRASHED, "STL", "gone.stl", False),
    )
    for file_id, model_id, kind, filename, recommended in files:
        seed_schema_row(
            connection,
            "files",
            id=file_id,
            model_id=model_id,
            file_type=kind,
            original_filename=filename,
            sha256=f"{file_id:064d}",
            version=file_id,
            path=f"blobs/{filename}",
            is_recommended=recommended,
            uploaded_at=datetime(2026, 1, file_id),
        )
    seed_schema_row(
        connection,
        "share_links",
        id=1,
        model_id=MULTI,
        token_hash="t" * 64,
        expires_at=datetime(2030, 1, 1),
    )
    seed_schema_row(
        connection,
        "share_links",
        id=2,
        model_id=EMPTY,
        token_hash="u" * 64,
        expires_at=datetime(2030, 1, 1),
    )


@pytest.fixture(
    params=[
        pytest.param("sqlite", id="sqlite"),
        pytest.param("postgresql", id="postgres", marks=pytest.mark.postgres),
    ]
)
def populated_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    url = (
        fresh_postgres_database("design_versions_upgrade")
        if request.param == "postgresql"
        else f"sqlite:///{tmp_path / 'design-versions.sqlite'}"
    )
    if request.param == "postgresql":
        run_migrations(url)
        command.downgrade(_alembic_config(url), PREVIOUS)
    else:
        command.upgrade(_alembic_config(url), PREVIOUS)
    engine = create_engine(normalize_database_url(url))
    try:
        with engine.begin() as connection:
            _seed(connection)
    finally:
        engine.dispose()
    return url


def _scalar(connection, sql: str, **params):
    return connection.execute(text(sql), params).scalar_one()


class TestDesignVersionsMigration:
    def test_each_model_with_artifacts_becomes_one_migrated_version(
        self, populated_url: str
    ) -> None:
        command.upgrade(_alembic_config(populated_url), REVISION)
        engine = create_engine(normalize_database_url(populated_url))
        try:
            with engine.connect() as connection:
                versions = connection.execute(
                    text(
                        "SELECT model_id, number, origin FROM design_versions "
                        "ORDER BY model_id"
                    )
                ).all()
                assert [tuple(row) for row in versions] == [
                    (SINGLE, 1, "migrated"),
                    (MULTI, 1, "migrated"),
                    (GCODE_ONLY, 1, "migrated"),
                    (TRASHED, 1, "migrated"),
                ]
                assert (
                    _scalar(connection, "SELECT count(*) FROM design_version_parents")
                    == 0
                )
                # Every Artifact joined its own Model's v1, trashed ones too.
                assert (
                    _scalar(
                        connection,
                        "SELECT count(*) FROM files f JOIN design_versions v "
                        "ON v.id = f.design_version_id AND v.model_id = f.model_id",
                    )
                    == 8
                )
                active = dict(
                    connection.execute(
                        text("SELECT id, active_design_version_id FROM models")
                    ).all()
                )
                assert active[EMPTY] is None
                assert all(active[m] is not None for m in (SINGLE, MULTI, GCODE_ONLY))
                next_numbers = dict(
                    connection.execute(
                        text("SELECT id, next_design_version_number FROM models")
                    ).all()
                )
                assert next_numbers[SINGLE] == 2 and next_numbers[EMPTY] == 1
                # Recommendations are untouched and still one per version.
                assert connection.execute(
                    text("SELECT id FROM files WHERE is_recommended ORDER BY id")
                ).scalars().all() == [2, 6, 7]
                # Each Model's creation key resolves to it.
                owners = connection.execute(
                    text(
                        "SELECT sha256, model_id, design_version_id "
                        "FROM design_source_hashes ORDER BY model_id"
                    )
                ).all()
                assert [row.model_id for row in owners] == [1, 2, 3, 4, 5]
                assert owners[EMPTY - 1].design_version_id is None
                # A link shows what it showed: its Model's single version.
                links = dict(
                    connection.execute(
                        text("SELECT id, design_version_id FROM share_links")
                    ).all()
                )
                assert links[1] == active[MULTI] and links[2] is None
        finally:
            engine.dispose()

    def test_the_schema_refuses_a_second_recommendation_in_one_version(
        self, populated_url: str
    ) -> None:
        command.upgrade(_alembic_config(populated_url), REVISION)
        engine = create_engine(normalize_database_url(populated_url))
        try:
            with pytest.raises(IntegrityError):
                with engine.begin() as connection:
                    connection.execute(
                        text("UPDATE files SET is_recommended = true WHERE id = 5")
                    )
        finally:
            engine.dispose()

    def test_round_trip_keeps_one_recommendation_per_model(
        self, populated_url: str
    ) -> None:
        config = _alembic_config(populated_url)
        command.upgrade(config, REVISION)
        engine = create_engine(normalize_database_url(populated_url))
        try:
            with engine.begin() as connection:
                # A second version with its own recommended G-code, the state
                # the older schema cannot hold.
                connection.execute(
                    text(
                        "INSERT INTO design_versions "
                        "(model_id, number, origin, created_at) "
                        "VALUES (:m, 2, 'created', CURRENT_TIMESTAMP)"
                    ),
                    {"m": SINGLE},
                )
                v2 = _scalar(
                    connection,
                    "SELECT id FROM design_versions WHERE model_id = :m AND number = 2",
                    m=SINGLE,
                )
                seed_schema_row(
                    connection,
                    "files",
                    id=9,
                    model_id=SINGLE,
                    design_version_id=v2,
                    file_type="GCODE",
                    original_filename="v2.gcode",
                    sha256=f"{9:064d}",
                    version=9,
                    path="blobs/v2.gcode",
                    is_recommended=True,
                )
            command.downgrade(config, PREVIOUS)
            with engine.connect() as connection:
                # The active version's recommendation survives the way down.
                assert connection.execute(
                    text("SELECT id FROM files WHERE is_recommended ORDER BY id")
                ).scalars().all() == [2, 6, 7]
                assert _scalar(connection, "SELECT count(*) FROM files") == 9
            command.upgrade(config, REVISION)
            with engine.connect() as connection:
                assert (
                    _scalar(
                        connection,
                        "SELECT count(*) FROM files WHERE design_version_id IS NULL",
                    )
                    == 0
                )
        finally:
            engine.dispose()
