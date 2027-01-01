"""Keep where each failed start of a retried job went, and the group a part plan targets.

A start that is refused before anything prints leaves no production attempt, and
a retry used to overwrite its printer and error. Retries record them from now on.
What earlier retries overwrote cannot be recovered, so no row is backfilled.

A part plan may target a printer group. Existing plans keep no group: they were
decided without one.

Revision ID: 933f47821348
Revises: 06b1c664f45a
Create Date: 2026-12-31 08:07:27.740842

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "933f47821348"
down_revision: Union[str, Sequence[str], None] = "06b1c664f45a"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "print_dispatch_failures",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.Integer(), nullable=False),
        sa.Column("printer_id", sa.Integer(), nullable=True),
        sa.Column("printer_name", sa.String(length=128), nullable=True),
        sa.Column("error", sa.String(length=1024), nullable=True),
        sa.Column("failed_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["print_jobs.id"],
            name=op.f("fk_print_dispatch_failures_job_id_print_jobs"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["printer_id"],
            ["printers.id"],
            name=op.f("fk_print_dispatch_failures_printer_id_printers"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_print_dispatch_failures")),
    )
    with op.batch_alter_table("print_dispatch_failures", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_print_dispatch_failures_job_id"), ["job_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_print_dispatch_failures_printer_id"),
            ["printer_id"],
            unique=False,
        )

    with op.batch_alter_table("multipart_build_part_plans", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("target_group", sa.String(length=128), nullable=True)
        )
        batch_op.create_check_constraint(
            batch_op.f("ck_multipart_build_part_plans_target_group_routes_by_load"),
            "target_group IS NULL OR (routing_strategy = 'least_busy' AND trim(target_group) <> '')",
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("multipart_build_part_plans", schema=None) as batch_op:
        batch_op.drop_constraint(
            batch_op.f("ck_multipart_build_part_plans_target_group_routes_by_load"),
            type_="check",
        )
        batch_op.drop_column("target_group")

    with op.batch_alter_table("print_dispatch_failures", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_print_dispatch_failures_printer_id"))
        batch_op.drop_index(batch_op.f("ix_print_dispatch_failures_job_id"))

    op.drop_table("print_dispatch_failures")
