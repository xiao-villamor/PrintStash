"""Shared electrical readings and safe diagnostic codes."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation, localcontext
from enum import StrEnum


class ErrorCode(StrEnum):
    UNSAFE_TARGET = "unsafe_target"
    DNS_FAILURE = "dns_failure"
    INVALID_SELECTION = "invalid_selection"
    INVALID_CREDENTIAL = "invalid_credential"
    TLS_CONFIGURATION = "tls_configuration"
    TRANSPORT_FAILURE = "transport_failure"
    TIMEOUT = "timeout"
    REDIRECT = "redirect"
    AUTHENTICATION = "authentication"
    NOT_FOUND = "not_found"
    RATE_LIMITED = "rate_limited"
    UPSTREAM_FAILURE = "upstream_failure"
    RESPONSE_TOO_LARGE = "response_too_large"
    INVALID_RESPONSE = "invalid_response"
    DISCOVERY_LIMIT = "discovery_limit"
    INCOMPATIBLE_SENSOR = "incompatible_sensor"
    CONFIRM_CONSUMPTION_TOTAL = "confirm_consumption_total"
    UNAVAILABLE = "unavailable"
    INVALID_VALUE = "invalid_value"
    INVALID_TIMESTAMP = "invalid_timestamp"
    IDENTITY_CHANGED = "identity_changed"


class EnergyError(Exception):
    """Diagnostics contain only client-owned codes, regardless of upstream input."""

    def __init__(self, code: ErrorCode, *, retry_after_seconds: int | None = None):
        super().__init__(code.value)
        self.code = code
        self.retry_after_seconds = retry_after_seconds


class EnergyProvider(StrEnum):
    HOME_ASSISTANT = "home_assistant"
    SHELLY = "shelly"
    TASMOTA = "tasmota"


class SensorSemantics(StrEnum):
    TOTAL_INCREASING = "total_increasing"
    TOTAL = "total"
    INSTANTANEOUS = "measurement"
    SWITCH_COUNTER = "switch_counter"


class ReadingQuality(StrEnum):
    REPORTED = "reported"
    STALE = "stale"
    FRESHNESS_UNVERIFIABLE = "freshness_unverifiable"
    QUERY_WINDOW = "query_window"


class CounterCycle(StrEnum):
    LIFETIME = "lifetime"
    DAILY = "daily"


class CounterOrigin(StrEnum):
    MEASURED = "measured"
    DERIVED = "derived"


@dataclass(frozen=True, slots=True)
class CounterProfile:
    cycle: CounterCycle
    origin: CounterOrigin


class ReadingUnit(StrEnum):
    MILLIWATT_HOUR = "mWh"
    MILLIWATT = "mW"


class SourceUnit(StrEnum):
    WATT_HOUR = "Wh"
    KILOWATT_HOUR = "kWh"
    WATT = "W"
    KILOWATT = "kW"

    @property
    def normalized(self) -> ReadingUnit:
        if self in (SourceUnit.WATT_HOUR, SourceUnit.KILOWATT_HOUR):
            return ReadingUnit.MILLIWATT_HOUR
        return ReadingUnit.MILLIWATT


@dataclass(frozen=True, slots=True)
class SourceIdentity:
    provider: EnergyProvider
    device_key: str
    channel: str
    unit: SourceUnit
    semantics: SensorSemantics
    counter_profile: CounterProfile | None = None


@dataclass(frozen=True, slots=True)
class MeterReading:
    source: SourceIdentity
    value: int
    quality: ReadingQuality
    source_at: datetime | None
    report_id: str | None
    requested_at: datetime
    received_at: datetime
    last_updated_at: datetime | None = None

    @property
    def unit(self) -> ReadingUnit:
        return self.source.unit.normalized


def normalize_reading(value: object, unit: SourceUnit) -> int:
    """Normalize once using decimal arithmetic and half-even rounding to the milli-unit."""
    if isinstance(value, str) and 0 < len(value) <= 64:
        try:
            number = Decimal(value)
        except InvalidOperation:
            raise EnergyError(ErrorCode.INVALID_VALUE) from None
    elif isinstance(value, Decimal) or type(value) is int:
        number = Decimal(value)
    else:
        raise EnergyError(ErrorCode.INVALID_VALUE)

    if not number.is_finite() or number < 0:
        raise EnergyError(ErrorCode.INVALID_VALUE)
    # Bound stored values to signed 64-bit. scaleb shifts the decimal point
    # without rounding the coefficient before the final milli-unit rounding.
    shift = 6 if unit in (SourceUnit.KILOWATT_HOUR, SourceUnit.KILOWATT) else 3
    if not number or number.adjusted() + shift < -1:
        return 0
    if number.adjusted() + shift > 18:
        raise EnergyError(ErrorCode.INVALID_VALUE)
    with localcontext(prec=max(len(number.as_tuple().digits), 20)):
        rounded = int(
            number.scaleb(shift).to_integral_value(rounding="ROUND_HALF_EVEN")
        )
    if rounded > 2**63 - 1:
        raise EnergyError(ErrorCode.INVALID_VALUE)
    return rounded
