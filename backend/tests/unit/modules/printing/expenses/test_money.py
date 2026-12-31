"""Money and currency values refuse anything outside their exact range.

Amounts are signed 64-bit micro-units in a three-letter currency, and a
currency's exponent fixes its minor unit between zero and six digits.
"""

from decimal import Decimal

import pytest

from app.modules.printing.expenses.money import Currency, Money


class TestMoney:
    @pytest.mark.parametrize("currency", ["eur", "EURO", ""])
    def test_refuses_a_malformed_currency(self, currency: str) -> None:
        with pytest.raises(ValueError, match="three-letter"):
            Money(currency, 0)

    @pytest.mark.parametrize("amount", ["Infinity", "NaN"])
    def test_refuses_a_non_finite_amount(self, amount: str) -> None:
        with pytest.raises(ValueError, match="64-bit"):
            Money.from_decimal("EUR", Decimal(amount))

    def test_refuses_an_amount_beyond_decimal_precision(self) -> None:
        with pytest.raises(ValueError, match="64-bit"):
            Money.from_decimal("EUR", Decimal("1e30"))

    def test_refuses_another_currency(self) -> None:
        with pytest.raises(ValueError, match="differs"):
            Money("USD", 1).require_currency("EUR")


class TestCurrency:
    def test_refuses_a_malformed_code(self) -> None:
        with pytest.raises(ValueError, match="three-letter"):
            Currency("eu", 2)

    @pytest.mark.parametrize("exponent", [-1, 7, True])
    def test_refuses_an_exponent_outside_six_digits(self, exponent: int) -> None:
        with pytest.raises(ValueError, match="between zero and six"):
            Currency("EUR", exponent)

    def test_rounds_to_the_minor_unit_half_up(self) -> None:
        eur = Currency("EUR", 2)

        assert eur.minor_units(Money("EUR", 5_000)) == 1
        assert eur.rounding_adjustment_micros(Money("EUR", 5_000)) == 5_000
