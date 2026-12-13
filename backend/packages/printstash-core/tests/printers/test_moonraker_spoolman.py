"""Reject partial foreign state before it becomes Moonraker evidence."""

from datetime import UTC, datetime

import pytest

from printstash_core.printers.moonraker_spoolman import (
    InvalidSpoolmanResponse,
    moonraker_instance_id,
    native_spoolman_status,
    spoolman_component,
)


class TestSpoolmanResponse:
    @pytest.mark.parametrize(
        "report",
        [
            pytest.param({"spool_id": 2, "filament_used": float("inf")}, id="infinite"),
            pytest.param({"spool_id": 2, "filament_used": float("nan")}, id="nan"),
            pytest.param({"spool_id": 2, "filament_used": True}, id="boolean"),
            pytest.param({"spool_id": "2", "filament_used": 1.0}, id="string-id"),
            pytest.param({"spool_id": 0, "filament_used": 1.0}, id="zero-id"),
        ],
    )
    def test_rejects_malformed_pending_report(self, report: dict[str, object]) -> None:
        payload = {
            "result": {
                "spoolman_connected": False,
                "spool_id": None,
                "pending_reports": [report],
            }
        }

        with pytest.raises(InvalidSpoolmanResponse):
            native_spoolman_status(payload, datetime.now(UTC))

    def test_rejects_placeholder_instance_identity(self) -> None:
        payload = {
            "result": {
                "namespace": "moonraker",
                "key": "instance_id",
                "value": "0" * 32,
            }
        }

        with pytest.raises(InvalidSpoolmanResponse):
            moonraker_instance_id(payload)

    def test_rejects_malformed_component_name(self) -> None:
        payload = {
            "result": {"components": ["database", "spoolman "], "failed_components": []}
        }

        with pytest.raises(InvalidSpoolmanResponse):
            spoolman_component(payload)
