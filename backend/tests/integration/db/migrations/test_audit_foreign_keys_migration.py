"""`eb8435c9400e` gives an upgraded SQLite database the foreign keys it never had.

Eighteen constraints the models have always declared and which no SQLite installation
that upgraded through the chain has, because `69b6a6d8a1d1` guarded
`op.create_foreign_key` with `if not is_sqlite:` — SQLite has no
`ALTER TABLE … ADD CONSTRAINT`.

Three things have to hold, and only the first is about the constraints:

* They exist afterwards, and the two supported schemas agree.
* **Rows survive.** The only way to add a constraint on SQLite is to rebuild the
  table, and a rebuild that loses rows is a data-loss bug wearing a schema change.
* **A database with orphan references still upgrades.** Adding a constraint to rows
  that already violate it leaves a database that cannot be written to; the migration
  nulls those references first, and every column it touches is nullable precisely so
  that repair costs nothing.

The downgrade is here for the same reason the upgrade is: it also rebuilds, so it can
also lose rows.
"""

from __future__ import annotations

import importlib.util
from datetime import datetime
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    Integer,
    MetaData,
    Numeric,
    Table,
    create_engine,
    event,
    inspect,
    text,
)

from alembic import command
from app.db import migrate as migrate_mod

PREVIOUS = "a7c9e1b5d3f2"
REVISION = "eb8435c9400e"

# One per table the migration rebuilds, so every rebuild is covered by a row that has
# to come out the other side.
SEEDED_TABLES = (
    "collections",
    "files",
    "models",
    "print_jobs",
    "printers",
    "tags",
    "users",
)


def _seed(conn, table: str, **values: object) -> None:
    """Insert one row into *table*, at whatever shape this revision has it.

    Reflected rather than written out. A literal `INSERT` naming columns would be a
    guess about a historical schema — `collections` had no `updated_at` at this
    revision — and it would break again the next time an older migration changed.
    This supplies a value for every column the table actually requires and lets
    *values* override the ones the test cares about.
    """
    table_obj = Table(table, MetaData(), autoload_with=conn)
    row: dict[str, object] = {}
    for column in table_obj.columns:
        if column.name in values:
            row[column.name] = values[column.name]
        elif column.nullable or column.default is not None or column.server_default:
            continue
        elif column.primary_key and isinstance(column.type, Integer):
            continue
        else:
            row[column.name] = _placeholder(column)
    conn.execute(table_obj.insert().values(**row))


def _placeholder(column) -> object:
    """A value this column will accept, chosen by type rather than by name."""
    if isinstance(column.type, Integer):
        return 0
    if isinstance(column.type, Boolean):
        return False
    if isinstance(column.type, (DateTime, Date)):
        return datetime(2026, 1, 1)
    if isinstance(column.type, (Float, Numeric)):
        return 0.0
    # Within the column's length, as PostgreSQL requires: "file_type" does not
    # fit the VARCHAR(8) this revision had.
    length = getattr(column.type, "length", None)
    return column.name[:length] if length else column.name


@pytest.fixture
def seeded_chain(tmp_path: Path) -> str:
    """A database at the revision before this one, holding a row in every rebuilt table.

    The rows reference each other the way real ones do — a file belongs to a model, a
    job to a printer and a file — so a rebuild that dropped or reordered anything
    shows up as a missing row rather than as a passing test.
    """
    url = f"sqlite:///{tmp_path / 'audit-fks.sqlite'}"
    command.upgrade(migrate_mod._alembic_config(url), PREVIOUS)  # noqa: SLF001

    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            _seed(conn, "users", id=1, username="owner")
            _seed(
                conn,
                "collections",
                id=1,
                name="Brackets",
                slug="brackets",
                created_by=1,
            )
            _seed(conn, "tags", id=1, name="fun", slug="fun")
            _seed(
                conn,
                "models",
                id=1,
                name="Widget",
                slug="widget",
                hash="h",
                collection_id=1,
                created_by=1,
                updated_by=1,
            )
            _seed(conn, "files", id=1, model_id=1, path="/v/w.stl")
            _seed(conn, "printers", id=1, name="Ender", provider="MOONRAKER")
            _seed(conn, "print_jobs", id=1, printer_id=1, file_id=1, model_id=1)
    finally:
        engine.dispose()
    return url


def _migration_module():
    """The revision loaded as a module, so its guards can be called directly.

    Alembic's own guard is only reachable through a migration run, and a run cannot be
    given an enforcing connection without also giving it a schema to rebuild.
    """
    path = (
        Path(__file__).resolve().parents[4]
        / "alembic"
        / "versions"
        / f"{REVISION}_add_missing_audit_foreign_keys.py"
    )
    spec = importlib.util.spec_from_file_location(f"migration_{REVISION}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _foreign_keys(url: str) -> set[tuple[str, tuple[str, ...], str, tuple[str, ...]]]:
    engine = create_engine(url)
    try:
        schema = inspect(engine)
        return {
            (
                table,
                tuple(key["constrained_columns"]),
                key["referred_table"],
                tuple(key["referred_columns"]),
            )
            for table in SEEDED_TABLES
            for key in schema.get_foreign_keys(table)
        }
    finally:
        engine.dispose()


def _linked_rows(url: str) -> dict[str, list[dict]]:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            return {
                table: [
                    dict(row)
                    for row in conn.exec_driver_sql(
                        f"SELECT * FROM {table} ORDER BY id"  # noqa: S608
                    ).mappings()
                ]
                for table in SEEDED_TABLES
            }
    finally:
        engine.dispose()


class TestUpgrade:
    def test_round_trips_the_missing_foreign_keys(self, seeded_chain: str) -> None:
        cfg = migrate_mod._alembic_config(seeded_chain)  # noqa: SLF001
        added = {
            (table, (column,), "users", ("id",))
            for table in ("collections", "models", "print_jobs", "printers", "tags")
            for column in ("created_by", "deleted_by", "updated_by")
        } | {
            ("users", ("deleted_by",), "users", ("id",)),
            ("files", ("deleted_by",), "users", ("id",)),
            ("files", ("external_library_id",), "external_libraries", ("id",)),
        }
        before = _foreign_keys(seeded_chain)
        assert before.isdisjoint(added)

        command.upgrade(cfg, REVISION)
        assert _foreign_keys(seeded_chain) == before | added

        command.downgrade(cfg, PREVIOUS)
        assert _foreign_keys(seeded_chain) == before

    def test_preserves_linked_rows_through_both_rebuilds(
        self, seeded_chain: str
    ) -> None:
        cfg = migrate_mod._alembic_config(seeded_chain)  # noqa: SLF001
        before = _linked_rows(seeded_chain)
        assert all(before.values())

        command.upgrade(cfg, REVISION)
        assert _linked_rows(seeded_chain) == before

        command.downgrade(cfg, PREVIOUS)
        assert _linked_rows(seeded_chain) == before

    def test_an_orphaned_audit_reference_is_detached_rather_than_fatal(
        self, seeded_chain: str
    ) -> None:
        # The state a real installation can be in: `created_by` pointing at a user id
        # that is not there. Adding the constraint on top of it would leave a row that
        # cannot be updated, so the migration nulls it — the column is nullable and an
        # audit pointer to nobody carries nothing worth keeping.
        engine = create_engine(seeded_chain)
        try:
            with engine.begin() as conn:
                conn.execute(text("UPDATE models SET created_by = 4242 WHERE id = 1"))
        finally:
            engine.dispose()

        command.upgrade(migrate_mod._alembic_config(seeded_chain), REVISION)  # noqa: SLF001

        engine = create_engine(seeded_chain)
        try:
            with engine.connect() as conn:
                created_by = conn.execute(
                    text("SELECT created_by FROM models WHERE id = 1")
                ).scalar_one()
                surviving = conn.execute(
                    text("SELECT COUNT(*) FROM models")
                ).scalar_one()
        finally:
            engine.dispose()
        assert created_by is None
        assert surviving == 1

    def test_refuses_to_rebuild_while_foreign_keys_are_enforced(
        self, seeded_chain: str
    ) -> None:
        # The rebuild drops each table, which a live constraint from another table
        # refuses with `IntegrityError: FOREIGN KEY constraint failed` — from inside a
        # half-finished rebuild, where it is least useful. Alembic's engine leaves
        # enforcement off, and the migration asserts that rather than trusting it, so a
        # future change that hands Alembic a pragma-configured engine fails with a
        # sentence instead.
        module = _migration_module()
        engine = create_engine(seeded_chain)
        event.listen(
            engine, "connect", lambda conn, _r: conn.execute("PRAGMA foreign_keys=ON")
        )
        try:
            with engine.begin() as conn:
                context = MigrationContext.configure(conn)
                with Operations.context(context):
                    with pytest.raises(RuntimeError, match="foreign keys are enforced"):
                        module._assert_safe_to_rebuild()  # noqa: SLF001
        finally:
            engine.dispose()
