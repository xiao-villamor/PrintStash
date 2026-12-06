"""Widen the text columns a NAS library, slicer or printer fills (#633).

SQLite ignores ``VARCHAR`` lengths, so these limits were only ever enforced by
PostgreSQL, where a scan of a deep NAS tree failed with
``StringDataRightTruncation``. Each column now holds the longest value its
source can produce:

* collection names hold a full folder name (255, NAME_MAX), and collection
  paths a slug chain twenty levels deep (2048; slugs are ASCII, so the unique
  B-tree entry stays inside PostgreSQL's limit);
* Artifact, tombstone, rescan and printer file paths hold PATH_MAX (4096);
* tag names and slugs hold what the tag API already accepted (255);
* audit actions hold ``vault.migration.recovery_required`` (64), which
  PostgreSQL refused, so a vault migration could not enter recovery there;
* slicer and printer material facts copied from free-form header comments
  become unbounded ``TEXT``: they are display values with no index.

Every change widens, so no stored row can violate the new definition and no
repair is needed. PostgreSQL alters each column in place without rewriting the
table (``varchar(n)`` to a larger ``n`` or to ``text`` is binary coercible),
once the triggers that read those columns are out of the way. SQLite rebuilds
each table, which drops its triggers. Both keep every trigger; see
``_preserve_triggers``. Downgrading narrows
the columns again and fails on PostgreSQL if a longer value was stored since.

Revision ID: 6905ce63d7db
Revises: a85d448c5c8d
Create Date: 2026-12-06 07:10:38.084311

"""

import hashlib
from contextlib import contextmanager
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "6905ce63d7db"
down_revision: Union[str, Sequence[str], None] = "a85d448c5c8d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Every table this revision alters.
_TABLES = (
    "artifact_material_requirements",
    "audit_logs",
    "collections",
    "external_libraries",
    "external_library_tombstones",
    "files",
    "metadata",
    "print_jobs",
    "printer_files",
    "printer_material_slots",
    "tags",
)


@contextmanager
def _preserve_triggers():
    """Drop the triggers in the way of the column changes, then reinstall them.

    SQLite: a rebuild drops the table's own triggers, and SQLite validates the
    triggers of other tables that name it while renaming the copy into place,
    so every trigger is saved and reinstalled, as ``a15ceb9423a1`` does.

    PostgreSQL refuses to change the type of a column a trigger's ``WHEN``
    clause reads (``ps_browse_v4`` reads ``files.source_key``). The triggers
    on the altered tables are saved by ``pg_get_triggerdef`` into a temporary
    table in the same statement that drops them, and recreated from it after
    the change. Both run on the server, so ``--sql`` renders them too.
    """
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        triggers = bind.execute(
            sa.text("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'")
        ).all()
        for name, _sql in triggers:
            quoted = name.replace('"', '""')
            bind.exec_driver_sql(f'DROP TRIGGER "{quoted}"')
        try:
            yield
        finally:
            for _name, sql in triggers:
                bind.exec_driver_sql(sql)
        return
    tables = ", ".join(f"'{table}'" for table in _TABLES)
    op.execute(
        f"""
        CREATE TEMPORARY TABLE _printstash_widen_triggers AS
        SELECT c.relname AS table_name,
               t.tgname AS trigger_name,
               pg_get_triggerdef(t.oid) AS definition
        FROM pg_trigger t
        JOIN pg_class c ON c.oid = t.tgrelid
        WHERE NOT t.tgisinternal
          AND c.relnamespace = current_schema()::regnamespace
          AND c.relname IN ({tables})
        """
    )
    op.execute(
        """
        DO $$
        DECLARE saved record;
        BEGIN
            FOR saved IN SELECT * FROM _printstash_widen_triggers LOOP
                EXECUTE format(
                    'DROP TRIGGER %I ON %I', saved.trigger_name, saved.table_name
                );
            END LOOP;
        END
        $$
        """
    )
    yield
    op.execute(
        """
        DO $$
        DECLARE saved record;
        BEGIN
            FOR saved IN SELECT * FROM _printstash_widen_triggers LOOP
                EXECUTE saved.definition;
            END LOOP;
        END
        $$
        """
    )
    op.execute("DROP TABLE _printstash_widen_triggers")


def upgrade() -> None:
    """Widen the columns, then fit stored collection slugs to their column."""
    with _preserve_triggers():
        _upgrade()
    _bound_collection_slugs()


# Pinned copy of printstash_core.files.bounded_slug as of this revision.
_SLUG_LIMIT = 128
_DIGEST = 8


def _bounded(slug: str) -> str:
    if len(slug) <= _SLUG_LIMIT:
        return slug
    digest = hashlib.sha256(slug.encode("ascii")).hexdigest()[:_DIGEST]
    return f"{slug[: _SLUG_LIMIT - _DIGEST - 1].rstrip('-')}-{digest}"


def _bound_collection_slugs() -> None:
    """Give stored over-long slugs the bounded form lookups now compute.

    SQLite stored slugs longer than ``collections.slug``; PostgreSQL could
    not. A path lookup now slugs a folder name to the bounded form, so an
    old row would no longer be found and the next scan of a remote library
    would create a duplicate beside it. Each such slug, and every path below
    it, is rewritten once. Offline rendering has no rows to read, and a
    PostgreSQL vault cannot hold such a row.
    """
    if op.get_context().as_sql:
        return
    bind = op.get_bind()
    rows = bind.execute(
        sa.text("SELECT id, parent_id, slug, path FROM collections")
    ).all()
    if not any(len(slug) > _SLUG_LIMIT for _id, _parent, slug, _path in rows):
        return
    by_id = {row_id: (parent, slug, path) for row_id, parent, slug, path in rows}
    affected: dict[int, bool] = {}
    resolved: dict[int, str] = {}

    def is_affected(row_id: int) -> bool:
        # A row whose own slug, or an ancestor's, is cut; the rest keep
        # whatever path they have.
        if row_id not in affected:
            parent, slug, _path = by_id[row_id]
            affected[row_id] = len(slug) > _SLUG_LIMIT or (
                parent in by_id and is_affected(parent)
            )
        return affected[row_id]

    def new_path(row_id: int) -> str:
        if row_id not in resolved:
            parent, slug, path = by_id[row_id]
            if not is_affected(row_id):
                resolved[row_id] = path
            else:
                prefix = f"{new_path(parent)}/" if parent in by_id else ""
                resolved[row_id] = prefix + _bounded(slug)
        return resolved[row_id]

    for row_id, (_parent, slug, _path) in by_id.items():
        if is_affected(row_id):
            bind.execute(
                sa.text(
                    "UPDATE collections SET slug = :slug, path = :path WHERE id = :id"
                ),
                {"slug": _bounded(slug), "path": new_path(row_id), "id": row_id},
            )


def downgrade() -> None:
    """Narrow the columns to their previous lengths."""
    with _preserve_triggers():
        _downgrade()


def _upgrade() -> None:
    with op.batch_alter_table(
        "artifact_material_requirements", schema=None
    ) as batch_op:
        batch_op.alter_column(
            "material_type",
            existing_type=sa.VARCHAR(length=64),
            type_=sa.Text(),
            existing_nullable=True,
        )

    with op.batch_alter_table("audit_logs", schema=None) as batch_op:
        batch_op.alter_column(
            "action",
            existing_type=sa.VARCHAR(length=32),
            type_=sa.String(length=64),
            existing_nullable=False,
        )

    with op.batch_alter_table("collections", schema=None) as batch_op:
        batch_op.alter_column(
            "name",
            existing_type=sa.VARCHAR(length=128),
            type_=sa.String(length=255),
            existing_nullable=False,
        )
        batch_op.alter_column(
            "path",
            existing_type=sa.VARCHAR(length=512),
            type_=sa.String(length=2048),
            existing_nullable=False,
        )

    with op.batch_alter_table("external_libraries", schema=None) as batch_op:
        batch_op.alter_column(
            "scan_requested_path",
            existing_type=sa.VARCHAR(length=2048),
            type_=sa.String(length=4096),
            existing_nullable=True,
        )

    with op.batch_alter_table("external_library_tombstones", schema=None) as batch_op:
        batch_op.alter_column(
            "source_key",
            existing_type=sa.VARCHAR(length=2048),
            type_=sa.String(length=4096),
            existing_nullable=False,
        )

    with op.batch_alter_table("files", schema=None) as batch_op:
        batch_op.alter_column(
            "path",
            existing_type=sa.VARCHAR(length=1024),
            type_=sa.String(length=4096),
            existing_nullable=False,
        )
        batch_op.alter_column(
            "source_key",
            existing_type=sa.VARCHAR(length=2048),
            type_=sa.String(length=4096),
            existing_nullable=True,
        )

    with op.batch_alter_table("metadata", schema=None) as batch_op:
        batch_op.alter_column(
            "slicer_version",
            existing_type=sa.VARCHAR(length=32),
            type_=sa.Text(),
            existing_nullable=True,
        )
        batch_op.alter_column(
            "printer_model",
            existing_type=sa.VARCHAR(length=128),
            type_=sa.Text(),
            existing_nullable=True,
        )
        batch_op.alter_column(
            "material_type",
            existing_type=sa.VARCHAR(length=64),
            type_=sa.Text(),
            existing_nullable=True,
        )
        batch_op.alter_column(
            "material_brand",
            existing_type=sa.VARCHAR(length=128),
            type_=sa.Text(),
            existing_nullable=True,
        )

    with op.batch_alter_table("print_jobs", schema=None) as batch_op:
        batch_op.alter_column(
            "remote_filename",
            existing_type=sa.VARCHAR(length=512),
            type_=sa.String(length=4096),
            existing_nullable=False,
        )

    with op.batch_alter_table("printer_files", schema=None) as batch_op:
        batch_op.alter_column(
            "remote_filename",
            existing_type=sa.VARCHAR(length=512),
            type_=sa.String(length=4096),
            existing_nullable=False,
        )

    with op.batch_alter_table("printer_material_slots", schema=None) as batch_op:
        batch_op.alter_column(
            "material_type",
            existing_type=sa.VARCHAR(length=64),
            type_=sa.Text(),
            existing_nullable=True,
        )
        batch_op.alter_column(
            "material_brand",
            existing_type=sa.VARCHAR(length=128),
            type_=sa.Text(),
            existing_nullable=True,
        )

    with op.batch_alter_table("tags", schema=None) as batch_op:
        batch_op.alter_column(
            "name",
            existing_type=sa.VARCHAR(length=64),
            type_=sa.String(length=255),
            existing_nullable=False,
        )
        batch_op.alter_column(
            "slug",
            existing_type=sa.VARCHAR(length=64),
            type_=sa.String(length=255),
            existing_nullable=False,
        )


def _downgrade() -> None:
    with op.batch_alter_table("tags", schema=None) as batch_op:
        batch_op.alter_column(
            "slug",
            existing_type=sa.String(length=255),
            type_=sa.VARCHAR(length=64),
            existing_nullable=False,
        )
        batch_op.alter_column(
            "name",
            existing_type=sa.String(length=255),
            type_=sa.VARCHAR(length=64),
            existing_nullable=False,
        )

    with op.batch_alter_table("printer_material_slots", schema=None) as batch_op:
        batch_op.alter_column(
            "material_brand",
            existing_type=sa.Text(),
            type_=sa.VARCHAR(length=128),
            existing_nullable=True,
        )
        batch_op.alter_column(
            "material_type",
            existing_type=sa.Text(),
            type_=sa.VARCHAR(length=64),
            existing_nullable=True,
        )

    with op.batch_alter_table("printer_files", schema=None) as batch_op:
        batch_op.alter_column(
            "remote_filename",
            existing_type=sa.String(length=4096),
            type_=sa.VARCHAR(length=512),
            existing_nullable=False,
        )

    with op.batch_alter_table("print_jobs", schema=None) as batch_op:
        batch_op.alter_column(
            "remote_filename",
            existing_type=sa.String(length=4096),
            type_=sa.VARCHAR(length=512),
            existing_nullable=False,
        )

    with op.batch_alter_table("metadata", schema=None) as batch_op:
        batch_op.alter_column(
            "material_brand",
            existing_type=sa.Text(),
            type_=sa.VARCHAR(length=128),
            existing_nullable=True,
        )
        batch_op.alter_column(
            "material_type",
            existing_type=sa.Text(),
            type_=sa.VARCHAR(length=64),
            existing_nullable=True,
        )
        batch_op.alter_column(
            "printer_model",
            existing_type=sa.Text(),
            type_=sa.VARCHAR(length=128),
            existing_nullable=True,
        )
        batch_op.alter_column(
            "slicer_version",
            existing_type=sa.Text(),
            type_=sa.VARCHAR(length=32),
            existing_nullable=True,
        )

    with op.batch_alter_table("files", schema=None) as batch_op:
        batch_op.alter_column(
            "source_key",
            existing_type=sa.String(length=4096),
            type_=sa.VARCHAR(length=2048),
            existing_nullable=True,
        )
        batch_op.alter_column(
            "path",
            existing_type=sa.String(length=4096),
            type_=sa.VARCHAR(length=1024),
            existing_nullable=False,
        )

    with op.batch_alter_table("external_library_tombstones", schema=None) as batch_op:
        batch_op.alter_column(
            "source_key",
            existing_type=sa.String(length=4096),
            type_=sa.VARCHAR(length=2048),
            existing_nullable=False,
        )

    with op.batch_alter_table("external_libraries", schema=None) as batch_op:
        batch_op.alter_column(
            "scan_requested_path",
            existing_type=sa.String(length=4096),
            type_=sa.VARCHAR(length=2048),
            existing_nullable=True,
        )

    with op.batch_alter_table("collections", schema=None) as batch_op:
        batch_op.alter_column(
            "path",
            existing_type=sa.String(length=2048),
            type_=sa.VARCHAR(length=512),
            existing_nullable=False,
        )
        batch_op.alter_column(
            "name",
            existing_type=sa.String(length=255),
            type_=sa.VARCHAR(length=128),
            existing_nullable=False,
        )

    with op.batch_alter_table("audit_logs", schema=None) as batch_op:
        batch_op.alter_column(
            "action",
            existing_type=sa.String(length=64),
            type_=sa.VARCHAR(length=32),
            existing_nullable=False,
        )

    with op.batch_alter_table(
        "artifact_material_requirements", schema=None
    ) as batch_op:
        batch_op.alter_column(
            "material_type",
            existing_type=sa.Text(),
            type_=sa.VARCHAR(length=64),
            existing_nullable=True,
        )
