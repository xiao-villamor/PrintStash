"""Let a queued print wait for a start time.

``print_jobs`` gains what was asked for, the earliest start and the latest one.
Existing jobs keep all three empty, which means as soon as possible. A downgrade
must not let a job that waits for its hour start at once, so it holds that job as
``feed_state_unknown``, which the previous release holds as well.

Revision ID: 70f203d23223
Revises: 39a518949a92
Create Date: 2026-12-28 14:54:18.855375

"""

from contextlib import contextmanager
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "70f203d23223"
down_revision: Union[str, Sequence[str], None] = "39a518949a92"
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
            batch_op.add_column(sa.Column("start_mode", sa.Text(), nullable=True))
            batch_op.add_column(
                sa.Column("scheduled_start_at", sa.DateTime(), nullable=True)
            )
            batch_op.add_column(
                sa.Column("latest_start_at", sa.DateTime(), nullable=True)
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_print_jobs_cheapest_has_latest_start"),
                "(start_mode IS NOT NULL AND start_mode = 'cheapest') = (latest_start_at IS NOT NULL)",
            )
            batch_op.drop_constraint(
                batch_op.f("ck_print_jobs_hold_reason_before_restore_values"),
                type_="check",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_print_jobs_hold_reason_before_restore_values"),
                "hold_reason_before_restore IN ('feed_assignment_required', 'feed_slot_empty', 'feed_material_changed', 'feed_color_changed', 'feed_unit_missing', 'feed_state_unknown', 'feed_mapping_unsupported', 'start_window_missed')",
            )
            batch_op.drop_constraint(
                batch_op.f("ck_print_jobs_hold_reason_values"), type_="check"
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_print_jobs_hold_reason_values"),
                "hold_reason IN ('feed_assignment_required', 'feed_slot_empty', 'feed_material_changed', 'feed_color_changed', 'feed_unit_missing', 'feed_state_unknown', 'feed_mapping_unsupported', 'restored_from_backup', 'start_window_missed')",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_print_jobs_start_before_latest"),
                "latest_start_at IS NULL OR latest_start_at >= scheduled_start_at",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_print_jobs_start_mode_has_time"),
                "(start_mode IS NULL) = (scheduled_start_at IS NULL)",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_print_jobs_start_mode_values"),
                "start_mode IN ('at_time', 'cheapest')",
            )
            batch_op.create_index(
                "ix_print_jobs_scheduled_start",
                ["scheduled_start_at"],
                unique=False,
                sqlite_where=sa.text(
                    "state = 'QUEUED' AND scheduled_start_at IS NOT NULL"
                ),
                postgresql_where=sa.text(
                    "state = 'QUEUED' AND scheduled_start_at IS NOT NULL"
                ),
            )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute(
        "UPDATE print_jobs SET hold_reason = 'feed_state_unknown' "
        "WHERE hold_reason = 'start_window_missed' "
        "OR (state = 'QUEUED' AND start_mode IS NOT NULL AND hold_reason IS NULL)"
    )
    op.execute(
        "UPDATE print_jobs SET hold_reason_before_restore = 'feed_state_unknown' "
        "WHERE hold_reason_before_restore = 'start_window_missed'"
    )
    with _preserve_sqlite_triggers():
        with op.batch_alter_table("print_jobs", schema=None) as batch_op:
            batch_op.drop_index(
                "ix_print_jobs_scheduled_start",
                sqlite_where=sa.text(
                    "state = 'QUEUED' AND scheduled_start_at IS NOT NULL"
                ),
                postgresql_where=sa.text(
                    "state = 'QUEUED' AND scheduled_start_at IS NOT NULL"
                ),
            )
            batch_op.drop_constraint(
                batch_op.f("ck_print_jobs_start_mode_values"), type_="check"
            )
            batch_op.drop_constraint(
                batch_op.f("ck_print_jobs_start_mode_has_time"), type_="check"
            )
            batch_op.drop_constraint(
                batch_op.f("ck_print_jobs_start_before_latest"), type_="check"
            )
            batch_op.drop_constraint(
                batch_op.f("ck_print_jobs_hold_reason_values"), type_="check"
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_print_jobs_hold_reason_values"),
                "hold_reason IN ('feed_assignment_required', 'feed_slot_empty', 'feed_material_changed', 'feed_color_changed', 'feed_unit_missing', 'feed_state_unknown', 'feed_mapping_unsupported', 'restored_from_backup')",
            )
            batch_op.drop_constraint(
                batch_op.f("ck_print_jobs_hold_reason_before_restore_values"),
                type_="check",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_print_jobs_hold_reason_before_restore_values"),
                "hold_reason_before_restore IN ('feed_assignment_required', 'feed_slot_empty', 'feed_material_changed', 'feed_color_changed', 'feed_unit_missing', 'feed_state_unknown', 'feed_mapping_unsupported')",
            )
            batch_op.drop_constraint(
                batch_op.f("ck_print_jobs_cheapest_has_latest_start"), type_="check"
            )
            batch_op.drop_column("latest_start_at")
            batch_op.drop_column("scheduled_start_at")
            batch_op.drop_column("start_mode")
