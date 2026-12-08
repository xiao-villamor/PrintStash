"""store notification failures as codes [confirmed data-dropping, not a rename: notification_channels.last_error, notification_deliveries.last_error]

``last_error`` held the receiver's own text (exception strings and up to 200
characters of the HTTP response body), which can echo webhook URLs or tokens,
and it was shown to administrators verbatim. It becomes a closed
``last_failure`` code plus ``last_failure_http_status``; the text goes to the
server log only.

Existing values are classified where their old format names the failure
(``HTTP <status>: …``, ``blocked: …``, ``cancelled``,
``insight_subscription_withdrawn``). Free-form exception text cannot be
classified, so those rows keep their failed status without a reason.

The same rebuild makes ``events_json`` and ``context_json`` NOT NULL. The
dispatcher read a NULL as ``[]`` and ``{}``, so those values are backfilled
first. Rebuilding ``notification_channels`` on SQLite drops its edit trigger,
so the notification edit contract is reinstalled afterwards.

Revision ID: f11edbbc54ed
Revises: 71d58707672e
Create Date: 2026-12-08 03:30:34.865453

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op
from app.db import notification_edit_contracts_v1

# revision identifiers, used by Alembic.
revision: str = "f11edbbc54ed"
down_revision: Union[str, Sequence[str], None] = "71d58707672e"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_FAILURES = (
    "last_failure IN ('render_failed', 'blocked_host', 'http', 'timeout', "
    "'unreachable', 'transport', 'cancelled', 'insight_subscription_withdrawn')"
)
_REQUIRED_JSON = {
    "notification_channels": ("events_json", "[]"),
    "notification_deliveries": ("context_json", "{}"),
}


def upgrade() -> None:
    """Classify stored failures, then drop the free-text column."""
    connection = op.get_bind()
    notification_edit_contracts_v1.uninstall(connection)
    for table, (column, empty) in _REQUIRED_JSON.items():
        op.execute(
            sa.text(
                f"UPDATE {table} SET {column} = :empty WHERE {column} IS NULL"
            ).bindparams(empty=empty)
        )
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.add_column(sa.Column("last_failure", sa.Text(), nullable=True))
            batch_op.add_column(
                sa.Column("last_failure_http_status", sa.Integer(), nullable=True)
            )
            batch_op.alter_column(column, existing_type=sa.TEXT(), nullable=False)
            batch_op.create_check_constraint(
                batch_op.f(f"ck_{table}_last_failure_values"), _FAILURES
            )
        op.execute(
            sa.text(f"""
                UPDATE {table} SET
                    last_failure = CASE
                        WHEN last_error IN ('cancelled', 'insight_subscription_withdrawn')
                            THEN last_error
                        WHEN last_error LIKE 'HTTP %' THEN 'http'
                        WHEN last_error LIKE 'blocked:%' THEN 'blocked_host'
                    END,
                    last_failure_http_status = CASE
                        WHEN last_error LIKE 'HTTP ___:%'
                            THEN CAST(SUBSTR(last_error, 6, 3) AS INTEGER)
                    END
                WHERE last_error IS NOT NULL
            """)
        )
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.drop_column("last_error")
    notification_edit_contracts_v1.install(connection)


def downgrade() -> None:
    """Restore ``last_error`` from the stored code."""
    connection = op.get_bind()
    notification_edit_contracts_v1.uninstall(connection)
    for table, (column, _empty) in reversed(_REQUIRED_JSON.items()):
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.add_column(
                sa.Column("last_error", sa.VARCHAR(length=1024), nullable=True)
            )
        op.execute(
            sa.text(f"""
                UPDATE {table} SET last_error = CASE
                    WHEN last_failure_http_status IS NOT NULL
                        THEN 'HTTP ' || CAST(last_failure_http_status AS VARCHAR(3))
                    ELSE last_failure
                END
                WHERE last_failure IS NOT NULL
            """)
        )
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.drop_constraint(
                batch_op.f(f"ck_{table}_last_failure_values"), type_="check"
            )
            batch_op.alter_column(column, existing_type=sa.TEXT(), nullable=True)
            batch_op.drop_column("last_failure_http_status")
            batch_op.drop_column("last_failure")
    notification_edit_contracts_v1.install(connection)
