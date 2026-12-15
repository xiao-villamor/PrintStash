"""A job without a selected spool target never enters stock accounting.

Such a job holds no stock attempt, so the accounting reads and writes return
before taking the stock lock or touching the session.
"""

from types import SimpleNamespace

from app.modules.printing.spool_reservations import accounting


class TestUntargetedJob:
    def test_has_no_resolved_accounting(self) -> None:
        job = SimpleNamespace(id=1, spool_selection_target=None)

        assert accounting.accounting_resolved(None, job) is False  # pyright: ignore[reportArgumentType]

    def test_terminal_state_stages_nothing(self) -> None:
        job = SimpleNamespace(id=1, spool_selection_target=None)

        assert accounting.stage_terminal(None, job) is None  # pyright: ignore[reportArgumentType]
