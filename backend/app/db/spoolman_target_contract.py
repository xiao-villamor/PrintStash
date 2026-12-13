"""Advance inventory identity on a material Spoolman connection change."""

from sqlalchemy import DDL, Connection, event, inspect
from sqlalchemy.engine.mock import MockConnection

from app.db.models.base import SQLModel

_NAME = "ps_spoolman_target_v1"


def install(connection: Connection | MockConnection) -> None:
    if connection.dialect.name == "postgresql":
        connection.execute(
            DDL(f"""
                CREATE OR REPLACE FUNCTION {_NAME}() RETURNS trigger
                LANGUAGE plpgsql AS $$ BEGIN
                    IF NEW.spoolman_base_url IS DISTINCT FROM OLD.spoolman_base_url
                       OR NEW.spoolman_api_key IS DISTINCT FROM OLD.spoolman_api_key THEN
                        NEW.spoolman_target_version := OLD.spoolman_target_version + 1;
                    END IF;
                    RETURN NEW;
                END $$
            """)
        )
        connection.execute(DDL(f"DROP TRIGGER IF EXISTS {_NAME} ON system_config"))
        connection.execute(
            DDL(f"""
                CREATE TRIGGER {_NAME} BEFORE UPDATE ON system_config
                FOR EACH ROW EXECUTE FUNCTION {_NAME}()
            """)
        )
    elif connection.dialect.name == "sqlite":
        connection.execute(
            DDL(f"""
                CREATE TRIGGER IF NOT EXISTS {_NAME} AFTER UPDATE OF spoolman_base_url, spoolman_api_key ON system_config
                WHEN NEW.spoolman_base_url IS NOT OLD.spoolman_base_url
                    OR NEW.spoolman_api_key IS NOT OLD.spoolman_api_key
                BEGIN
                    UPDATE system_config SET spoolman_target_version = OLD.spoolman_target_version + 1 WHERE id = NEW.id;
                END
            """)
        )
    else:
        raise ValueError("spoolman_target_contract_dialect_unsupported")


def uninstall(connection: Connection | MockConnection) -> None:
    if connection.dialect.name == "postgresql":
        connection.execute(DDL(f"DROP TRIGGER IF EXISTS {_NAME} ON system_config"))
        connection.execute(DDL(f"DROP FUNCTION IF EXISTS {_NAME}()"))
    elif connection.dialect.name == "sqlite":
        connection.execute(DDL(f"DROP TRIGGER IF EXISTS {_NAME}"))
    else:
        raise ValueError("spoolman_target_contract_dialect_unsupported")


@event.listens_for(SQLModel.metadata, "after_create")
def _fresh_contract(_metadata, connection: Connection, **_kwargs) -> None:
    if not isinstance(connection, Connection):
        return
    inspector = inspect(connection)
    if inspector.has_table("system_config") and "spoolman_target_version" in {
        column["name"] for column in inspector.get_columns("system_config")
    }:
        install(connection)
