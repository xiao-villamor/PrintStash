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
table (``varchar(n)`` to a larger ``n`` or to ``text`` is binary coercible).
SQLite rebuilds each table, which drops its triggers; they are saved and
reinstalled around the rebuilds, as ``a15ceb9423a1`` does. Downgrading narrows
the columns again and fails on PostgreSQL if a longer value was stored since.

Revision ID: 6905ce63d7db
Revises: a85d448c5c8d
Create Date: 2026-12-06 07:10:38.084311

"""

from contextlib import contextmanager
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "6905ce63d7db"
down_revision: Union[str, Sequence[str], None] = "a85d448c5c8d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


@contextmanager
def _preserve_sqlite_triggers():
    """Drop every trigger for the rebuilds and reinstall it afterwards.

    A rebuild drops the table's own triggers, and SQLite validates the
    triggers of other tables that name it while renaming the copy into place.
    PostgreSQL alters the columns in place and keeps its triggers itself.
    """
    bind = op.get_bind()
    triggers = []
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


def upgrade() -> None:
    """Widen the columns."""
    with _preserve_sqlite_triggers():
        _upgrade()


def downgrade() -> None:
    """Narrow the columns to their previous lengths."""
    with _preserve_sqlite_triggers():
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
