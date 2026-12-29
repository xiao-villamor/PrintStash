"""Record what a slot's state rests on, and the slots of more material stations.

A slot gains ``presence_basis``. Slots a person entered are declared; what a
printer reported before is unknown until its next report. Slots and tools accept
the Snapmaker U1, Happy Hare and Moonraker lanes as sources. A downgrade drops
the rows of those sources, which the previous release cannot read.

Revision ID: 1a62715d3821
Revises: 74c685cdd152
Create Date: 2026-12-29 12:29:46.329913

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "1a62715d3821"
down_revision: Union[str, Sequence[str], None] = "74c685cdd152"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("printer_material_slots", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "presence_basis", sa.Text(), server_default="unknown", nullable=False
            )
        )
        batch_op.create_check_constraint(
            batch_op.f("ck_printer_material_slots_presence_basis_values"),
            "presence_basis IN ('sensor', 'tag', 'declared', 'unknown')",
        )
        batch_op.drop_constraint(
            batch_op.f("ck_printer_material_slots_source_values"), type_="check"
        )
        batch_op.create_check_constraint(
            batch_op.f("ck_printer_material_slots_source_values"),
            "source IN ('manual', 'bambu_ams', 'moonraker_spoolman', 'qidi_box', 'creality_cfs', 'snapmaker_u1', 'happy_hare', 'moonraker_lanes')",
        )

    with op.batch_alter_table("printer_tools", schema=None) as batch_op:
        batch_op.drop_constraint(
            batch_op.f("ck_printer_tools_source_values"), type_="check"
        )
        batch_op.create_check_constraint(
            batch_op.f("ck_printer_tools_source_values"),
            "source IN ('manual', 'bambu_ams', 'moonraker_spoolman', 'qidi_box', 'creality_cfs', 'snapmaker_u1', 'happy_hare', 'moonraker_lanes')",
        )

    op.execute(
        "UPDATE printer_material_slots SET presence_basis = 'declared' "
        "WHERE source = 'manual'"
    )


def downgrade() -> None:
    """Downgrade schema."""
    for table in ("printer_material_slots", "printer_tools"):
        op.execute(
            f"DELETE FROM {table} "
            "WHERE source IN ('snapmaker_u1', 'happy_hare', 'moonraker_lanes')"
        )
    with op.batch_alter_table("printer_tools", schema=None) as batch_op:
        batch_op.drop_constraint(
            batch_op.f("ck_printer_tools_source_values"), type_="check"
        )
        batch_op.create_check_constraint(
            batch_op.f("ck_printer_tools_source_values"),
            "source IN ('manual', 'bambu_ams', 'moonraker_spoolman', 'qidi_box', 'creality_cfs')",
        )

    with op.batch_alter_table("printer_material_slots", schema=None) as batch_op:
        batch_op.drop_constraint(
            batch_op.f("ck_printer_material_slots_source_values"), type_="check"
        )
        batch_op.create_check_constraint(
            batch_op.f("ck_printer_material_slots_source_values"),
            "source IN ('manual', 'bambu_ams', 'moonraker_spoolman', 'qidi_box', 'creality_cfs')",
        )
        batch_op.drop_constraint(
            batch_op.f("ck_printer_material_slots_presence_basis_values"), type_="check"
        )
        batch_op.drop_column("presence_basis")
