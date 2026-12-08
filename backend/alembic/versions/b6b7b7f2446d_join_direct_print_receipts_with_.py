"""join direct print receipts with upstream migrations

Revision ID: b6b7b7f2446d
Revises: 71d58707672e, 8df4faf09486
Create Date: 2026-12-08 14:33:40.805812

"""

from typing import Sequence, Union

# revision identifiers, used by Alembic.
revision: str = "b6b7b7f2446d"
down_revision: Union[str, Sequence[str], None] = ("71d58707672e", "8df4faf09486")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
