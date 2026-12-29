"""Remember the start options chosen for a print until its printer starts it.

A row holds one option a person turned on or off. A missing row leaves the option
to the printer, so existing jobs start as before. A downgrade drops the choices,
and queued jobs start as the printer decides.

Revision ID: 43d33c8cad03
Revises: af7786d70197
Create Date: 2026-12-29 02:04:54.078417

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = '43d33c8cad03'
down_revision: Union[str, Sequence[str], None] = 'af7786d70197'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('print_job_start_options',
    sa.Column('job_id', sa.Integer(), nullable=False),
    sa.Column('option', sa.Text(), nullable=False),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.CheckConstraint("option IN ('bed_levelling', 'flow_calibration', 'timelapse', 'first_layer_inspection')", name=op.f('ck_print_job_start_options_option_values')),
    sa.ForeignKeyConstraint(['job_id'], ['print_jobs.id'], name=op.f('fk_print_job_start_options_job_id_print_jobs'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('job_id', 'option', name=op.f('pk_print_job_start_options'))
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('print_job_start_options')
