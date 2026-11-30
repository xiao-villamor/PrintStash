"""Keep source observation markers out of the browse revision."""

from sqlalchemy import DDL, Connection, event, inspect, text
from sqlalchemy.engine.mock import MockConnection
from sqlmodel import SQLModel

from app.db import library_browse_v2

SOURCE_MARKERS = ("source_mtime", "source_etag", "source_version_id")
WATCHED_FIELDS = tuple(
    field
    for field in library_browse_v2.WATCHED_FIELDS["files"]
    if field not in SOURCE_MARKERS
)
MARKER = "ps_browse_files_update_v4"
PG_MARKER = "ps_browse_v4"


def _replace_update_trigger(
    connection: Connection | MockConnection, *, legacy: bool
) -> None:
    fields = library_browse_v2.WATCHED_FIELDS["files"] if legacy else WATCHED_FIELDS
    dialect = connection.dialect.name
    if dialect == "sqlite":
        previous = MARKER if legacy else "ps_browse_files_update_v2"
        name = "ps_browse_files_update_v2" if legacy else MARKER
        changed = " OR ".join(f"NEW.{field} IS NOT OLD.{field}" for field in fields)
        connection.execute(DDL(f"DROP TRIGGER IF EXISTS {previous}"))
        connection.execute(
            DDL(
                f"CREATE TRIGGER IF NOT EXISTS {name} AFTER UPDATE ON files WHEN {changed} BEGIN "
                "INSERT INTO library_revision (id,epoch,revision) VALUES (1,lower(hex(randomblob(16))),1) "
                "ON CONFLICT (id) DO UPDATE SET revision=revision+1; END"
            )
        )
    elif dialect == "postgresql":
        previous = PG_MARKER if legacy else "ps_browse_v2"
        name = "ps_browse_v2" if legacy else PG_MARKER
        changed = " OR ".join(
            f"NEW.{field} IS DISTINCT FROM OLD.{field}" for field in fields
        )
        connection.execute(DDL(f"DROP TRIGGER IF EXISTS {previous} ON files"))
        connection.execute(DDL(f"DROP TRIGGER IF EXISTS {name} ON files"))
        connection.execute(
            DDL(
                f"CREATE TRIGGER {name} AFTER UPDATE ON files FOR EACH ROW "
                f"WHEN ({changed}) EXECUTE FUNCTION ps_browse_files_v2()"
            )
        )
    else:
        raise ValueError("library_contract_dialect_unsupported")


def install(connection: Connection | MockConnection) -> None:
    # A new hash, size, or catalog field still invalidates browsing. A source
    # marker can move even when the scan verifies that the bytes are identical.
    _replace_update_trigger(connection, legacy=False)


def uninstall(connection: Connection | MockConnection) -> None:
    _replace_update_trigger(connection, legacy=True)


def installed(connection: Connection) -> bool:
    if connection.dialect.name == "sqlite":
        statement = "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name=:name"
        name = MARKER
    elif connection.dialect.name == "postgresql":
        statement = "SELECT 1 FROM pg_trigger WHERE tgname=:name AND tgrelid=to_regclass('files')"
        name = PG_MARKER
    else:
        raise ValueError("library_contract_dialect_unsupported")
    return connection.execute(text(statement), {"name": name}).first() is not None


def _fresh_contract(metadata, connection: Connection, **_kwargs) -> None:
    if (
        isinstance(connection, Connection)
        and "library_revision" in inspect(connection).get_table_names()
    ):
        install(connection)


event.listen(SQLModel.metadata, "after_create", _fresh_contract)
