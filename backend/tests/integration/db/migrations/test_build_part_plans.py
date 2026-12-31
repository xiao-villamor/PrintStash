"""A build queued before plans were saved keeps its history and has no plan."""

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from app.db.migrate import _alembic_config

BEFORE = "4f9503ec83d7"
AFTER = "b47bfdafccb6"
NOW = "2026-01-01 00:00:00"
OLD_BUILD = (
    "INSERT INTO multipart_builds"
    " (id, composition_name, name, object_quantity, version, created_at, updated_at)"
    f" VALUES (1, 'Table', 'Kitchen table', 1, 3, '{NOW}', '{NOW}')"
)
OLD_PART = (
    "INSERT INTO multipart_build_parts"
    " (id, build_id, name, sort_order, quantity, required_units, choices_json,"
    " revision_id, created_at, updated_at)"
    f" VALUES (1, 1, 'Leg', 0, 6, 6, '[]', 9, '{NOW}', '{NOW}')"
)
PLAN = (
    "INSERT INTO multipart_build_part_plans"
    " (part_id, units_per_job, job_count, remaining_units, revision_id,"
    " routing_strategy, created_at, updated_at)"
    f" VALUES (1, 4, 2, 6, 9, :strategy, '{NOW}', '{NOW}')"
)


@pytest.fixture
def config(tmp_path):
    return _alembic_config(f"sqlite:///{tmp_path / 'builds.sqlite'}")


@pytest.fixture
def upgraded(config):
    """A database that held an unplanned build before the upgrade."""
    command.upgrade(config, BEFORE)
    engine = create_engine(config.get_main_option("sqlalchemy.url"))
    with engine.begin() as connection:
        connection.execute(text(OLD_BUILD))
        connection.execute(text(OLD_PART))
    command.upgrade(config, AFTER)
    yield engine
    engine.dispose()


class TestUpgrade:
    def test_an_older_build_keeps_its_part(self, upgraded):
        with upgraded.connect() as connection:
            part = connection.execute(
                text(
                    "SELECT name, required_units, revision_id FROM multipart_build_parts"
                )
            ).one()

        assert part == ("Leg", 6, 9)

    def test_an_older_build_starts_without_a_plan(self, upgraded):
        with upgraded.connect() as connection:
            plans = connection.execute(
                text("SELECT count(*) FROM multipart_build_part_plans")
            ).scalar_one()

        assert plans == 0

    def test_an_older_build_can_be_planned(self, upgraded):
        with upgraded.begin() as connection:
            connection.execute(text(PLAN), {"strategy": "manual"})
            plan = connection.execute(
                text("SELECT units_per_job, job_count FROM multipart_build_part_plans")
            ).one()

        assert plan == (4, 2)

    def test_refuses_a_strategy_the_application_does_not_know(self, upgraded):
        with pytest.raises(IntegrityError), upgraded.begin() as connection:
            connection.execute(text(PLAN), {"strategy": "guess"})


class TestDowngrade:
    def test_removes_only_the_plans(self, config, upgraded):
        command.downgrade(config, BEFORE)

        tables = inspect(upgraded).get_table_names()
        assert "multipart_build_part_plans" not in tables
        assert "multipart_build_parts" in tables
