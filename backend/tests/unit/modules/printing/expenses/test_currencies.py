import pytest

from app.core.errors import OperationError
from app.modules.printing.expenses.currencies import currency_for


@pytest.mark.parametrize(("code", "exponent"), [("EUR", 2), ("JPY", 0), ("KWD", 3)])
def test_minor_precision(code: str, exponent: int) -> None:
    assert currency_for(code).exponent == exponent


def test_refuses_unknown_currency() -> None:
    with pytest.raises(OperationError, match="unsupported_settlement_currency"):
        currency_for("XYZ")
