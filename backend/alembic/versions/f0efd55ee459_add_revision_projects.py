"""Keep the slicer project of a Revision, and find source files by name.

The table starts empty: G-code uploaded before has no project to keep. The index
serves the slicers, which ask for source files by their exact name on every upload
and for every part on a plate. Neither change reads or rewrites a stored row.

Revision ID: f0efd55ee459
Revises: e0f3b2430790
Create Date: 2026-12-31 05:38:15.364491

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f0efd55ee459"
down_revision: Union[str, Sequence[str], None] = "e0f3b2430790"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "revision_projects",
        sa.Column("file_id", sa.Integer(), nullable=False),
        sa.Column("filename", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "size_bytes > 0", name=op.f("ck_revision_projects_project_size_positive")
        ),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["files.id"],
            name=op.f("fk_revision_projects_file_id_files"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("file_id", name=op.f("pk_revision_projects")),
    )
    with op.batch_alter_table("files", schema=None) as batch_op:
        batch_op.create_index(
            "ix_files_original_filename", ["original_filename"], unique=False
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("files", schema=None) as batch_op:
        batch_op.drop_index("ix_files_original_filename")

    op.drop_table("revision_projects")
