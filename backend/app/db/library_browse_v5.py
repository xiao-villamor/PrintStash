"""Derived mesh measurements advance their own revision, contract v5.

Library contract v1 advances ``revision`` on every ``metadata`` write. Measuring
a mesh writes its bounding box, volume and triangle count there, one row per
File, for hours after a large library is added. Every open library view then
reported a change and re-read its pages, and no continuation cursor lived long
enough to scroll.

A listing reads those columns in exactly two places: a card shows the bounding
box, which reaches a loaded card through the arrival read like a thumbnail does,
and the extent filters select by it. v5 replaces only the ``metadata`` UPDATE
trigger. A change to a measured column advances ``geometry_revision``, which a
view filtering by extent binds as well; any other column still advances
``revision``. Inserts and deletes keep their v1 triggers. Like v1, this module
is a historical contract: add a new version instead of changing installed DDL
after release.

The column lists are frozen. ``tests/repo`` fails when a column is added to
``metadata`` without being placed in one of them.
"""

from __future__ import annotations

from sqlalchemy import DDL, Connection, event, inspect, text
from sqlalchemy.engine.mock import MockConnection
from sqlmodel import SQLModel

# Imported for its after_create listener, which must run before this one's.
from app.db import library_contracts_v1  # noqa: F401

# Written only by mesh measurement and its withdrawal.
GEOMETRY_FIELDS = (
    "bbox_x_mm",
    "bbox_y_mm",
    "bbox_z_mm",
    "volume_mm3",
    "volume_state",
    "volume_method",
    "volume_unavailable_cause",
    "volume_not_calculated_cause",
    "triangle_count",
)
# Every other column, frozen at v5.
WATCHED_FIELDS = (
    "id",
    "file_id",
    "slicer_name",
    "slicer_version",
    "printer_model",
    "nozzle_diameter_mm",
    "layer_height_mm",
    "first_layer_height_mm",
    "infill_percent",
    "wall_loops",
    "top_shell_layers",
    "bottom_shell_layers",
    "support_material",
    "nozzle_temperature_c",
    "bed_temperature_c",
    "layer_count",
    "exposure_time_s",
    "resin_volume_ml",
    "estimated_time_s",
    "filament_weight_g",
    "filament_length_mm",
    "filament_cost",
    "material_type",
    "material_brand",
    "native_context_json",
    "created_at",
)

# One trigger (SQLite) and one function (PostgreSQL) only v5 creates.
MARKER = "ps_geometry_metadata_update_v5"
PG_MARKER = "ps_geometry_metadata_v5"

_SQLITE_BUMP = (
    "INSERT INTO library_revision (id,epoch,revision) VALUES (1,lower(hex(randomblob(16))),1) "
    "ON CONFLICT (id) DO UPDATE SET revision = revision + 1;"
)
_SQLITE_GEOMETRY_BUMP = (
    "INSERT INTO library_revision (id,epoch,geometry_revision) VALUES (1,lower(hex(randomblob(16))),1) "
    "ON CONFLICT (id) DO UPDATE SET geometry_revision = geometry_revision + 1;"
)
_PG_BUMP = (
    "INSERT INTO library_revision (id,epoch,revision) VALUES (1, md5(random()::text || clock_timestamp()::text), 1) "
    "ON CONFLICT (id) DO UPDATE SET revision = library_revision.revision + 1;"
)
_PG_GEOMETRY_BUMP = (
    "INSERT INTO library_revision (id,epoch,geometry_revision) VALUES (1, md5(random()::text || clock_timestamp()::text), 1) "
    "ON CONFLICT (id) DO UPDATE SET geometry_revision = library_revision.geometry_revision + 1;"
)


def _execute(connection: Connection | MockConnection, statement: str) -> None:
    connection.execute(DDL(statement))


def _dialect(connection: Connection | MockConnection) -> str:
    dialect = connection.dialect.name
    if dialect not in {"sqlite", "postgresql"}:
        raise ValueError("library_contract_dialect_unsupported")
    return dialect


def _changed(fields: tuple[str, ...], operator: str) -> str:
    return " OR ".join(f"NEW.{field} {operator} OLD.{field}" for field in fields)


def install(connection: Connection | MockConnection) -> None:
    """Replace v1's ``metadata`` UPDATE trigger with the catalog/geometry split."""
    if _dialect(connection) == "postgresql":
        # v1 is one statement trigger for all three actions; keep it for the two
        # that change a listing's rows and add row triggers for UPDATE.
        _execute(connection, "DROP TRIGGER IF EXISTS ps_browse_v1 ON metadata")
        _execute(
            connection,
            "CREATE TRIGGER ps_browse_v1 AFTER INSERT OR DELETE ON metadata "
            "FOR EACH STATEMENT EXECUTE FUNCTION ps_browse_metadata_v1()",
        )
        for function, trigger, bump, fields in (
            ("ps_browse_metadata_v5", "ps_browse_v5", _PG_BUMP, WATCHED_FIELDS),
            (
                "ps_geometry_metadata_v5",
                "ps_geometry_v5",
                _PG_GEOMETRY_BUMP,
                GEOMETRY_FIELDS,
            ),
        ):
            _execute(
                connection,
                f"""CREATE OR REPLACE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                {bump}
                RETURN NULL;
            END $$""",
            )
            _execute(connection, f"DROP TRIGGER IF EXISTS {trigger} ON metadata")
            _execute(
                connection,
                f"CREATE TRIGGER {trigger} AFTER UPDATE ON metadata FOR EACH ROW "
                f"WHEN ({_changed(fields, 'IS DISTINCT FROM')}) EXECUTE FUNCTION {function}()",
            )
        return
    _execute(connection, "DROP TRIGGER IF EXISTS ps_browse_metadata_update_v1")
    for trigger, bump, fields in (
        ("ps_browse_metadata_update_v5", _SQLITE_BUMP, WATCHED_FIELDS),
        (MARKER, _SQLITE_GEOMETRY_BUMP, GEOMETRY_FIELDS),
    ):
        _execute(
            connection,
            f"""CREATE TRIGGER IF NOT EXISTS {trigger} AFTER UPDATE ON metadata
                WHEN {_changed(fields, "IS NOT")}
                BEGIN
                    {bump}
                END""",
        )


def uninstall(connection: Connection | MockConnection) -> None:
    """Put v1's ``metadata`` browse trigger back."""
    if _dialect(connection) == "postgresql":
        for function, trigger in (
            ("ps_browse_metadata_v5", "ps_browse_v5"),
            ("ps_geometry_metadata_v5", "ps_geometry_v5"),
        ):
            _execute(connection, f"DROP TRIGGER IF EXISTS {trigger} ON metadata")
            _execute(connection, f"DROP FUNCTION IF EXISTS {function}()")
        _execute(connection, "DROP TRIGGER IF EXISTS ps_browse_v1 ON metadata")
        _execute(
            connection,
            "CREATE TRIGGER ps_browse_v1 AFTER INSERT OR UPDATE OR DELETE ON metadata "
            "FOR EACH STATEMENT EXECUTE FUNCTION ps_browse_metadata_v1()",
        )
        return
    _execute(connection, "DROP TRIGGER IF EXISTS ps_browse_metadata_update_v5")
    _execute(connection, f"DROP TRIGGER IF EXISTS {MARKER}")
    _execute(
        connection,
        f"""CREATE TRIGGER IF NOT EXISTS ps_browse_metadata_update_v1 AFTER UPDATE ON metadata
                BEGIN
                    {_SQLITE_BUMP}
                END""",
    )


def installed(connection: Connection) -> bool:
    if _dialect(connection) == "postgresql":
        statement = "SELECT 1 FROM pg_proc WHERE proname = :name"
        name = PG_MARKER
    else:
        statement = "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name=:name"
        name = MARKER
    return connection.execute(text(statement), {"name": name}).first() is not None


def _fresh_contract(metadata, connection: Connection, **_kwargs) -> None:
    # Registered after v1's listener (this module imports v1), so v1's
    # triggers exist to be replaced.
    if (
        isinstance(connection, Connection)
        and "library_revision" in inspect(connection).get_table_names()
    ):
        install(connection)


event.listen(SQLModel.metadata, "after_create", _fresh_contract)
