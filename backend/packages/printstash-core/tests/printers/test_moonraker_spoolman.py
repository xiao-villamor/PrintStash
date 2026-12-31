"""Reject partial foreign state before it becomes Moonraker evidence."""

from datetime import UTC, datetime
from uuid import UUID

import pytest

from printstash_core.printers.moonraker_spoolman import (
    InvalidSpoolmanResponse,
    SpoolmanComponentState,
    SpoolmanNativeStatus,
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


NOW = datetime(2026, 12, 14, tzinfo=UTC)


def _status(**result: object) -> dict[str, object]:
    return {"result": {"spoolman_connected": True, "pending_reports": [], **result}}


class TestEnvelope:
    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param({"error": {"code": 500}, "result": {}}, id="error"),
            pytest.param({"result": []}, id="non-mapping-result"),
            pytest.param({}, id="no-result"),
        ],
    )
    def test_rejects_a_response_without_a_result(
        self, payload: dict[str, object]
    ) -> None:
        with pytest.raises(InvalidSpoolmanResponse):
            spoolman_component(payload)


class TestComponentState:
    @pytest.mark.parametrize(
        ("components", "failed", "state"),
        [
            pytest.param(
                ["database", "spoolman"], [], SpoolmanComponentState.LOADED, id="loaded"
            ),
            pytest.param(["database"], [], SpoolmanComponentState.ABSENT, id="absent"),
            pytest.param(
                ["database"], ["spoolman"], SpoolmanComponentState.FAILED, id="failed"
            ),
            pytest.param(
                ["database", "Spoolman"],
                [],
                SpoolmanComponentState.INCONSISTENT,
                id="case-variant",
            ),
            pytest.param(
                ["spoolman"],
                ["database"],
                SpoolmanComponentState.INCONSISTENT,
                id="database-failed",
            ),
        ],
    )
    def test_classifies_the_component_lists(
        self, components: list[str], failed: list[str], state: SpoolmanComponentState
    ) -> None:
        payload = {"result": {"components": components, "failed_components": failed}}
        assert spoolman_component(payload) is state

    @pytest.mark.parametrize(
        ("components", "failed"),
        [
            pytest.param(["spoolman"], [], id="no-database"),
            pytest.param(["database", "database"], [], id="duplicate"),
            pytest.param("database", [], id="not-a-list"),
            pytest.param(["database"], None, id="no-failed-list"),
            pytest.param(["database", ""], [], id="empty-name"),
        ],
    )
    def test_rejects_component_lists_it_cannot_trust(
        self, components: object, failed: object
    ) -> None:
        payload = {"result": {"components": components, "failed_components": failed}}
        with pytest.raises(InvalidSpoolmanResponse):
            spoolman_component(payload)


class TestNativeStatus:
    def test_reads_the_full_tracking_state(self) -> None:
        payload = _status(
            spool_id=7,
            pending_reports=[
                {"spool_id": 2, "filament_used": 1.5},
                {"spool_id": 3, "filament_used": 4},
            ],
        )
        assert native_spoolman_status(payload, NOW) == SpoolmanNativeStatus(
            NOW, True, 7, frozenset({2, 3})
        )

    def test_reads_no_active_spool(self) -> None:
        status = native_spoolman_status(_status(spool_id=None), NOW)
        assert status.active_spool_id is None
        assert status.pending_spool_ids == frozenset()

    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param(_status(spool_id=1, spoolman_connected="yes"), id="connected"),
            pytest.param(_status(spool_id=1, pending_reports={}), id="pending"),
            pytest.param(_status(), id="no-spool-id"),
            pytest.param(_status(spool_id=-1), id="negative-active"),
            pytest.param(_status(spool_id=True), id="boolean-active"),
            pytest.param(_status(spool_id=1, pending_reports=[3]), id="report-shape"),
            pytest.param(
                _status(
                    spool_id=1, pending_reports=[{"spool_id": 2, "filament_used": 0}]
                ),
                id="zero-used",
            ),
            pytest.param(
                _status(
                    spool_id=1,
                    pending_reports=[
                        {"spool_id": 2, "filament_used": 1.0},
                        {"spool_id": 2, "filament_used": 2.0},
                    ],
                ),
                id="duplicate-report",
            ),
        ],
    )
    def test_rejects_status_it_cannot_trust(self, payload: dict[str, object]) -> None:
        with pytest.raises(InvalidSpoolmanResponse):
            native_spoolman_status(payload, NOW)


class TestInstanceIdentity:
    def test_reads_the_moonraker_instance_id(self) -> None:
        value = "0123456789abcdef0123456789ABCDEF"
        payload = {
            "result": {"namespace": "moonraker", "key": "instance_id", "value": value}
        }
        assert moonraker_instance_id(payload) == UUID(hex=value)

    @pytest.mark.parametrize(
        "result",
        [
            pytest.param(
                {"namespace": "other", "key": "instance_id", "value": "a" * 32},
                id="namespace",
            ),
            pytest.param(
                {"namespace": "moonraker", "key": "other", "value": "a" * 32}, id="key"
            ),
            pytest.param(
                {"namespace": "moonraker", "key": "instance_id", "value": 1}, id="type"
            ),
            pytest.param(
                {"namespace": "moonraker", "key": "instance_id", "value": "g" * 32},
                id="not-hex",
            ),
        ],
    )
    def test_rejects_another_identity(self, result: dict[str, object]) -> None:
        with pytest.raises(InvalidSpoolmanResponse):
            moonraker_instance_id({"result": result})
