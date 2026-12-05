"""validate notification event names as text

Revision ID: 447f311f7ae8
Revises: 67daeb9a44f5
Create Date: 2026-12-05 03:15:22.307391

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "447f311f7ae8"
down_revision: Union[str, Sequence[str], None] = "67daeb9a44f5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# PostgreSQL installations from before this revision used a native enum. Its
# labels are kept for downgrades, including from a fresh current installation.
_LEGACY_EVENT_TYPE = sa.Enum(
    "PRINT_COMPLETED",
    "PRINT_FAILED",
    "PRINT_CANCELLED",
    "PRINTER_OFFLINE",
    "STORAGE_REGRESSION",
    "STORAGE_RECOVERY",
    "STORAGE_AUDIT_FAILED",
    "STORAGE_AUDIT_CANCELLED",
    "STORAGE_AUDIT_OVERDUE",
    "STORAGE_REPAIR_FAILED",
    "VAULT_MIGRATION",
    name="notificationeventtype",
)


def upgrade() -> None:
    """Store the stable event values before enforcing their closed set."""
    with op.batch_alter_table("notification_deliveries") as batch_op:
        batch_op.alter_column(
            "event_type",
            existing_type=sa.VARCHAR(length=23),
            type_=sa.Text(),
            existing_nullable=False,
            postgresql_using="event_type::text",
        )
    op.execute("UPDATE notification_deliveries SET event_type = lower(event_type)")
    with op.batch_alter_table("notification_deliveries") as batch_op:
        batch_op.create_check_constraint(
            batch_op.f("ck_notification_deliveries_event_type_values"),
            "event_type IN ('print_completed', 'print_failed', 'print_cancelled', 'printer_offline', "
            "'storage_regression', 'storage_recovery', 'storage_audit_failed', 'storage_audit_cancelled', "
            "'storage_audit_overdue', 'storage_repair_failed', 'analytics_insight', 'vault_migration')",
        )


def downgrade() -> None:
    """Keep legacy deliveries and restore the old spelling and type."""
    op.execute(
        "DELETE FROM notification_deliveries WHERE event_type = 'analytics_insight'"
    )
    with op.batch_alter_table("notification_deliveries") as batch_op:
        batch_op.drop_constraint(
            batch_op.f("ck_notification_deliveries_event_type_values"), type_="check"
        )
    op.execute("UPDATE notification_deliveries SET event_type = upper(event_type)")
    _LEGACY_EVENT_TYPE.create(op.get_bind(), checkfirst=True)
    with op.batch_alter_table("notification_deliveries") as batch_op:
        batch_op.alter_column(
            "event_type",
            existing_type=sa.Text(),
            type_=_LEGACY_EVENT_TYPE,
            existing_nullable=False,
            postgresql_using="event_type::notificationeventtype",
        )
