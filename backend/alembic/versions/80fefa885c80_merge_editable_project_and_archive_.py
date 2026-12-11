"""merge editable project and archive library histories

Revision ID: 80fefa885c80
Revises: 9be91634d204, be5cd8cdd20b
Create Date: 2026-12-10 12:43:57.363047

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "80fefa885c80"
down_revision: Union[str, Sequence[str], None] = ("9be91634d204", "be5cd8cdd20b")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
