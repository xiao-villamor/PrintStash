"""Immutable Collection edit triggers for fresh and upgraded databases.

A rename or move rewrites the ``path`` of every Collection below it. Nothing a
person edits there has changed, so ``path`` and ``slug`` never advance the
version, and neither does moving a Collection to Trash. Revise this contract in
a new module when its field set changes.
"""

from sqlalchemy import DDL, Connection, event, inspect
from sqlalchemy.engine.mock import MockConnection
from sqlmodel import SQLModel

_NAME = "ps_collections_edit_v1"
_TAGS = "ps_collection_tags_edit_{action}_v1"
_TAG_OWNERS = {
    "insert": "NEW.collection_id",
    "update": "NEW.collection_id, OLD.collection_id",
    "delete": "OLD.collection_id",
}


def _changed(dialect: str) -> str:
    """The comparison of each editable field. PostgreSQL cannot compare JSON."""
    if dialect == "postgresql":
        fields = ("name", "parent_id", "readme", "cover_selection::text")
        operator = "IS DISTINCT FROM"
    elif dialect == "sqlite":
        fields = ("name", "parent_id", "readme", "cover_selection")
        operator = "IS NOT"
    else:
        raise ValueError("collection_edit_contract_dialect_unsupported")
    return " OR ".join(f"NEW.{field} {operator} OLD.{field}" for field in fields)


def install(connection: Connection | MockConnection) -> None:
    dialect = connection.dialect.name
    changed = _changed(dialect)
    if dialect == "postgresql":
        connection.execute(
            DDL(f"""
            CREATE OR REPLACE FUNCTION {_NAME}() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN
                IF NEW.edit_version = OLD.edit_version AND ({changed}) THEN
                    NEW.edit_version := OLD.edit_version + 1;
                END IF;
                RETURN NEW;
            END $$
        """)
        )
        connection.execute(DDL(f"DROP TRIGGER IF EXISTS {_NAME} ON collections"))
        connection.execute(
            DDL(
                f"CREATE TRIGGER {_NAME} BEFORE UPDATE ON collections FOR EACH ROW EXECUTE FUNCTION {_NAME}()"
            )
        )
    else:
        connection.execute(
            DDL(f"""
            CREATE TRIGGER IF NOT EXISTS {_NAME} AFTER UPDATE ON collections
            WHEN NEW.edit_version = OLD.edit_version AND ({changed})
            BEGIN
                UPDATE collections SET edit_version = edit_version + 1 WHERE id = NEW.id;
            END
        """)
        )
    for action, owners in _TAG_OWNERS.items():
        name = _TAGS.format(action=action)
        advance = f"UPDATE collections SET edit_version = edit_version + 1 WHERE id IN ({owners});"
        if dialect == "postgresql":
            connection.execute(
                DDL(
                    f"CREATE OR REPLACE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN {advance} RETURN NULL; END $$"
                )
            )
            connection.execute(DDL(f"DROP TRIGGER IF EXISTS {name} ON collection_tags"))
            connection.execute(
                DDL(
                    f"CREATE TRIGGER {name} AFTER {action} ON collection_tags FOR EACH ROW EXECUTE FUNCTION {name}()"
                )
            )
        else:
            connection.execute(
                DDL(
                    f"CREATE TRIGGER IF NOT EXISTS {name} AFTER {action} ON collection_tags BEGIN {advance} END"
                )
            )


def uninstall(connection: Connection | MockConnection) -> None:
    triggers = [(_NAME, "collections")]
    triggers += [
        (_TAGS.format(action=action), "collection_tags") for action in _TAG_OWNERS
    ]
    for name, table in triggers:
        if connection.dialect.name == "postgresql":
            connection.execute(DDL(f"DROP TRIGGER IF EXISTS {name} ON {table}"))
            connection.execute(DDL(f"DROP FUNCTION IF EXISTS {name}()"))
        else:
            connection.execute(DDL(f"DROP TRIGGER IF EXISTS {name}"))


def _fresh_contract(metadata, connection: Connection, **_kwargs) -> None:
    if isinstance(connection, Connection) and {
        "collections",
        "collection_tags",
    } <= set(inspect(connection).get_table_names()):
        install(connection)


event.listen(SQLModel.metadata, "after_create", _fresh_contract)
