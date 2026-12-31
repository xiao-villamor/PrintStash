"""Store the daily observations of statistical findings with their totals.

Revision ID: a85d448c5c8d
Revises: 447f311f7ae8
Create Date: 2026-12-05 05:30:32.344833
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a85d448c5c8d"
down_revision: Union[str, Sequence[str], None] = "447f311f7ae8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Keep earlier findings readable until their next evaluation."""
    with op.batch_alter_table("insight_findings", schema=None) as batch_op:
        batch_op.add_column(sa.Column("daily_evidence", sa.String(), nullable=True))


def downgrade() -> None:
    """Drop the derived observations while retaining the finding."""
    with op.batch_alter_table("insight_findings", schema=None) as batch_op:
        batch_op.drop_column("daily_evidence")
