"""Save how each build part will be printed.

Additive: a build part saved before this has no plan, and reads as never
planned. Nothing is guessed for it, because the pieces per file and the printer
were only ever held by the page that queued them.

Revision ID: b47bfdafccb6
Revises: 4f9503ec83d7
Create Date: 2026-12-30 21:45:40.400568

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b47bfdafccb6"
down_revision: Union[str, Sequence[str], None] = "4f9503ec83d7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "multipart_build_part_plans",
        sa.Column("part_id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("units_per_job", sa.Integer(), nullable=False),
        sa.Column("job_count", sa.Integer(), nullable=False),
        sa.Column("remaining_units", sa.Integer(), nullable=False),
        sa.Column("revision_id", sa.Integer(), nullable=False),
        sa.Column("routing_strategy", sa.Text(), nullable=False),
        sa.Column("printer_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "routing_strategy IN ('manual', 'default', 'least_busy')",
            name=op.f("ck_multipart_build_part_plans_routing_strategy_values"),
        ),
        sa.CheckConstraint(
            "job_count > 0",
            name=op.f("ck_multipart_build_part_plans_job_count_positive"),
        ),
        sa.CheckConstraint(
            "remaining_units >= 0",
            name=op.f("ck_multipart_build_part_plans_remaining_units_not_negative"),
        ),
        sa.CheckConstraint(
            "units_per_job > 0",
            name=op.f("ck_multipart_build_part_plans_units_per_job_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["part_id"],
            ["multipart_build_parts.id"],
            name=op.f("fk_multipart_build_part_plans_part_id_multipart_build_parts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["printer_id"],
            ["printers.id"],
            name=op.f("fk_multipart_build_part_plans_printer_id_printers"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("part_id", name=op.f("pk_multipart_build_part_plans")),
    )
    with op.batch_alter_table("multipart_build_part_plans", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_multipart_build_part_plans_printer_id"),
            ["printer_id"],
            unique=False,
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("multipart_build_part_plans", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_multipart_build_part_plans_printer_id"))

    op.drop_table("multipart_build_part_plans")
