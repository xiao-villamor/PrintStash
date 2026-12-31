"""Stored dates retain their Python representation while API clients receive UTC."""

from datetime import UTC, datetime

import pytest
from pydantic import TypeAdapter, ValidationError

from app.schemas.instants import StoredUtcInstant, UtcInstant


class TestUtcInstant:
    @pytest.mark.parametrize(
        "value",
        [
            "2026-03-01T00:15:00.123456",
            "2026-03-01T00:15:00.123456Z",
            "2026-03-01T02:15:00.123456+02:00",
            "2026-02-28T20:45:00.123456-03:30",
        ],
    )
    def test_serializes_the_instant_without_changing_python_values(self, value):
        instant = datetime.fromisoformat(value)
        adapter = TypeAdapter(UtcInstant)
        validated = adapter.validate_python(instant)

        assert adapter.dump_python(validated).isoformat() == instant.isoformat()
        assert adapter.dump_json(validated) == b'"2026-03-01T00:15:00.123456Z"'

    def test_keeps_the_storage_constraint(self):
        adapter = TypeAdapter(StoredUtcInstant)
        naive = datetime(2026, 3, 1)

        assert (
            adapter.dump_json(adapter.validate_python(naive))
            == b'"2026-03-01T00:00:00Z"'
        )
        with pytest.raises(ValidationError, match="timezone_naive"):
            adapter.validate_python(naive.replace(tzinfo=UTC))

    def test_preserves_an_absent_instant(self):
        assert TypeAdapter(UtcInstant | None).dump_json(None) == b"null"
