"""One bounded adapter pass, independent of persistence and execution policy."""

import asyncio
import json
from collections.abc import Callable, Coroutine
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from hashlib import sha256
from ipaddress import IPv4Network, IPv6Network, ip_network
from time import monotonic
from typing import Any

from pydantic import SecretStr

from app.core.config import settings
from app.db.models.energy import EnergyProvider, Quantity
from app.modules.work.async_steps import run_async
from app.schemas.energy import ProbeEvidence, ProbeRequest, SensorRead

from . import (
    CounterCycle,
    CounterOrigin,
    CounterProfile,
    EnergyEndpoint,
    EnergyError,
    ErrorCode,
    HomeAssistantClient,
    HomeAssistantSelection,
    MeterReading,
    ReadingQuality,
    ReadingUnit,
    SensorSemantics,
    ShellyClient,
)

PASS_TIMEOUT = 10


class CollectionWithdrawn(Exception):
    """The caller's current authority no longer permits the pass."""


@dataclass(frozen=True, slots=True)
class Target:
    provider: EnergyProvider
    endpoint: str = field(repr=False)
    token: str | None = field(repr=False)
    allow_http: bool
    username: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class Collection:
    evidence: ProbeEvidence
    readings: tuple[MeterReading, ...]


def quantity(reading: MeterReading) -> Quantity:
    if reading.unit == ReadingUnit.MILLIWATT:
        return Quantity.POWER
    return Quantity.ENERGY


def max_age(selection: ProbeRequest) -> timedelta:
    return timedelta(
        seconds=max(120, 2 * selection.cadence_s, 2 * selection.publication_s)
    )


def _networks(value: str) -> tuple[IPv4Network | IPv6Network, ...]:
    try:
        return tuple(
            ip_network(part.strip()) for part in value.split(",") if part.strip()
        )
    except ValueError:
        raise EnergyError(ErrorCode.UNSAFE_TARGET) from None


def _sensor(
    entity_id: str, reading: MeterReading, *, name: str | None = None
) -> SensorRead:
    return SensorRead(
        entity_id=entity_id,
        name=name,
        quantity=quantity(reading),
        unit=reading.source.unit.value,
        value=reading.value,
        observed_at=reading.source_at or reading.received_at,
        verified_time=reading.quality
        in (ReadingQuality.REPORTED, ReadingQuality.STALE),
    )


def _fingerprint(readings: tuple[MeterReading, ...], device: dict | None) -> str:
    sources = sorted(readings, key=lambda reading: quantity(reading).value)
    encoded = json.dumps(
        {"device": device, "sources": [asdict(reading.source) for reading in sources]},
        sort_keys=True,
        separators=(",", ":"),
    )
    return sha256(encoded.encode()).hexdigest()


def collect(
    target: Target, selection: ProbeRequest, *, authorized: Callable[[], bool]
) -> Collection:
    """Check authority around every adapter call, with one budget for the pass.

    The guard runs on the Job thread. Only the bounded adapter call crosses to
    the async loop, so the guard's database session is closed before network I/O.
    """
    deadline = monotonic() + PASS_TIMEOUT
    endpoint = EnergyEndpoint(
        target.endpoint.replace("mqtts://", "https://", 1)
        if target.provider == EnergyProvider.TASMOTA
        else target.endpoint,
        _networks(settings.energy_allowed_networks),
        target.allow_http,
        settings.energy_ca_pem or None,
        _networks(settings.energy_denied_networks),
    )

    def read[T](operation: Callable[[], Coroutine[Any, Any, T]]) -> T:
        if not authorized():
            raise CollectionWithdrawn

        async def bounded() -> T:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            async with asyncio.timeout(remaining):
                return await operation()

        try:
            result = run_async(bounded())
        except TimeoutError:
            raise EnergyError(ErrorCode.TIMEOUT) from None
        if not authorized():
            raise CollectionWithdrawn
        return result

    age = max_age(selection)
    if target.provider == EnergyProvider.HOME_ASSISTANT:
        if not target.token:
            raise EnergyError(ErrorCode.INVALID_CREDENTIAL)
        client = HomeAssistantClient(endpoint, target.token)
        selected = (
            (selection.energy_entity, Quantity.ENERGY),
            (selection.power_entity, Quantity.POWER),
        )
        if selection.output is not None:
            raise EnergyError(ErrorCode.INVALID_SELECTION)
        if all(entity is None for entity, _ in selected):
            candidates = read(lambda: client.discover(max_age=age))
            return Collection(
                ProbeEvidence(
                    sensors=[
                        _sensor(
                            candidate.entity_id, candidate.preview, name=candidate.name
                        )
                        for candidate in candidates
                    ]
                ),
                (),
            )

        sensors: list[SensorRead] = []
        readings: list[MeterReading] = []
        for entity, expected in selected:
            if entity is None:
                continue
            profile = None
            if expected == Quantity.ENERGY and (
                selection.confirmed_total or selection.derived
            ):
                profile = CounterProfile(
                    CounterCycle.LIFETIME,
                    CounterOrigin.DERIVED
                    if selection.derived
                    else CounterOrigin.MEASURED,
                )
            channel = HomeAssistantSelection(entity, profile, max_age=age)
            reading = read(lambda channel=channel: client.read(channel))
            if reading.source.channel != entity:
                raise EnergyError(ErrorCode.IDENTITY_CHANGED)
            if quantity(reading) != expected:
                raise EnergyError(ErrorCode.INCOMPATIBLE_SENSOR)
            if (
                not selection.confirmed_total
                and reading.source.semantics == SensorSemantics.TOTAL
            ):
                raise EnergyError(ErrorCode.CONFIRM_CONSUMPTION_TOTAL)
            sensors.append(_sensor(entity, reading))
            readings.append(reading)
        samples = tuple(readings)
        return Collection(
            ProbeEvidence(sensors=sensors, fingerprint=_fingerprint(samples, None)),
            samples,
        )

    if target.provider == EnergyProvider.TASMOTA:
        from .tasmota import TasmotaClient, tasmota_topic

        if not target.username or not target.token:
            raise EnergyError(ErrorCode.INVALID_CREDENTIAL)
        if (
            not selection.topic
            or not target.endpoint.startswith("mqtts://")
            or target.allow_http
        ):
            raise EnergyError(ErrorCode.INVALID_SELECTION)
        device = selection.topic.split("/")[1]
        topic = tasmota_topic(device)
        mqtt = TasmotaClient(
            endpoint,
            username=SecretStr(target.username),
            password=SecretStr(target.token),
        )
        reports = read(lambda: mqtt.read(device, max_age=age))
        if not reports or any(row.source.channel != topic for row in reports):
            raise EnergyError(ErrorCode.IDENTITY_CHANGED)
        # A burst may contain several observations. The probe describes only the
        # latest of each magnitude, while the series keeps every novel report.
        latest = tuple({quantity(row): row for row in reports}.values())
        return Collection(
            ProbeEvidence(
                sensors=[_sensor(topic, row) for row in latest],
                fingerprint=_fingerprint(latest, None),
            ),
            reports,
        )

    output = selection.output
    if output is None:
        raise EnergyError(ErrorCode.INVALID_SELECTION)
    shelly = ShellyClient(endpoint, target.token)
    (outlet,) = read(lambda: shelly.discover((output,)))
    if outlet.selection.channel != output:
        raise EnergyError(ErrorCode.IDENTITY_CHANGED)
    entity = f"shelly:{outlet.selection.device.device_id}:{output}"
    return Collection(
        ProbeEvidence(
            sensors=[_sensor(entity, reading) for reading in outlet.readings],
            fingerprint=_fingerprint(outlet.readings, asdict(outlet.selection.device)),
        ),
        outlet.readings,
    )
