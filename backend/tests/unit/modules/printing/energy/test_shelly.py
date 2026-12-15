"""Shelly reads refuse malformed selections, credentials and RPC payloads.

The HTTP session is replaced by a scripted one, so each test pins how one
Shelly RPC answer maps to a reading or an error code.
"""

from contextlib import asynccontextmanager
from decimal import Decimal
from ipaddress import ip_network

import pytest

from app.modules.printing.energy import EnergyEndpoint, EnergyError, ErrorCode, shelly
from app.modules.printing.energy.shelly import (
    ShellyClient,
    ShellyDevice,
    ShellySelection,
)

_ENDPOINT = EnergyEndpoint("https://plug.test", (ip_network("192.168.1.0/24"),))
_DEVICE = ShellyDevice("shellyplug-1", "SNPL-00112EU", 2)
_INFO = {"id": "shellyplug-1", "model": "SNPL-00112EU", "gen": 2}


def _script(monkeypatch: pytest.MonkeyPatch, info: object, status: object) -> None:
    class _Session:
        async def get_json(self, path: str, **_: object) -> object:
            return info if path == "/rpc/Shelly.GetDeviceInfo" else status

    @asynccontextmanager
    async def session(_endpoint):
        yield _Session()

    monkeypatch.setattr(shelly, "energy_session", session)


class TestShellySelection:
    @pytest.mark.parametrize("channel", [-1, 32, True])
    def test_refuses_a_channel_outside_the_switch_range(self, channel: int) -> None:
        with pytest.raises(EnergyError) as error:
            ShellySelection(_DEVICE, channel)

        assert error.value.code == ErrorCode.INVALID_SELECTION


class TestShellyClient:
    @pytest.mark.parametrize("password", ["", "x" * 1025])
    def test_refuses_an_unusable_password(self, password: str) -> None:
        with pytest.raises(EnergyError) as error:
            ShellyClient(_ENDPOINT, password)

        assert error.value.code == ErrorCode.INVALID_CREDENTIAL

    @pytest.mark.parametrize(
        "channels",
        [(), (0, 1, 2, 3, 4), (0, 0), (40,)],
        ids=["none", "too-many", "repeated", "out-of-range"],
    )
    @pytest.mark.asyncio
    async def test_discovery_refuses_an_unusable_channel_list(
        self, channels: tuple[int, ...]
    ) -> None:
        with pytest.raises(EnergyError) as error:
            await ShellyClient(_ENDPOINT).discover(channels)

        assert error.value.code == ErrorCode.INVALID_SELECTION

    @pytest.mark.asyncio
    async def test_discovers_each_requested_channel(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _script(monkeypatch, _INFO, {"id": 0, "apower": Decimal("12.5")})

        (outlet,) = await ShellyClient(_ENDPOINT).discover((0,))

        assert outlet.selection == ShellySelection(_DEVICE, 0)
        assert [reading.value for reading in outlet.readings] == [12_500]

    @pytest.mark.parametrize(
        ("info", "code"),
        [
            ([], ErrorCode.INVALID_RESPONSE),
            ({**_INFO, "id": "bad id!"}, ErrorCode.INCOMPATIBLE_SENSOR),
            ({**_INFO, "model": 7}, ErrorCode.INCOMPATIBLE_SENSOR),
            ({**_INFO, "gen": 1}, ErrorCode.INCOMPATIBLE_SENSOR),
            ({**_INFO, "gen": "2"}, ErrorCode.INCOMPATIBLE_SENSOR),
        ],
        ids=["not-object", "device-id", "model", "gen-1", "gen-text"],
    )
    @pytest.mark.asyncio
    async def test_refuses_an_unusable_device_identity(
        self, monkeypatch: pytest.MonkeyPatch, info: object, code: ErrorCode
    ) -> None:
        _script(monkeypatch, info, {"id": 0, "apower": 1})

        with pytest.raises(EnergyError) as error:
            await ShellyClient(_ENDPOINT).read(ShellySelection(_DEVICE, 0))

        assert error.value.code == code

    @pytest.mark.asyncio
    async def test_refuses_a_different_device_at_the_address(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _script(monkeypatch, {**_INFO, "id": "shellyplug-2"}, {"id": 0, "apower": 1})

        with pytest.raises(EnergyError) as error:
            await ShellyClient(_ENDPOINT).read(ShellySelection(_DEVICE, 0))

        assert error.value.code == ErrorCode.IDENTITY_CHANGED

    @pytest.mark.parametrize(
        ("status", "code"),
        [
            ([], ErrorCode.INVALID_RESPONSE),
            ({"id": "0", "apower": 1}, ErrorCode.INVALID_RESPONSE),
            ({"id": 1, "apower": 1}, ErrorCode.IDENTITY_CHANGED),
            ({"id": 0, "aenergy": 5}, ErrorCode.INVALID_RESPONSE),
            ({"id": 0, "apower": "12"}, ErrorCode.INVALID_VALUE),
            ({"id": 0}, ErrorCode.UNAVAILABLE),
        ],
        ids=["not-object", "id-text", "other-channel", "energy", "text", "empty"],
    )
    @pytest.mark.asyncio
    async def test_refuses_an_unusable_switch_status(
        self, monkeypatch: pytest.MonkeyPatch, status: object, code: ErrorCode
    ) -> None:
        _script(monkeypatch, _INFO, status)

        with pytest.raises(EnergyError) as error:
            await ShellyClient(_ENDPOINT).read(ShellySelection(_DEVICE, 0))

        assert error.value.code == code

    @pytest.mark.asyncio
    async def test_reads_the_lifetime_counter_beside_power(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _script(
            monkeypatch,
            _INFO,
            {"id": 0, "aenergy": {"total": Decimal("2.5")}, "apower": 3},
        )

        counter, power = await ShellyClient(_ENDPOINT).read(ShellySelection(_DEVICE, 0))

        assert counter.value == 2_500
        assert counter.source.counter_profile is not None
        assert power.source.counter_profile is None
