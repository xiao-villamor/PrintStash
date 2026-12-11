"""join direct print receipts with editable projects on current main

Revision ID: b2ecb123b443
Revises: b6b7b7f2446d, d63a5f547c01
Create Date: 2026-12-11 22:56:36.313023

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b2ecb123b443'
down_revision: Union[str, Sequence[str], None] = ('b6b7b7f2446d', 'd63a5f547c01')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
