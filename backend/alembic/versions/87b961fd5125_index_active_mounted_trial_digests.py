"""Index active mounted trial digests.

A scan checks each discovered G-code against the mount's reserved digests
before it can recommend that Revision. Index only active claims with a known
digest. Earlier reservations and cleared rows keep their existing meaning.

Revision ID: 87b961fd5125
Revises: b2f1537a9dba
Create Date: 2027-01-01 18:42:02.110426

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "87b961fd5125"
down_revision: Union[str, Sequence[str], None] = "b2f1537a9dba"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("external_library_tombstones", schema=None) as batch_op:
        batch_op.create_index(
            "ix_external_tombstones_active_digest",
            ["library_id", "sha256"],
            unique=False,
            sqlite_where=sa.text("cleared_at IS NULL AND sha256 IS NOT NULL"),
            postgresql_where=sa.text("cleared_at IS NULL AND sha256 IS NOT NULL"),
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("external_library_tombstones", schema=None) as batch_op:
        batch_op.drop_index(
            "ix_external_tombstones_active_digest",
            sqlite_where=sa.text("cleared_at IS NULL AND sha256 IS NOT NULL"),
            postgresql_where=sa.text("cleared_at IS NULL AND sha256 IS NOT NULL"),
        )
