"""Bound publication checks to the exact key, including retired generations.

Every publication checks ownership and possible revocation by key. Both
backup digest lookups already include the key. Keep the receipt data and
all uniqueness constraints. Retired keys can be too wide for a PostgreSQL
btree, and these lookups only require equality.

Revision ID: 42223f5020db
Revises: 76f146557fe9
Create Date: 2026-12-13 20:22:30.095923

"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "42223f5020db"
down_revision: Union[str, Sequence[str], None] = "76f146557fe9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _begin_index_changes() -> None:
    # Under sqlite3 legacy transaction control, DDL alone does not start
    # a transaction. Keep both ledgers and Alembic's revision stamp atomic
    # so a failed build can be retried from the same revision.
    bind = op.get_bind()
    if not op.get_context().as_sql and bind.dialect.name == "sqlite":
        if not bind.connection.driver_connection.in_transaction:
            bind.exec_driver_sql("BEGIN IMMEDIATE")


def upgrade() -> None:
    """Upgrade schema."""
    _begin_index_changes()
    with op.batch_alter_table("owned_storage_objects", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_owned_storage_objects_committed_at"))
        batch_op.drop_index(batch_op.f("ix_owned_storage_objects_sha256"))
        batch_op.create_index(
            "ix_owned_storage_objects_key",
            ["key"],
            unique=False,
            postgresql_using="hash",
        )

    with op.batch_alter_table("storage_delete_intents", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_storage_delete_intents_sha256"))
        batch_op.create_index(
            "ix_storage_delete_intents_key",
            ["key"],
            unique=False,
            postgresql_using="hash",
        )


def downgrade() -> None:
    """Downgrade schema."""
    _begin_index_changes()
    with op.batch_alter_table("storage_delete_intents", schema=None) as batch_op:
        batch_op.drop_index("ix_storage_delete_intents_key", postgresql_using="hash")
        batch_op.create_index(
            batch_op.f("ix_storage_delete_intents_sha256"), ["sha256"], unique=False
        )

    with op.batch_alter_table("owned_storage_objects", schema=None) as batch_op:
        batch_op.drop_index("ix_owned_storage_objects_key", postgresql_using="hash")
        batch_op.create_index(
            batch_op.f("ix_owned_storage_objects_sha256"), ["sha256"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_owned_storage_objects_committed_at"),
            ["committed_at"],
            unique=False,
        )
