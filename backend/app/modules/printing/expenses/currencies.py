"""Settlement precision for workspace currencies plus three-place dinars."""

from app.core.errors import ErrorKind, OperationError
from app.modules.printing.expenses.money import Currency

_TWO_PLACES = frozenset(
    "USD EUR GBP CAD AUD CNY INR CHF SEK NOK DKK PLN BRL MXN".split()
)


def currency_for(code: str) -> Currency:
    if code in _TWO_PLACES:
        return Currency(code, 2)
    if code == "JPY":
        return Currency(code, 0)
    if code == "KWD":
        return Currency(code, 3)
    raise OperationError(
        "unsupported_settlement_currency", kind=ErrorKind.UNPROCESSABLE
    )
