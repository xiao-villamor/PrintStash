"""add creality cfs material source

Printers and tools gain ``creality_cfs`` as a recorded source. Existing rows
already hold one of the previous values, so no repair is needed.

Revision ID: af2f6fec2d5c
Revises: 6095e19284ad
Create Date: 2026-12-25 09:16:47.904877

"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "af2f6fec2d5c"
down_revision: Union[str, Sequence[str], None] = "6095e19284ad"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLES = ("printer_material_slots", "printer_tools")
_PREVIOUS = "source IN ('manual', 'bambu_ams', 'moonraker_spoolman', 'qidi_box')"
_VALUES = (
    "source IN ('manual', 'bambu_ams', 'moonraker_spoolman', 'qidi_box', "
    "'creality_cfs')"
)


def _constrain(table: str, values: str) -> None:
    with op.batch_alter_table(table, schema=None) as batch_op:
        batch_op.drop_constraint(batch_op.f(f"ck_{table}_source_values"), type_="check")
        batch_op.create_check_constraint(
            batch_op.f(f"ck_{table}_source_values"), values
        )


def upgrade() -> None:
    """Upgrade schema."""
    for table in _TABLES:
        _constrain(table, _VALUES)


def downgrade() -> None:
    """Downgrade schema."""
    # The previous schema cannot represent a CFS observation. The next printer
    # report recreates it after an upgrade.
    for table in _TABLES:
        op.execute(f"DELETE FROM {table} WHERE source = 'creality_cfs'")
        _constrain(table, _PREVIOUS)
