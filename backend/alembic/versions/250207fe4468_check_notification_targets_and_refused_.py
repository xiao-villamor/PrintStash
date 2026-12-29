"""Store notification targets as checked text and admit refused deliveries.

``notification_channels.target`` was a native enum on PostgreSQL and an unchecked
``VARCHAR`` on SQLite, both holding member names. It becomes text holding the
stored value, limited to the known targets, which now include Bark and the WeCom,
Feishu and DingTalk robots. ``refused`` records an answer that arrived but said no.

A downgrade removes the channels the previous release cannot send to, with their
deliveries and insight subscriptions, and records a refusal as ``transport``.

Revision ID: 250207fe4468
Revises: af7786d70197
Create Date: 2026-12-29 00:02:21.129106

"""

from contextlib import contextmanager
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "250207fe4468"
down_revision: Union[str, Sequence[str], None] = "af7786d70197"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Kept for downgrades: installations on PostgreSQL stored the target in this type.
_LEGACY_TARGET = sa.Enum(
    "WEBHOOK", "DISCORD", "TELEGRAM", "NTFY", name="notificationtarget"
)
_ADDED = "('bark', 'wecom', 'feishu', 'dingtalk')"


@contextmanager
def _preserve_sqlite_triggers():
    """Keep every trigger across the SQLite table rebuilds."""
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
        with op.batch_alter_table("notification_channels", schema=None) as batch_op:
            batch_op.alter_column(
                "target",
                existing_type=sa.VARCHAR(length=8),
                type_=sa.Text(),
                existing_nullable=False,
                postgresql_using="target::text",
            )
        op.execute("UPDATE notification_channels SET target = lower(target)")
        with op.batch_alter_table("notification_channels", schema=None) as batch_op:
            batch_op.drop_constraint(
                batch_op.f("ck_notification_channels_last_failure_values"),
                type_="check",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_notification_channels_last_failure_values"),
                "last_failure IN ('render_failed', 'blocked_host', 'http', 'refused', 'timeout', 'unreachable', 'transport', 'cancelled', 'insight_subscription_withdrawn')",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_notification_channels_target_values"),
                "target IN ('webhook', 'discord', 'telegram', 'ntfy', 'bark', 'wecom', 'feishu', 'dingtalk')",
            )

        with op.batch_alter_table("notification_deliveries", schema=None) as batch_op:
            batch_op.drop_constraint(
                batch_op.f("ck_notification_deliveries_last_failure_values"),
                type_="check",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_notification_deliveries_last_failure_values"),
                "last_failure IN ('render_failed', 'blocked_host', 'http', 'refused', 'timeout', 'unreachable', 'transport', 'cancelled', 'insight_subscription_withdrawn')",
            )


def downgrade() -> None:
    """Downgrade schema."""
    for table in ("insight_subscriptions", "notification_deliveries"):
        op.execute(
            f"DELETE FROM {table} WHERE channel_id IN "
            f"(SELECT id FROM notification_channels WHERE target IN {_ADDED})"
        )
    op.execute(f"DELETE FROM notification_channels WHERE target IN {_ADDED}")
    for table in ("notification_channels", "notification_deliveries"):
        op.execute(
            f"UPDATE {table} SET last_failure = 'transport' "
            "WHERE last_failure = 'refused'"
        )
    with _preserve_sqlite_triggers():
        with op.batch_alter_table("notification_deliveries", schema=None) as batch_op:
            batch_op.drop_constraint(
                batch_op.f("ck_notification_deliveries_last_failure_values"),
                type_="check",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_notification_deliveries_last_failure_values"),
                "last_failure IN ('render_failed', 'blocked_host', 'http', 'timeout', 'unreachable', 'transport', 'cancelled', 'insight_subscription_withdrawn')",
            )

        with op.batch_alter_table("notification_channels", schema=None) as batch_op:
            batch_op.drop_constraint(
                batch_op.f("ck_notification_channels_target_values"), type_="check"
            )
            batch_op.drop_constraint(
                batch_op.f("ck_notification_channels_last_failure_values"),
                type_="check",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_notification_channels_last_failure_values"),
                "last_failure IN ('render_failed', 'blocked_host', 'http', 'timeout', 'unreachable', 'transport', 'cancelled', 'insight_subscription_withdrawn')",
            )
        op.execute("UPDATE notification_channels SET target = upper(target)")
        _LEGACY_TARGET.create(op.get_bind(), checkfirst=True)
        with op.batch_alter_table("notification_channels", schema=None) as batch_op:
            batch_op.alter_column(
                "target",
                existing_type=sa.Text(),
                type_=_LEGACY_TARGET,
                existing_nullable=False,
                postgresql_using="target::notificationtarget",
            )
