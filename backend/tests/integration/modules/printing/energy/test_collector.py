"""Provider calls preserve selection, identity and evidence timing."""

from datetime import timedelta

import pytest

from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models.energy import EnergyProvider as StoredProvider
from app.db.models.energy import Quantity
from app.modules.printing.energy import (
    EnergyError,
    EnergyProvider,
    ErrorCode,
    HomeAssistantCandidate,
    HomeAssistantSelection,
    MeterReading,
    ReadingQuality,
    SensorSemantics,
    ShellyDevice,
    ShellyOutlet,
    ShellySelection,
    SourceIdentity,
    SourceUnit,
    collector,
)
from app.schemas.energy import ProbeRequest

HA = collector.Target(
    StoredProvider.HOME_ASSISTANT, "https://meter.invalid", "fake", False
)
SHELLY = collector.Target(StoredProvider.SHELLY, "https://meter.invalid", None, False)


def _ha_reading(entity: str, unit: SourceUnit, value: int) -> MeterReading:
    now = utcnow()
    semantics = (
        SensorSemantics.INSTANTANEOUS
        if unit in (SourceUnit.WATT, SourceUnit.KILOWATT)
        else SensorSemantics.TOTAL_INCREASING
    )
    return MeterReading(
        SourceIdentity(
            EnergyProvider.HOME_ASSISTANT, "ha-device", entity, unit, semantics
        ),
        value,
        ReadingQuality.REPORTED,
        now,
        now.isoformat(),
        now,
        now,
    )


class TestCollector:
    def test_probe_projects_selected_sensors(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[HomeAssistantSelection] = []
        reading_value = 0

        async def read(_client, selection: HomeAssistantSelection) -> MeterReading:
            seen.append(selection)
            unit = (
                SourceUnit.WATT
                if selection.entity_id == "sensor.power"
                else SourceUnit.KILOWATT_HOUR
            )
            return _ha_reading(selection.entity_id, unit, reading_value)

        monkeypatch.setattr(collector.HomeAssistantClient, "read", read)
        selection = ProbeRequest(
            version=1,
            physical_id="bench",
            energy_entity="sensor.total",
            power_entity="sensor.power",
        )
        result = collector.collect(HA, selection, authorized=lambda: True)
        reading_value = 400000
        rotated = collector.Target(
            StoredProvider.HOME_ASSISTANT, "https://meter.invalid", "replacement", False
        )
        second = collector.collect(rotated, selection, authorized=lambda: True)
        assert [item.entity_id for item in seen] == ["sensor.total", "sensor.power"] * 2
        assert [
            (sensor.entity_id, sensor.quantity, sensor.unit, sensor.value)
            for sensor in result.evidence.sensors
        ] == [
            ("sensor.total", Quantity.ENERGY, "kWh", 0),
            ("sensor.power", Quantity.POWER, "W", 0),
        ]
        assert result.evidence.fingerprint
        assert second.evidence.fingerprint == result.evidence.fingerprint
        assert second.evidence.sensors[0].value == 400000

    def test_discovery_cannot_supply_a_binding_fingerprint(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def discover(
            _client, *, max_age: timedelta
        ) -> tuple[HomeAssistantCandidate, ...]:
            preview = _ha_reading("sensor.energy", SourceUnit.WATT_HOUR, 6000)
            return (
                HomeAssistantCandidate("sensor.energy", "Workshop", preview, False),
            )

        monkeypatch.setattr(collector.HomeAssistantClient, "discover", discover)
        evidence = collector.collect(
            HA, ProbeRequest(version=1), authorized=lambda: True
        ).evidence
        assert evidence.fingerprint is None
        assert evidence.sensors[0].entity_id == "sensor.energy"

    def test_rejects_quantity_mismatch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def read(_client, selection: HomeAssistantSelection) -> MeterReading:
            return _ha_reading(selection.entity_id, SourceUnit.KILOWATT_HOUR, 1000)

        monkeypatch.setattr(collector.HomeAssistantClient, "read", read)
        selection = ProbeRequest(
            version=1, physical_id="bench", power_entity="sensor.energy"
        )
        with pytest.raises(EnergyError) as raised:
            collector.collect(HA, selection, authorized=lambda: True)
        assert raised.value.code == ErrorCode.INCOMPATIBLE_SENSOR

    def test_shelly_identity_survives_address_change(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        device = ShellyDevice("shelly-1", "model1", 2)

        async def discover(
            _client, channels: tuple[int, ...]
        ) -> tuple[ShellyOutlet, ...]:
            (output,) = channels
            now = utcnow()
            readings = (
                MeterReading(
                    SourceIdentity(
                        EnergyProvider.SHELLY,
                        device.device_id,
                        str(output),
                        SourceUnit.WATT,
                        SensorSemantics.INSTANTANEOUS,
                    ),
                    1000,
                    ReadingQuality.QUERY_WINDOW,
                    None,
                    None,
                    now,
                    now,
                ),
                MeterReading(
                    SourceIdentity(
                        EnergyProvider.SHELLY,
                        device.device_id,
                        str(output),
                        SourceUnit.WATT_HOUR,
                        SensorSemantics.SWITCH_COUNTER,
                    ),
                    2000,
                    ReadingQuality.QUERY_WINDOW,
                    None,
                    None,
                    now,
                    now,
                ),
            )
            return (ShellyOutlet(ShellySelection(device, output), readings),)

        monkeypatch.setattr(collector.ShellyClient, "discover", discover)
        selection = ProbeRequest(version=1, physical_id="bench", output=2)
        result = collector.collect(SHELLY, selection, authorized=lambda: True)
        moved = collector.Target(
            StoredProvider.SHELLY, "https://new.invalid", None, False
        )
        assert (
            collector.collect(
                moved, selection, authorized=lambda: True
            ).evidence.fingerprint
            == result.evidence.fingerprint
        )
        assert {
            (sensor.entity_id, sensor.quantity, sensor.verified_time)
            for sensor in result.evidence.sensors
        } == {
            ("shelly:shelly-1:2", Quantity.POWER, False),
            ("shelly:shelly-1:2", Quantity.ENERGY, False),
        }
        device = ShellyDevice("shelly-replacement", "model1", 2)
        assert (
            collector.collect(
                SHELLY, selection, authorized=lambda: True
            ).evidence.fingerprint
            != result.evidence.fingerprint
        )

    def test_invalid_deployment_network_policy_fails_closed(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setitem(_overlay, "energy_denied_networks", "better-not-use-this")
        monkeypatch.setattr(collector.HomeAssistantClient, "discover", pytest.fail)
        with pytest.raises(EnergyError) as raised:
            collector.collect(HA, ProbeRequest(version=1), authorized=lambda: True)
        assert raised.value.code == ErrorCode.UNSAFE_TARGET
        assert "better-not-use-this" not in str(raised.value)
