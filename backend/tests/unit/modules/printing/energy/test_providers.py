"""Exact normalization of foreign electrical measurements."""

from decimal import Decimal

import pytest

from app.modules.printing.energy import EnergyError, ErrorCode, SourceUnit
from app.modules.printing.energy.providers import normalize_reading


class TestNormalizeReading:
    @pytest.mark.parametrize(
        ("raw", "unit", "expected"),
        [
            ("400", SourceUnit.WATT_HOUR, 400_000),
            ("0.4", SourceUnit.KILOWATT_HOUR, 400_000),
            (Decimal("0.4"), SourceUnit.KILOWATT, 400_000),
            (0, SourceUnit.WATT, 0),
            (Decimal("0.0015"), SourceUnit.WATT, 2),
            (Decimal("0.0025"), SourceUnit.WATT, 2),
            ("9223372036854775.807", SourceUnit.WATT_HOUR, 2**63 - 1),
        ],
        ids=["Wh", "kWh", "kW", "zero", "half-up-to-even", "half-down-to-even", "max"],
    )
    def test_normalizes_to_integer_milli_units(
        self, raw: object, unit: SourceUnit, expected: int
    ) -> None:
        assert normalize_reading(raw, unit) == expected

    @pytest.mark.parametrize(
        "raw",
        [
            "not a value",
            "-0.0001",
            "Infinity",
            "NaN",
            True,
            None,
            "9223372036854775.808",
        ],
        ids=["text", "negative", "infinity", "nan", "bool", "null", "overflow"],
    )
    def test_refuses_invalid_measurement(self, raw: object) -> None:
        with pytest.raises(EnergyError) as error:
            normalize_reading(raw, SourceUnit.WATT_HOUR)
        assert error.value.code == ErrorCode.INVALID_VALUE
