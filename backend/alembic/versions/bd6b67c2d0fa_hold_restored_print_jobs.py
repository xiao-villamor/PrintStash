"""Let a restored queue entry wait for an operator.

``print_jobs.hold_reason`` accepts ``restored_from_backup``, and
``hold_reason_before_restore`` keeps the filament hold it replaces. Every
existing value stays valid, so an upgrade changes no row. A downgrade cannot keep the
new value and must not clear it: a job with no hold is dispatched. It becomes
``feed_state_unknown``, which the previous release holds as well.

Revision ID: bd6b67c2d0fa
Revises: b261c83808ab
Create Date: 2026-12-21 12:08:28.220691

"""

from contextlib import contextmanager
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "bd6b67c2d0fa"
down_revision: Union[str, Sequence[str], None] = "b261c83808ab"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


@contextmanager
def _preserve_sqlite_triggers():
    """Keep every trigger across the SQLite rebuild of ``print_jobs``."""
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        yield
        return
    triggers = bind.execute(
        sa.text("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'")
    ).all()
    for name, _sql in triggers:
        quoted = name.replace('"', '""')
        bind.exec_driver_sql(f'DROP TRIGGER "{quoted}"')
    try:
        yield
    finally:
        for _name, sql in triggers:
            bind.exec_driver_sql(sql)


def upgrade() -> None:
    """Upgrade schema."""
    with _preserve_sqlite_triggers():
        with op.batch_alter_table("print_jobs", schema=None) as batch_op:
            batch_op.add_column(
                sa.Column("hold_reason_before_restore", sa.Text(), nullable=True)
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_print_jobs_hold_reason_before_restore_values"),
                "hold_reason_before_restore IN ('feed_assignment_required', 'feed_slot_empty', 'feed_material_changed', 'feed_color_changed', 'feed_unit_missing', 'feed_state_unknown', 'feed_mapping_unsupported')",
            )
            batch_op.drop_constraint(
                batch_op.f("ck_print_jobs_hold_reason_values"), type_="check"
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_print_jobs_hold_reason_values"),
                "hold_reason IN ('feed_assignment_required', 'feed_slot_empty', 'feed_material_changed', 'feed_color_changed', 'feed_unit_missing', 'feed_state_unknown', 'feed_mapping_unsupported', 'restored_from_backup')",
            )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute(
        "UPDATE print_jobs SET hold_reason = 'feed_state_unknown' "
        "WHERE hold_reason = 'restored_from_backup'"
    )
    with _preserve_sqlite_triggers():
        with op.batch_alter_table("print_jobs", schema=None) as batch_op:
            batch_op.drop_constraint(
                batch_op.f("ck_print_jobs_hold_reason_before_restore_values"),
                type_="check",
            )
            batch_op.drop_column("hold_reason_before_restore")
            batch_op.drop_constraint(
                batch_op.f("ck_print_jobs_hold_reason_values"), type_="check"
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_print_jobs_hold_reason_values"),
                "hold_reason IN ('feed_assignment_required', 'feed_slot_empty', 'feed_material_changed', 'feed_color_changed', 'feed_unit_missing', 'feed_state_unknown', 'feed_mapping_unsupported')",
            )
