"""Frozen printer settings edit trigger including native LAN connection fields."""

from sqlalchemy import DDL, Connection, MetaData, event, inspect
from sqlalchemy.engine.mock import MockConnection
from sqlmodel import SQLModel

from app.db import printer_edit_contracts_v1

EDIT_FIELDS = (
    *printer_edit_contracts_v1.EDIT_FIELDS,
    "creality_url",
    "duet_url",
    "duet_password",
    "raise3d_url",
    "raise3d_password",
    "ultimaker_url",
    "flashforge_url",
    "flashforge_serial",
    "flashforge_check_code",
)


def install(connection: Connection | MockConnection) -> None:
    dialect = connection.dialect.name
    if dialect not in {"sqlite", "postgresql"}:
        raise ValueError("printer_edit_contract_dialect_unsupported")
    operator = "IS DISTINCT FROM" if dialect == "postgresql" else "IS NOT"
    changed = " OR ".join(
        f'NEW."{field}" {operator} OLD."{field}"' for field in EDIT_FIELDS
    )
    if dialect == "postgresql":
        connection.execute(
            DDL(f"""
            CREATE OR REPLACE FUNCTION ps_printer_edit_v2() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN
                IF NEW.edit_version = OLD.edit_version AND ({changed}) THEN
                    NEW.edit_version := OLD.edit_version + 1;
                END IF;
                RETURN NEW;
            END $$
        """)
        )
        connection.execute(DDL("DROP TRIGGER IF EXISTS ps_printer_edit_v2 ON printers"))
        connection.execute(
            DDL("""
            CREATE TRIGGER ps_printer_edit_v2 BEFORE UPDATE ON printers
            FOR EACH ROW EXECUTE FUNCTION ps_printer_edit_v2()
        """)
        )
    else:
        connection.execute(
            DDL(f"""
            CREATE TRIGGER IF NOT EXISTS ps_printer_edit_v2 AFTER UPDATE ON printers
            WHEN NEW.edit_version = OLD.edit_version AND ({changed})
            BEGIN
                UPDATE printers SET edit_version = edit_version + 1 WHERE id = NEW.id;
            END
        """)
        )


def uninstall(connection: Connection | MockConnection) -> None:
    dialect = connection.dialect.name
    if dialect == "postgresql":
        connection.execute(DDL("DROP TRIGGER IF EXISTS ps_printer_edit_v2 ON printers"))
        connection.execute(DDL("DROP FUNCTION IF EXISTS ps_printer_edit_v2()"))
    elif dialect == "sqlite":
        connection.execute(DDL("DROP TRIGGER IF EXISTS ps_printer_edit_v2"))
    else:
        raise ValueError("printer_edit_contract_dialect_unsupported")


def _fresh_contract(
    metadata: MetaData, connection: Connection, **_kwargs: object
) -> None:
    if (
        isinstance(connection, Connection)
        and "printers" in inspect(connection).get_table_names()
    ):
        install(connection)


event.remove(
    SQLModel.metadata, "after_create", printer_edit_contracts_v1._fresh_contract
)
event.listen(SQLModel.metadata, "after_create", _fresh_contract)
