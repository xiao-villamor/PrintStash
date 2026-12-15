"""Energy request contracts refuse inconsistent credentials and channels.

Each case is one request body the API would receive; the validator must name
the rule it breaks before any service code runs.
"""

import pytest
from pydantic import ValidationError

from app.db.models.energy import EnergyProvider
from app.schemas.energy import ConnectionCreate, ConnectionPatch, ProbeRequest


def _reason(error: pytest.ExceptionInfo[ValidationError]) -> str:
    (detail,) = error.value.errors()
    return str(detail["ctx"]["error"])


class TestConnectionCreate:
    @pytest.mark.parametrize(
        ("body", "reason"),
        [
            (
                {
                    "provider": EnergyProvider.TASMOTA,
                    "endpoint": "mqtts://broker.test:8883",
                    "username": "plug",
                    "token": "x" * 1025,
                },
                "invalid_mqtt_credential",
            ),
            (
                {
                    "provider": EnergyProvider.SHELLY,
                    "endpoint": "https://plug.test",
                    "username": "admin",
                },
                "unexpected_username",
            ),
            (
                {
                    "provider": EnergyProvider.HOME_ASSISTANT,
                    "endpoint": "https://ha.test",
                },
                "token_required",
            ),
        ],
        ids=["long-mqtt-token", "shelly-username", "ha-without-token"],
    )
    def test_refuses_credentials_the_provider_cannot_use(
        self, body: dict, reason: str
    ) -> None:
        with pytest.raises(ValidationError) as error:
            ConnectionCreate(name="Plug", **body)

        assert _reason(error) == reason

    def test_accepts_a_tasmota_broker_with_credentials(self) -> None:
        created = ConnectionCreate(
            name="Plug",
            provider=EnergyProvider.TASMOTA,
            endpoint="mqtts://broker.test:8883",
            username="plug",
            token="secret",
        )

        assert created.username is not None


class TestConnectionPatch:
    @pytest.mark.parametrize(
        ("body", "reason"),
        [
            ({"username": "plug"}, "token_required"),
            ({"allow_http": True}, "endpoint_required"),
            ({}, "empty_update"),
            ({"endpoint": "https://plug.test"}, "new_destination_requires_credential"),
        ],
        ids=["username-alone", "http-alone", "empty", "endpoint-alone"],
    )
    def test_refuses_an_incomplete_change(self, body: dict, reason: str) -> None:
        with pytest.raises(ValidationError) as error:
            ConnectionPatch(version=1, **body)

        assert _reason(error) == reason

    def test_accepts_a_new_destination_with_its_credential(self) -> None:
        patch = ConnectionPatch(version=1, endpoint="https://plug.test", token=None)

        assert "token" in patch.model_fields_set


class TestProbeRequest:
    @pytest.mark.parametrize(
        ("body", "reason"),
        [
            (
                {"energy_entity": "sensor.plug", "power_entity": "sensor.plug"},
                "different_sensors_required",
            ),
            ({"topic": "tele/plug/SENSOR"}, "invalid_channel"),
            (
                {"topic": "tele/plug/SENSOR", "output": 0, "physical_id": "bench"},
                "invalid_channel",
            ),
            (
                {"output": 0, "power_entity": "sensor.plug", "physical_id": "bench"},
                "invalid_channel",
            ),
            ({"output": 0}, "dedicated_outlet_required"),
            ({"power_entity": "sensor.plug"}, "dedicated_outlet_required"),
        ],
        ids=[
            "same-sensor",
            "topic-without-outlet",
            "topic-with-output",
            "output-with-sensor",
            "output-without-outlet",
            "sensor-without-outlet",
        ],
    )
    def test_refuses_an_ambiguous_channel(self, body: dict, reason: str) -> None:
        with pytest.raises(ValidationError) as error:
            ProbeRequest(version=1, **body)

        assert _reason(error) == reason
