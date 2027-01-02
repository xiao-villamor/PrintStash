"""Retain mounted trial digests independently of filenames.

Keep one digest per Library, even when a write changes the last path that
held those bytes. Include trashed trials and active publication reservations.
Rollback must keep the review requirement for copies still outside the catalog.

Revision ID: 59bde10d0060
Revises: 87b961fd5125
Create Date: 2027-01-01 19:00:38.551618

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "59bde10d0060"
down_revision: Union[str, Sequence[str], None] = "87b961fd5125"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Seed each mount from its experimental Revisions and reserved paths."""
    op.create_table(
        "external_library_trial_digests",
        sa.Column("library_id", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.CheckConstraint(
            "length(sha256) = 64",
            name=op.f("ck_external_library_trial_digests_sha256_length"),
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["external_libraries.id"],
            name=op.f(
                "fk_external_library_trial_digests_library_id_external_libraries"
            ),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "library_id", "sha256", name=op.f("pk_external_library_trial_digests")
        ),
    )
    op.execute("""
        INSERT INTO external_library_trial_digests (library_id, sha256)
        SELECT external_library_id, sha256 FROM files
         WHERE manual_promotion_only AND external_library_id IS NOT NULL
           AND sha256 IS NOT NULL
        UNION
        SELECT library_id, sha256 FROM external_library_tombstones
         WHERE cleared_at IS NULL AND sha256 IS NOT NULL
           AND (reason IN ('manual_revision', 'pending_writeback')
                OR reason LIKE 'moved:%'
                OR reason LIKE 'copy:%'
                OR reason LIKE 'ingest:%')
    """)


def downgrade() -> None:
    """Never silently make older experiments eligible for recommendation."""
    if not op.get_context().as_sql and op.get_bind().scalar(
        sa.text("SELECT 1 FROM external_library_trial_digests LIMIT 1")
    ):
        raise RuntimeError(
            "Cannot discard mounted trial history. "
            "Use the backup taken before the slicing upgrade."
        )
    op.drop_table("external_library_trial_digests")
