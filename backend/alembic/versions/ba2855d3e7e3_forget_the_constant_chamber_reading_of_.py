"""forget the constant chamber reading of bambu printers

Bambu printers without a chamber sensor, and newer ones that report it elsewhere,
sent a constant 5 °C that older releases kept as a measurement. A summary whose
peak and mean are both exactly 5 holds that constant, so it becomes unknown.

A print whose printer is no longer known keeps its reading: nothing says it came
from a Bambu printer. The triggers of Statistics queue each repaired print.

Revision ID: ba2855d3e7e3
Revises: 74c685cdd152
Create Date: 2026-12-29 12:13:07.174806

"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "ba2855d3e7e3"
down_revision: Union[str, Sequence[str], None] = "74c685cdd152"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Forget the constant where it stands for a measurement."""
    op.execute(
        "UPDATE print_telemetry_summaries "
        "SET chamber_peak_c = NULL, chamber_mean_c = NULL "
        "WHERE chamber_peak_c = 5 AND chamber_mean_c = 5 AND print_job_id IN ("
        "SELECT print_jobs.id FROM print_jobs "
        "JOIN printers ON printers.id = print_jobs.printer_id "
        "WHERE printers.provider = 'bambu_lan')"
    )


def downgrade() -> None:
    """Keep the repair: the constant was never a measurement."""
