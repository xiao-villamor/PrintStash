"""Read-only Shelly Gen2+ Switch RPCs."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from .providers import (
    CounterCycle,
    CounterOrigin,
    CounterProfile,
    EnergyError,
    EnergyProvider,
    ErrorCode,
    MeterReading,
    ReadingQuality,
    SensorSemantics,
    SourceIdentity,
    SourceUnit,
    normalize_reading,
)
from .transport import EnergyEndpoint, EnergySession, energy_session

_DEVICE_FIELD = re.compile(r"[A-Za-z0-9_-]{1,96}")
_COUNTER_PROFILE = CounterProfile(CounterCycle.LIFETIME, CounterOrigin.MEASURED)


def _valid_channel(channel: int) -> bool:
    return type(channel) is int and 0 <= channel <= 31


@dataclass(frozen=True, slots=True)
class ShellyDevice:
    device_id: str
    model: str
    generation: int


@dataclass(frozen=True, slots=True)
class ShellySelection:
    device: ShellyDevice
    channel: int

    def __post_init__(self) -> None:
        if not _valid_channel(self.channel):
            raise EnergyError(ErrorCode.INVALID_SELECTION)


@dataclass(frozen=True, slots=True)
class ShellyOutlet:
    selection: ShellySelection
    readings: tuple[MeterReading, ...]


class ShellyClient:
    def __init__(self, endpoint: EnergyEndpoint, password: str | None = None):
        if password is not None and (not password or len(password) > 1024):
            raise EnergyError(ErrorCode.INVALID_CREDENTIAL)
        self._endpoint = endpoint
        self._password = password

    async def read(self, selection: ShellySelection) -> tuple[MeterReading, ...]:
        async with energy_session(self._endpoint) as session:
            if await self._device(session) != selection.device:
                raise EnergyError(ErrorCode.IDENTITY_CHANGED)
            readings = await self._read_switch(session, selection)
            await self._require_same_device(session, selection.device)
        return readings

    async def discover(
        self, channels: tuple[int, ...] = (0,)
    ) -> tuple[ShellyOutlet, ...]:
        if (
            not 1 <= len(channels) <= 4
            or not all(_valid_channel(channel) for channel in channels)
            or len(set(channels)) != len(channels)
        ):
            raise EnergyError(ErrorCode.INVALID_SELECTION)
        async with energy_session(self._endpoint) as session:
            device = await self._device(session)
            outlets = []
            for channel in channels:
                selection = ShellySelection(device, channel)
                outlets.append(
                    ShellyOutlet(selection, await self._read_switch(session, selection))
                )
            await self._require_same_device(session, device)
        return tuple(outlets)

    async def _device(self, session: EnergySession) -> ShellyDevice:
        result = await session.get_json(
            "/rpc/Shelly.GetDeviceInfo", digest_password=self._password
        )
        if not isinstance(result, dict):
            raise EnergyError(ErrorCode.INVALID_RESPONSE)
        device_id, model, gen = result.get("id"), result.get("model"), result.get("gen")
        if (
            not isinstance(device_id, str)
            or _DEVICE_FIELD.fullmatch(device_id) is None
            or not isinstance(model, str)
            or _DEVICE_FIELD.fullmatch(model) is None
            or type(gen) is not int
            or gen < 2
        ):
            raise EnergyError(ErrorCode.INCOMPATIBLE_SENSOR)
        return ShellyDevice(device_id, model, gen)

    async def _require_same_device(
        self, session: EnergySession, device: ShellyDevice
    ) -> None:
        # Switch.GetStatus carries only the channel ID. Bracket status with
        # identity checks so a change during the read also invalidates it.
        if await self._device(session) != device:
            raise EnergyError(ErrorCode.IDENTITY_CHANGED)

    async def _read_switch(
        self, session: EnergySession, selection: ShellySelection
    ) -> tuple[MeterReading, ...]:
        requested_at = datetime.now(UTC)
        result = await session.get_json(
            f"/rpc/Switch.GetStatus?id={selection.channel}",
            digest_password=self._password,
        )
        received_at = datetime.now(UTC)
        if not isinstance(result, dict):
            raise EnergyError(ErrorCode.INVALID_RESPONSE)
        channel = result.get("id")
        if type(channel) is not int:
            raise EnergyError(ErrorCode.INVALID_RESPONSE)
        if channel != selection.channel:
            raise EnergyError(ErrorCode.IDENTITY_CHANGED)

        energy = result.get("aenergy")
        if energy is not None and not isinstance(energy, dict):
            raise EnergyError(ErrorCode.INVALID_RESPONSE)

        readings = []
        # minute_ts refers to the minute buckets, not the total or power sample.
        # The interval therefore describes query timing with no source report ID.
        for value, unit, semantics, counter in (
            (
                energy.get("total") if energy is not None else None,
                SourceUnit.WATT_HOUR,
                SensorSemantics.SWITCH_COUNTER,
                _COUNTER_PROFILE,
            ),
            (
                result.get("apower"),
                SourceUnit.WATT,
                SensorSemantics.INSTANTANEOUS,
                None,
            ),
        ):
            if value is None:
                continue
            if isinstance(value, str):
                raise EnergyError(ErrorCode.INVALID_VALUE)
            readings.append(
                MeterReading(
                    source=SourceIdentity(
                        EnergyProvider.SHELLY,
                        selection.device.device_id,
                        str(channel),
                        unit,
                        semantics,
                        counter,
                    ),
                    value=normalize_reading(value, unit),
                    quality=ReadingQuality.QUERY_WINDOW,
                    source_at=None,
                    report_id=None,
                    requested_at=requested_at,
                    received_at=received_at,
                )
            )
        if not readings:
            raise EnergyError(ErrorCode.UNAVAILABLE)
        return tuple(readings)
