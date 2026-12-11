"""The v0.17.1 upgrade preserves printer history and its SQLite projections."""

from alembic.config import Config
from sqlalchemy import create_engine, text

from alembic import command
from tests.factories.migration_rows import seed_schema_row
from tests.paths import ALEMBIC_DIR, ALEMBIC_INI

RELEASE_HEAD = "be5cd8cdd20b"
FEEDS_REVISION = "acddd669980c"


class TestAmsFeedAssignmentsMigration:
    def test_upgrade_preserves_v0171_history(self, tmp_path):
        url = f"sqlite:///{tmp_path / 'release.sqlite'}"
        config = Config(str(ALEMBIC_INI))
        config.set_main_option("script_location", str(ALEMBIC_DIR))
        config.set_main_option("sqlalchemy.url", url)
        command.upgrade(config, RELEASE_HEAD)
        engine = create_engine(url)
        with engine.begin() as connection:
            seed_schema_row(
                connection, "models", id=1, name="Legacy", slug="legacy", hash="a" * 64
            )
            seed_schema_row(
                connection,
                "files",
                id=1,
                model_id=1,
                file_type="GCODE",
                original_filename="legacy.gcode",
                path="legacy.gcode",
                sha256="b" * 64,
            )
            seed_schema_row(
                connection,
                "print_jobs",
                id=1,
                file_id=1,
                model_id=1,
                state="COMPLETED",
                provider_job_id="2147483647",
                remote_filename="legacy.gcode",
                priority="NORMAL",
                routing_strategy="MANUAL",
                compatibility_policy="SAFE",
                operator_gate_state="NOT_REQUIRED",
            )
            seed_schema_row(
                connection,
                "artifact_material_requirements",
                file_id=1,
                tool_index=0,
                material_type="PLA",
                color_hex="#FFFFFF",
            )
            existing_triggers = set(
                connection.execute(
                    text("SELECT name FROM sqlite_master WHERE type = 'trigger'")
                ).scalars()
            )
        command.upgrade(config, FEEDS_REVISION)
        with engine.begin() as connection:
            assert connection.execute(
                text("SELECT provider_job_id, hold_reason FROM print_jobs WHERE id = 1")
            ).one() == ("2147483647", None)
            assert (
                connection.execute(
                    text(
                        "SELECT material_type FROM artifact_material_requirements WHERE file_id = 1"
                    )
                ).scalar_one()
                == "PLA"
            )
            assert (
                set(
                    connection.execute(
                        text("SELECT name FROM sqlite_master WHERE type = 'trigger'")
                    ).scalars()
                )
                == existing_triggers
            )
        command.downgrade(config, RELEASE_HEAD)
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT provider_job_id FROM print_jobs WHERE id = 1")
                ).scalar_one()
                == "2147483647"
            )
