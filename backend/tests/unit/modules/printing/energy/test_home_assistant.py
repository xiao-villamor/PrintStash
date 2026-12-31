"""Home Assistant reads refuse malformed tokens, states and timestamps.

The HTTP session is replaced by a scripted one, so each test pins how one
Home Assistant state answer maps to a reading, a candidate or an error code.
"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from ipaddress import ip_network

import pytest

from app.modules.printing.energy import (
    CounterCycle,
    CounterOrigin,
    CounterProfile,
    EnergyEndpoint,
    EnergyError,
    ErrorCode,
    HomeAssistantClient,
    HomeAssistantSelection,
    ReadingQuality,
    home_assistant,
)

_ENDPOINT = EnergyEndpoint("https://ha.test", (ip_network("192.168.1.0/24"),))
_TOKEN = "placeholder-token"
_POWER = HomeAssistantSelection("sensor.printer_power")


def _state(entity_id: str = "sensor.printer_power", **changes: object) -> dict:
    stamp = datetime.now(UTC).isoformat()
    state: dict = {
        "entity_id": entity_id,
        "state": "12",
        "attributes": {
            "unit_of_measurement": "W",
            "device_class": "power",
            "state_class": "measurement",
        },
        "last_reported": stamp,
        "last_updated": stamp,
    }
    state.update(changes)
    return state


def _script(monkeypatch: pytest.MonkeyPatch, answer: object) -> None:
    class _Session:
        async def get_json(self, _path: str, **_: object) -> object:
            return answer

    @asynccontextmanager
    async def session(_endpoint):
        yield _Session()

    monkeypatch.setattr(home_assistant, "energy_session", session)


async def _read_error(
    monkeypatch: pytest.MonkeyPatch,
    answer: object,
    selection: HomeAssistantSelection = _POWER,
) -> ErrorCode:
    _script(monkeypatch, answer)
    with pytest.raises(EnergyError) as error:
        await HomeAssistantClient(_ENDPOINT, _TOKEN).read(selection)
    return error.value.code


class TestHomeAssistantClient:
    @pytest.mark.parametrize("token", ["has space", "x" * 4097])
    def test_refuses_an_unusable_token(self, token: str) -> None:
        with pytest.raises(EnergyError) as error:
            HomeAssistantClient(_ENDPOINT, token)

        assert error.value.code == ErrorCode.INVALID_CREDENTIAL

    @pytest.mark.asyncio
    async def test_refuses_a_state_that_is_not_an_object(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert await _read_error(monkeypatch, []) == ErrorCode.INVALID_RESPONSE

    @pytest.mark.asyncio
    async def test_refuses_another_entity(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        answer = _state("sensor.other")

        assert await _read_error(monkeypatch, answer) == ErrorCode.IDENTITY_CHANGED

    @pytest.mark.parametrize(
        ("unit", "device_class", "state_class"),
        [
            ("W", "energy", "measurement"),
            ("kWh", "energy", "measurement"),
            ("V", "voltage", "measurement"),
        ],
        ids=["power-class", "energy-semantics", "unit"],
    )
    @pytest.mark.asyncio
    async def test_refuses_an_unsuitable_sensor(
        self,
        monkeypatch: pytest.MonkeyPatch,
        unit: str,
        device_class: str,
        state_class: str,
    ) -> None:
        attributes = {
            "unit_of_measurement": unit,
            "device_class": device_class,
            "state_class": state_class,
        }

        code = await _read_error(monkeypatch, _state(attributes=attributes))

        assert code == ErrorCode.INCOMPATIBLE_SENSOR

    @pytest.mark.asyncio
    async def test_refuses_attributes_that_are_not_an_object(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        code = await _read_error(monkeypatch, _state(attributes="power"))

        assert code == ErrorCode.INVALID_RESPONSE

    @pytest.mark.asyncio
    async def test_refuses_a_counter_profile_on_a_power_sensor(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        selection = HomeAssistantSelection(
            "sensor.printer_power",
            CounterProfile(CounterCycle.LIFETIME, CounterOrigin.MEASURED),
        )

        code = await _read_error(monkeypatch, _state(), selection)

        assert code == ErrorCode.INCOMPATIBLE_SENSOR

    @pytest.mark.parametrize(
        "changes",
        [
            {"last_reported": None, "last_updated": None},
            {"last_reported": 7},
            {"last_reported": "2026"},
            {"last_reported": "2026-01-01T00:00:00"},
            {"last_reported": "2026-13-01T00:00:00+00:00"},
            {"last_reported": "2999-01-01T00:00:00+00:00"},
            {
                "last_reported": "2026-01-01T00:00:00+00:00",
                "last_updated": "2026-01-02T00:00:00+00:00",
            },
        ],
        ids=[
            "missing",
            "number",
            "short",
            "naive",
            "invalid",
            "future",
            "reported-before-update",
        ],
    )
    @pytest.mark.asyncio
    async def test_refuses_an_unusable_timestamp(
        self, monkeypatch: pytest.MonkeyPatch, changes: dict
    ) -> None:
        code = await _read_error(monkeypatch, _state(**changes))

        assert code == ErrorCode.INVALID_TIMESTAMP

    @pytest.mark.asyncio
    async def test_marks_an_old_report_stale(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        old = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
        _script(monkeypatch, _state(last_reported=old, last_updated=old))

        reading = await HomeAssistantClient(_ENDPOINT, _TOKEN).read(_POWER)

        assert reading.quality == ReadingQuality.STALE

    @pytest.mark.asyncio
    async def test_refuses_a_source_that_drifted(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _script(monkeypatch, _state())
        client = HomeAssistantClient(_ENDPOINT, _TOKEN)
        first = await client.read(_POWER)
        other = HomeAssistantClient(
            EnergyEndpoint("https://ha2.test", (ip_network("192.168.1.0/24"),)),
            _TOKEN,
        )
        selection = HomeAssistantSelection(
            "sensor.printer_power", expected_source=first.source
        )

        with pytest.raises(EnergyError) as error:
            await other.read(selection)

        assert error.value.code == ErrorCode.IDENTITY_CHANGED


class TestHomeAssistantDiscovery:
    @pytest.mark.asyncio
    async def test_refuses_a_non_positive_age(self) -> None:
        client = HomeAssistantClient(_ENDPOINT, _TOKEN)

        with pytest.raises(EnergyError) as error:
            await client.discover(max_age=timedelta(0))

        assert error.value.code == ErrorCode.INVALID_SELECTION

    @pytest.mark.parametrize(
        "states",
        [{}, ["sensor.printer_power"], [_state(), _state()]],
        ids=["not-list", "not-object", "duplicate"],
    )
    @pytest.mark.asyncio
    async def test_refuses_a_malformed_inventory(
        self, monkeypatch: pytest.MonkeyPatch, states: object
    ) -> None:
        _script(monkeypatch, states)

        with pytest.raises(EnergyError) as error:
            await HomeAssistantClient(_ENDPOINT, _TOKEN).discover()

        assert error.value.code == ErrorCode.INVALID_RESPONSE

    @pytest.mark.asyncio
    async def test_skips_entities_that_are_not_sensors(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        states = [_state("switch.printer"), {"entity_id": 7}, _state()]
        _script(monkeypatch, states)

        (candidate,) = await HomeAssistantClient(_ENDPOINT, _TOKEN).discover()

        assert candidate.entity_id == "sensor.printer_power"
        assert candidate.name == "sensor.printer_power"
