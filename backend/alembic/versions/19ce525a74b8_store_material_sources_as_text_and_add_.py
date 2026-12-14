"""store material sources as text and add qidi box

Revision ID: 19ce525a74b8
Revises: 76f146557fe9
Create Date: 2026-12-14 14:02:22.217258

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "19ce525a74b8"
down_revision: Union[str, Sequence[str], None] = "76f146557fe9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLES = ("printer_material_slots", "printer_tools")
_LEGACY = sa.Enum("MANUAL", "BAMBU_AMS", "MOONRAKER_SPOOLMAN", name="materialsource")
_VALUES = "source IN ('manual', 'bambu_ams', 'moonraker_spoolman', 'qidi_box')"


def upgrade() -> None:
    """Upgrade schema."""
    # The native enum stored member names. EnumText stores member values, so
    # the rows are repaired between the type change and the new constraint.
    for table in _TABLES:
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.alter_column(
                "source",
                existing_type=_LEGACY,
                server_default=None,
                type_=sa.Text(),
                existing_nullable=False,
                postgresql_using="source::text",
            )
        op.execute(f"UPDATE {table} SET source = lower(source)")
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.alter_column(
                "source",
                existing_type=sa.Text(),
                server_default="manual",
                existing_nullable=False,
            )
            batch_op.create_check_constraint(
                batch_op.f(f"ck_{table}_source_values"), _VALUES
            )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TYPE IF EXISTS materialsource")


def downgrade() -> None:
    """Downgrade schema."""
    # The previous schema cannot represent a QIDI Box observation. The next
    # printer report recreates it after an upgrade.
    postgres = op.get_bind().dialect.name == "postgresql"
    if postgres:
        _LEGACY.create(op.get_bind(), checkfirst=True)
    for table in _TABLES:
        op.execute(f"DELETE FROM {table} WHERE source = 'qidi_box'")
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.drop_constraint(
                batch_op.f(f"ck_{table}_source_values"), type_="check"
            )
            batch_op.alter_column(
                "source",
                existing_type=sa.Text(),
                server_default=None,
                existing_nullable=False,
            )
        op.execute(f"UPDATE {table} SET source = upper(source)")
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.alter_column(
                "source",
                existing_type=sa.Text(),
                server_default=sa.text("'MANUAL'"),
                type_=_LEGACY,
                existing_nullable=False,
                postgresql_using="source::materialsource",
            )
