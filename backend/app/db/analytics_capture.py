"""Capture print-job fact changes in the source transaction, including bulk SQL."""

from sqlalchemy import DDL, Connection, event, inspect
from sqlalchemy.engine.mock import MockConnection
from sqlmodel import SQLModel

from app.db import (
    analytics_failure_capture_v1,
    analytics_metadata_capture_v1,
    analytics_review_capture_v1,
    analytics_statistics_capture_v2,
)

_NAME = "ps_analytics_print_job_v1"
_ACTIONS = (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD"))
_FIELDS = (
    "printer_id",
    "file_id",
    "model_id",
    "state",
    "filament_g_effective",
    "cost",
    "finished_at",
    "started_at",
    "created_at",
    "deleted_at",
    "dedupe_absorbed_at",
)


_DEPENDENCIES = {
    "files": (("deleted_at",), "print_jobs", "print_jobs.file_id = NEW.id"),
    "models": (
        ("deleted_at", "collection_id"),
        "print_jobs",
        "print_jobs.model_id = NEW.id",
    ),
    "collections": (
        ("deleted_at",),
        "print_jobs JOIN models ON models.id = print_jobs.model_id",
        "models.collection_id = NEW.id",
    ),
    "printers": (
        ("deleted_at", "name"),
        "print_jobs",
        "print_jobs.printer_id = NEW.id",
    ),
}


def _install_dependencies(connection: Connection | MockConnection) -> None:
    postgres = connection.dialect.name == "postgresql"
    distinct = "IS DISTINCT FROM" if postgres else "IS NOT"
    for table, (fields, source, condition) in _DEPENDENCIES.items():
        name = f"ps_analytics_{table}_v1"
        changed = " OR ".join(f"NEW.{field} {distinct} OLD.{field}" for field in fields)
        capture = (
            "INSERT INTO analytics_changes (fact_kind, subject_id, revision, applied_revision) "
            f"SELECT 'print_job', print_jobs.id, 1, 0 FROM {source} WHERE {condition} "
            "ORDER BY print_jobs.id ON CONFLICT (fact_kind, subject_id) "
            "DO UPDATE SET revision = analytics_changes.revision + 1"
        )
        if postgres:
            connection.execute(
                DDL(
                    f"CREATE OR REPLACE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql "
                    f"AS $$ BEGIN {capture}; RETURN NULL; END; $$"
                )
            )
            connection.execute(DDL(f"DROP TRIGGER IF EXISTS {name} ON {table}"))
            connection.execute(
                DDL(
                    f"CREATE TRIGGER {name} AFTER UPDATE ON {table} FOR EACH ROW "
                    f"WHEN ({changed}) EXECUTE FUNCTION {name}()"
                )
            )
        else:
            connection.execute(
                DDL(
                    f"CREATE TRIGGER IF NOT EXISTS {name} AFTER UPDATE ON {table} "
                    f"FOR EACH ROW WHEN ({changed}) BEGIN {capture}; END"
                )
            )


def _upsert(row: str) -> str:
    return (
        "INSERT INTO analytics_changes (fact_kind, subject_id, revision, applied_revision) "
        f"VALUES ('print_job', {row}.id, 1, 0) "
        "ON CONFLICT (fact_kind, subject_id) "
        "DO UPDATE SET revision = analytics_changes.revision + 1"
    )


def install(connection: Connection | MockConnection) -> None:
    if connection.dialect.name == "sqlite":
        changed = " OR ".join(f"NEW.{field} IS NOT OLD.{field}" for field in _FIELDS)
        for action, row in _ACTIONS:
            condition = f"WHEN ({changed}) " if action == "UPDATE" else ""
            connection.execute(
                DDL(
                    f"CREATE TRIGGER IF NOT EXISTS {_NAME}_{action.lower()} "
                    f"AFTER {action} ON print_jobs FOR EACH ROW {condition}"
                    f"BEGIN {_upsert(row)}; END"
                )
            )
    elif connection.dialect.name == "postgresql":
        changed = " OR ".join(
            f"NEW.{field} IS DISTINCT FROM OLD.{field}" for field in _FIELDS
        )
        connection.execute(
            DDL(f"""
                CREATE OR REPLACE FUNCTION {_NAME}() RETURNS trigger
                LANGUAGE plpgsql AS $$
                BEGIN
                    IF TG_OP = 'DELETE' THEN
                        {_upsert("OLD")};
                    ELSIF TG_OP = 'INSERT' THEN
                        {_upsert("NEW")};
                    ELSIF {changed} THEN
                        {_upsert("NEW")};
                    END IF;
                    RETURN NULL;
                END;
                $$
            """)
        )
        connection.execute(DDL(f"DROP TRIGGER IF EXISTS {_NAME} ON print_jobs"))
        connection.execute(
            DDL(
                f"CREATE TRIGGER {_NAME} AFTER INSERT OR UPDATE OR DELETE ON print_jobs "
                f"FOR EACH ROW EXECUTE FUNCTION {_NAME}()"
            )
        )
    else:
        raise ValueError("Unsupported analytics capture dialect")
    _install_dependencies(connection)


def uninstall(connection: Connection | MockConnection) -> None:
    if connection.dialect.name == "sqlite":
        for action, _ in _ACTIONS:
            connection.execute(DDL(f"DROP TRIGGER IF EXISTS {_NAME}_{action.lower()}"))
    elif connection.dialect.name == "postgresql":
        connection.execute(DDL(f"DROP TRIGGER IF EXISTS {_NAME} ON print_jobs"))
        connection.execute(DDL(f"DROP FUNCTION IF EXISTS {_NAME}()"))
    else:
        raise ValueError("Unsupported analytics capture dialect")
    for table in _DEPENDENCIES:
        name = f"ps_analytics_{table}_v1"
        if connection.dialect.name == "postgresql":
            connection.execute(DDL(f"DROP TRIGGER IF EXISTS {name} ON {table}"))
            connection.execute(DDL(f"DROP FUNCTION IF EXISTS {name}()"))
        else:
            connection.execute(DDL(f"DROP TRIGGER IF EXISTS {name}"))


def _fresh_schema(metadata, connection: Connection, **_kwargs) -> None:
    if not isinstance(connection, Connection):
        return
    tables = set(inspect(connection).get_table_names())
    if {"analytics_changes", *analytics_statistics_capture_v2.SOURCE_TABLES} <= tables:
        analytics_statistics_capture_v2.uninstall(connection)
        analytics_statistics_capture_v2.install(connection)
        if "print_failures" in tables:
            analytics_failure_capture_v1.uninstall(connection)
            analytics_failure_capture_v1.install(connection)
        if "print_reviews" in tables:
            analytics_review_capture_v1.uninstall(connection)
            analytics_review_capture_v1.install(connection)
    elif {
        "print_jobs",
        "analytics_changes",
        *_DEPENDENCIES,
    } <= tables:
        install(connection)
        if "metadata" in tables:
            analytics_metadata_capture_v1.install(connection)


event.listen(SQLModel.metadata, "after_create", _fresh_schema)
