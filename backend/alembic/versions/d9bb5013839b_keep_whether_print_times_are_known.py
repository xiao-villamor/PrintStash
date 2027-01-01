"""Keep whether the start and the end of a print are known.

A print whose end was heard after an outage, or that was first seen under way, does
not show how long it took. Runs read from a printer's history and prints a person
logged state their own times, so they count as known. Nobody recorded whether the
other prints were watched: they stay unknown, and their attempts keep no answer.
The tables are never rebuilt, which would lose the triggers SQLite keeps on them.

Revision ID: d9bb5013839b
Revises: 933f47821348
Create Date: 2026-12-31 10:18:10.963001

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d9bb5013839b"
down_revision: Union[str, Sequence[str], None] = "933f47821348"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_STATED = ("printer_history", "manual")


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("print_jobs", schema=None, recreate="never") as batch_op:
        batch_op.add_column(
            sa.Column(
                "start_time_known", sa.Boolean(), server_default="0", nullable=False
            )
        )
        batch_op.add_column(
            sa.Column(
                "finish_time_known", sa.Boolean(), server_default="0", nullable=False
            )
        )

    with op.batch_alter_table(
        "production_attempts", schema=None, recreate="never"
    ) as batch_op:
        batch_op.add_column(sa.Column("elapsed_known", sa.Boolean(), nullable=True))

    jobs = sa.table(
        "print_jobs",
        *(sa.column(name) for name in ("source", "started_at", "finished_at")),
        sa.column("start_time_known", sa.Boolean()),
        sa.column("finish_time_known", sa.Boolean()),
    )
    op.execute(
        jobs.update()
        .where(jobs.c.source.in_(_STATED))
        .values(
            start_time_known=jobs.c.started_at.is_not(None),
            finish_time_known=jobs.c.finished_at.is_not(None),
        )
    )
    attempts = sa.table(
        "production_attempts",
        sa.column("source"),
        sa.column("started_at"),
        sa.column("finished_at"),
        sa.column("elapsed_known", sa.Boolean()),
    )
    op.execute(
        attempts.update()
        .where(
            attempts.c.source.in_(_STATED),
            attempts.c.started_at.is_not(None),
            attempts.c.finished_at.is_not(None),
        )
        .values(elapsed_known=sa.true())
    )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table(
        "production_attempts", schema=None, recreate="never"
    ) as batch_op:
        batch_op.drop_column("elapsed_known")

    with op.batch_alter_table("print_jobs", schema=None, recreate="never") as batch_op:
        batch_op.drop_column("finish_time_known")
        batch_op.drop_column("start_time_known")
