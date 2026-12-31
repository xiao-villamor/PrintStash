"""Experimental, read-only Tasmota ENERGY telemetry from an existing broker."""

import json
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from typing import Never

from pydantic import SecretStr

from .mqtt_transport import MqttCredentials, TelemetryMessage, read_telemetry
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
from .transport import EnergyEndpoint

_DEVICE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
_LIFETIME = CounterProfile(CounterCycle.LIFETIME, CounterOrigin.MEASURED)


def tasmota_topic(device: str) -> str:
    """Return the sole supported topic for a case-sensitive device segment."""
    if _DEVICE.fullmatch(device) is None:
        raise EnergyError(ErrorCode.INVALID_SELECTION)
    return f"tele/{device}/SENSOR"


class TasmotaClient:
    """Read fresh, timestamped sample reports in one short, clean MQTT session."""

    def __init__(
        self, endpoint: EnergyEndpoint, *, username: SecretStr, password: SecretStr
    ) -> None:
        self._endpoint = endpoint
        self._credentials = MqttCredentials(username, password)
        self._device_key = sha256(endpoint.base_url.encode("ascii")).hexdigest()

    async def read(
        self, device: str, *, max_age: timedelta = timedelta(minutes=2)
    ) -> tuple[MeterReading, ...]:
        """Return observed readings ordered by device time, or a redacted error."""
        topic = tasmota_topic(device)
        if max_age <= timedelta(0):
            raise EnergyError(ErrorCode.INVALID_SELECTION)
        requested_at = datetime.now(UTC)
        messages = await read_telemetry(
            self._endpoint, topic.encode("ascii"), self._credentials
        )
        readings: dict[tuple[datetime, SourceUnit], MeterReading] = {}
        first_error: ErrorCode | None = None
        for message in messages:
            try:
                at, samples = _parse_report(
                    message, self._device_key, topic, requested_at, max_age
                )
            except EnergyError as exc:
                if first_error is None:
                    first_error = exc.code
                continue
            for sample in samples:
                readings.setdefault((at, sample.source.unit), sample)
        if not readings:
            raise EnergyError(first_error or ErrorCode.UNAVAILABLE)
        return tuple(readings[key] for key in sorted(readings, key=lambda key: key[0]))


def _parse_report(
    message: TelemetryMessage,
    device_key: str,
    topic: str,
    requested_at: datetime,
    max_age: timedelta,
) -> tuple[datetime, tuple[MeterReading, ...]]:
    try:
        report = json.loads(
            message.payload.decode("utf-8"),
            parse_float=Decimal,
            parse_constant=_reject_constant,
            object_pairs_hook=_unique_object,
        )
    except ValueError, RecursionError, InvalidOperation:
        raise EnergyError(ErrorCode.INVALID_RESPONSE) from None
    if not isinstance(report, dict):
        raise EnergyError(ErrorCode.INVALID_RESPONSE)
    at = _source_time(report.get("Time"))
    if at > message.received_at:
        raise EnergyError(ErrorCode.INVALID_TIMESTAMP)
    # The retained flag cannot establish freshness. Apply the same age rule to
    # every publication, including broker replays delivered without that flag.
    if message.received_at - at > max_age:
        return at, ()

    energy = report.get("ENERGY")
    if not isinstance(energy, dict):
        raise EnergyError(ErrorCode.INCOMPATIBLE_SENSOR)
    report_id = sha256(
        f"{device_key}\0{topic}\0{at.isoformat()}".encode("ascii")
    ).hexdigest()
    readings = []
    for field, unit, semantics, counter in (
        (
            "Total",
            SourceUnit.KILOWATT_HOUR,
            SensorSemantics.TOTAL_INCREASING,
            _LIFETIME,
        ),
        ("Power", SourceUnit.WATT, SensorSemantics.INSTANTANEOUS, None),
    ):
        if field not in energy:
            continue
        value = energy[field]
        if isinstance(value, str):
            raise EnergyError(ErrorCode.INVALID_VALUE)
        readings.append(
            MeterReading(
                source=SourceIdentity(
                    EnergyProvider.TASMOTA, device_key, topic, unit, semantics, counter
                ),
                value=normalize_reading(value, unit),
                quality=ReadingQuality.REPORTED,
                source_at=at,
                report_id=report_id,
                requested_at=requested_at,
                received_at=message.received_at,
            )
        )
    if not readings:
        raise EnergyError(ErrorCode.INCOMPATIBLE_SENSOR)
    return at, tuple(readings)


def _source_time(value: object) -> datetime:
    if not isinstance(value, str) or _TIME.fullmatch(value) is None:
        raise EnergyError(ErrorCode.INVALID_TIMESTAMP)
    try:
        return datetime.fromisoformat(value).astimezone(UTC)
    except ValueError, OverflowError:
        raise EnergyError(ErrorCode.INVALID_TIMESTAMP) from None


def _reject_constant(_value: str) -> Never:
    raise ValueError


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result
