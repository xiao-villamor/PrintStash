"""Allow a collection grant to exclude descendants.

Revision ID: 9e25c7ef82c6
Revises: 43560bddc4ed
Create Date: 2026-12-01 07:20:03.021069

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9e25c7ef82c6"
down_revision: Union[str, Sequence[str], None] = "43560bddc4ed"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # SQLite can add this column in place, retaining the library revision triggers.
    op.add_column(
        "collection_permissions",
        sa.Column(
            "include_descendants",
            sa.Boolean(),
            server_default=sa.true(),
            nullable=False,
        ),
    )


def downgrade() -> None:
    """Remove direct-only grants before all remaining grants become recursive."""
    op.execute(
        sa.text("DELETE FROM collection_permissions WHERE NOT include_descendants")
    )
    # Drop only the column, keeping the authorization revision triggers intact.
    op.drop_column("collection_permissions", "include_descendants")
