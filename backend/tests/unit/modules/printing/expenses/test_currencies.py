"""Currency precision is explicit for all posted allocations."""

import pytest

from app.core.errors import OperationError
from app.modules.printing.expenses.currencies import currency_for


class TestCurrencies:
    @pytest.mark.parametrize(("code", "exponent"), [("EUR", 2), ("JPY", 0), ("KWD", 3)])
    def test_minor_precision(self, code: str, exponent: int) -> None:
        assert currency_for(code).exponent == exponent

    def test_refuses_unknown_currency(
        self,
    ) -> None:
        with pytest.raises(OperationError, match="unsupported_settlement_currency"):
            currency_for("XYZ")
