"""Energy accounting accepts only naive UTC and nonnegative signed 64-bit units."""

from datetime import UTC, datetime

import pytest

from app.modules.printing.energy.units import (
    require_naive_utc,
    require_nonnegative_units,
)


class TestEnergyUnits:
    def test_refuses_aware_clock(self):
        with pytest.raises(ValueError, match="naive UTC"):
            require_naive_utc(datetime(2026, 1, 1, tzinfo=UTC))

    @pytest.mark.parametrize("value", [-1, True, 2**63, 1.5])
    def test_refuses_invalid_quantity(self, value):
        with pytest.raises(ValueError, match="64-bit"):
            require_nonnegative_units(value)

    @pytest.mark.parametrize("value", [0, 2**63 - 1])
    def test_accepts_both_limits(self, value):
        require_nonnegative_units(value)
