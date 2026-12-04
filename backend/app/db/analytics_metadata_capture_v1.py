"""Transactional capture of slicer material corrections for analytics."""

from sqlalchemy import DDL, Connection
from sqlalchemy.engine.mock import MockConnection

_NAME = "ps_analytics_metadata_v1"
_ACTIONS = (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD"))


def _capture(row: str) -> str:
    return (
        "INSERT INTO analytics_changes (fact_kind, subject_id, revision, applied_revision) "
        f"SELECT 'print_job', id, 1, 0 FROM print_jobs WHERE file_id = {row}.file_id "
        "ORDER BY id ON CONFLICT (fact_kind, subject_id) "
        "DO UPDATE SET revision = analytics_changes.revision + 1"
    )


def install(connection: Connection | MockConnection) -> None:
    if connection.dialect.name == "postgresql":
        connection.execute(
            DDL(f"""
            CREATE OR REPLACE FUNCTION {_NAME}() RETURNS trigger LANGUAGE plpgsql
            AS $$ BEGIN
                IF TG_OP = 'INSERT' THEN
                    {_capture("NEW")};
                ELSIF TG_OP = 'DELETE' THEN
                    {_capture("OLD")};
                ELSIF NEW.material_type IS DISTINCT FROM OLD.material_type THEN
                    {_capture("NEW")};
                END IF;
                RETURN NULL;
            END; $$
        """)
        )
        connection.execute(DDL(f"DROP TRIGGER IF EXISTS {_NAME} ON metadata"))
        connection.execute(
            DDL(f"""
            CREATE TRIGGER {_NAME} AFTER INSERT OR UPDATE OR DELETE
            ON metadata FOR EACH ROW EXECUTE FUNCTION {_NAME}()
        """)
        )
    else:
        for action, row in _ACTIONS:
            moved = "NEW.file_id IS NOT OLD.file_id"
            when = (
                f"WHEN ({moved} OR NEW.material_type IS NOT OLD.material_type)"
                if action == "UPDATE"
                else ""
            )
            previous = ""
            if action == "UPDATE":
                previous = (
                    _capture("OLD").replace(
                        "WHERE file_id = OLD.file_id",
                        f"WHERE file_id = OLD.file_id AND ({moved})",
                    )
                    + ";"
                )

            connection.execute(
                DDL(f"""
                CREATE TRIGGER IF NOT EXISTS {_NAME}_{action.lower()} AFTER {action}
                ON metadata FOR EACH ROW {when} BEGIN {previous} {_capture(row)}; END
            """)
            )


def uninstall(connection: Connection | MockConnection) -> None:
    if connection.dialect.name == "postgresql":
        connection.execute(DDL(f"DROP TRIGGER IF EXISTS {_NAME} ON metadata"))
        connection.execute(DDL(f"DROP FUNCTION IF EXISTS {_NAME}()"))
    else:
        for action, _ in _ACTIONS:
            connection.execute(DDL(f"DROP TRIGGER IF EXISTS {_NAME}_{action.lower()}"))
