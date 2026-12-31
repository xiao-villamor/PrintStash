"""Telemetry retention accepts only documented durations."""

import pytest
from pydantic import TypeAdapter

from app.core.telemetry_retention import RetentionText


class TestTelemetryRetentionText:
    @pytest.mark.parametrize("value", ["30", "forever ", "٣٠d", "10000d"])
    def test_rejects_an_invalid_duration(self, value):
        with pytest.raises(ValueError, match="use a duration such as 90d or forever"):
            TypeAdapter(RetentionText).validate_python(value)
