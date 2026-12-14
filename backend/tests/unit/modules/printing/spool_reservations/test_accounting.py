"""A job without a selected spool target never enters stock accounting.

Such a job holds no stock attempt, so the accounting reads and writes return
before taking the stock lock or touching the session.
"""

from app.db.models import PrintJob
from app.modules.printing.spool_reservations import accounting


class TestUntargetedJob:
    def test_has_no_resolved_accounting(self) -> None:
        job = PrintJob(id=1)

        assert accounting.accounting_resolved(None, job) is False  # pyright: ignore[reportArgumentType]

    def test_terminal_state_stages_nothing(self) -> None:
        job = PrintJob(id=1)

        assert accounting.stage_terminal(None, job) is None  # pyright: ignore[reportArgumentType]
