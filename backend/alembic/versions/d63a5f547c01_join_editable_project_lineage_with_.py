"""join editable project lineage with printer cameras

Revision ID: d63a5f547c01
Revises: 607732bccdaa, 80fefa885c80
Create Date: 2026-12-11 22:48:10.890843

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'd63a5f547c01'
down_revision: Union[str, Sequence[str], None] = ('607732bccdaa', '80fefa885c80')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
