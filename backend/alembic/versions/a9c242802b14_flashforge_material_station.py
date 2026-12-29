"""Accept the material station of a Flashforge printer as a slot source.

No stored row changes. A downgrade drops the rows of that source, which the
previous release cannot read.

Revision ID: a9c242802b14
Revises: 1a62715d3821
Create Date: 2026-12-29 12:54:18.776684

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a9c242802b14"
down_revision: Union[str, Sequence[str], None] = "1a62715d3821"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("printer_material_slots", schema=None) as batch_op:
        batch_op.drop_constraint(
            batch_op.f("ck_printer_material_slots_source_values"), type_="check"
        )
        batch_op.create_check_constraint(
            batch_op.f("ck_printer_material_slots_source_values"),
            "source IN ('manual', 'bambu_ams', 'moonraker_spoolman', 'qidi_box', 'creality_cfs', 'snapmaker_u1', 'happy_hare', 'moonraker_lanes', 'flashforge_station')",
        )

    with op.batch_alter_table("printer_tools", schema=None) as batch_op:
        batch_op.drop_constraint(
            batch_op.f("ck_printer_tools_source_values"), type_="check"
        )
        batch_op.create_check_constraint(
            batch_op.f("ck_printer_tools_source_values"),
            "source IN ('manual', 'bambu_ams', 'moonraker_spoolman', 'qidi_box', 'creality_cfs', 'snapmaker_u1', 'happy_hare', 'moonraker_lanes', 'flashforge_station')",
        )


def downgrade() -> None:
    """Downgrade schema."""
    for table in ("printer_material_slots", "printer_tools"):
        op.execute(f"DELETE FROM {table} WHERE source = 'flashforge_station'")
    with op.batch_alter_table("printer_tools", schema=None) as batch_op:
        batch_op.drop_constraint(
            batch_op.f("ck_printer_tools_source_values"), type_="check"
        )
        batch_op.create_check_constraint(
            batch_op.f("ck_printer_tools_source_values"),
            "source IN ('manual', 'bambu_ams', 'moonraker_spoolman', 'qidi_box', 'creality_cfs', 'snapmaker_u1', 'happy_hare', 'moonraker_lanes')",
        )

    with op.batch_alter_table("printer_material_slots", schema=None) as batch_op:
        batch_op.drop_constraint(
            batch_op.f("ck_printer_material_slots_source_values"), type_="check"
        )
        batch_op.create_check_constraint(
            batch_op.f("ck_printer_material_slots_source_values"),
            "source IN ('manual', 'bambu_ams', 'moonraker_spoolman', 'qidi_box', 'creality_cfs', 'snapmaker_u1', 'happy_hare', 'moonraker_lanes')",
        )
