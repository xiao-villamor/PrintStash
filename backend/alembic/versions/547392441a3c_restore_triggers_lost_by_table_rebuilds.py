"""Restore the SQLite triggers three table rebuilds dropped.

SQLite drops a table's triggers when ``batch_alter_table`` rebuilds it.
``55955029adf2`` rebuilt ``model_source_covers``, ``caddac5a1ee4`` rebuilt
``printers`` and ``0de006785c54`` rebuilt ``external_libraries`` without
reinstalling theirs. An upgraded install then stopped advancing the browse
revision for printers and source covers and the edit version of printers and
library sources, which a fresh install does. Each trigger is created only if
it is missing. PostgreSQL alters those tables in place and kept its triggers.

Revision ID: 547392441a3c
Revises: ebe25f8e5a95
Create Date: 2026-12-09 00:53:03.098006

"""

from typing import Sequence, Union

from alembic import op
from app.db import (
    library_contracts_v1,
    printer_edit_contracts_v1,
    source_edit_contracts_v1,
)

# revision identifiers, used by Alembic.
revision: str = "547392441a3c"
down_revision: Union[str, Sequence[str], None] = "ebe25f8e5a95"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create the dropped triggers that are still missing."""
    connection = op.get_bind()
    if connection.dialect.name != "sqlite":
        return
    for table in ("printers", "model_source_covers"):
        library_contracts_v1.install_sqlite_browse_triggers(connection, table)
    # Each installs only its one trigger, and only if it is missing.
    printer_edit_contracts_v1.install(connection)
    source_edit_contracts_v1.install(connection)


def downgrade() -> None:
    """Keep the triggers: the revisions that first installed them own them."""
