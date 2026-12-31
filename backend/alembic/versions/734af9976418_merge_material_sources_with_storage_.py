"""merge material sources with storage indexes

Revision ID: 734af9976418
Revises: 19ce525a74b8, 42223f5020db
Create Date: 2026-12-15 22:21:27.949936

"""

from typing import Sequence, Union

# revision identifiers, used by Alembic.
revision: str = "734af9976418"
down_revision: Union[str, Sequence[str], None] = ("19ce525a74b8", "42223f5020db")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
