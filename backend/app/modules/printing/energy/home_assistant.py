"""Home Assistant REST state reads for electrical sensor entities."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from .providers import (
    CounterProfile,
    EnergyError,
    EnergyProvider,
    ErrorCode,
    MeterReading,
    ReadingQuality,
    ReadingUnit,
    SensorSemantics,
    SourceIdentity,
    SourceUnit,
    normalize_reading,
)
from .transport import EnergyEndpoint, energy_session

_ENTITY_ID = re.compile(r"sensor\.[a-z0-9_]{1,248}")
_FUTURE_TOLERANCE = timedelta(seconds=30)
_MAX_DISCOVERY_BYTES = 1_048_576
_MAX_DISCOVERY_STATES = 2048
_MAX_DISCOVERY_CANDIDATES = 128


@dataclass(frozen=True, slots=True)
class HomeAssistantSelection:
    entity_id: str
    consumption_counter: CounterProfile | None = None
    expected_source: SourceIdentity | None = None
    max_age: timedelta = timedelta(minutes=2)

    def __post_init__(self) -> None:
        if not _ENTITY_ID.fullmatch(self.entity_id) or self.max_age <= timedelta(0):
            raise EnergyError(ErrorCode.INVALID_SELECTION)


@dataclass(frozen=True, slots=True)
class HomeAssistantCandidate:
    entity_id: str
    name: str
    preview: MeterReading
    requires_total_confirmation: bool


class HomeAssistantClient:
    def __init__(self, endpoint: EnergyEndpoint, token: str):
        if len(token) > 4096 or re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token) is None:
            raise EnergyError(ErrorCode.INVALID_CREDENTIAL)
        self._endpoint = endpoint
        self._token = token
        self._device_key = sha256(endpoint.base_url.encode("ascii")).hexdigest()

    async def read(self, selection: HomeAssistantSelection) -> MeterReading:
        async with energy_session(self._endpoint) as session:
            requested_at = datetime.now(UTC)
            state = await session.get_json(
                f"/api/states/{selection.entity_id}", bearer_token=self._token
            )
            received_at = datetime.now(UTC)
        if not isinstance(state, dict):
            raise EnergyError(ErrorCode.INVALID_RESPONSE)
        if state.get("entity_id") != selection.entity_id:
            raise EnergyError(ErrorCode.IDENTITY_CHANGED)

        reading = _parse_state(
            state, selection, self._device_key, requested_at, received_at
        )
        if (
            selection.expected_source is not None
            and reading.source != selection.expected_source
        ):
            raise EnergyError(ErrorCode.IDENTITY_CHANGED)
        if (
            reading.source.semantics == SensorSemantics.TOTAL
            and selection.consumption_counter is None
        ):
            raise EnergyError(ErrorCode.CONFIRM_CONSUMPTION_TOTAL)
        return reading

    async def discover(
        self, *, max_age: timedelta = timedelta(minutes=2)
    ) -> tuple[HomeAssistantCandidate, ...]:
        if max_age <= timedelta(0):
            raise EnergyError(ErrorCode.INVALID_SELECTION)
        async with energy_session(self._endpoint) as session:
            requested_at = datetime.now(UTC)
            states = await session.get_json(
                "/api/states", bearer_token=self._token, max_bytes=_MAX_DISCOVERY_BYTES
            )
            received_at = datetime.now(UTC)
        if not isinstance(states, list):
            raise EnergyError(ErrorCode.INVALID_RESPONSE)
        if len(states) > _MAX_DISCOVERY_STATES:
            raise EnergyError(ErrorCode.DISCOVERY_LIMIT)

        candidates: dict[str, HomeAssistantCandidate] = {}
        for state in states:
            if not isinstance(state, dict):
                raise EnergyError(ErrorCode.INVALID_RESPONSE)
            entity_id = state.get("entity_id")
            if not isinstance(entity_id, str) or not _ENTITY_ID.fullmatch(entity_id):
                continue
            try:
                reading = _parse_state(
                    state,
                    HomeAssistantSelection(entity_id, max_age=max_age),
                    self._device_key,
                    requested_at,
                    received_at,
                )
            except EnergyError:
                # The inventory contains unrelated and unavailable entities.
                # Direct reads return the diagnostic for a specific selection.
                continue
            if entity_id in candidates:
                raise EnergyError(ErrorCode.INVALID_RESPONSE)
            if len(candidates) == _MAX_DISCOVERY_CANDIDATES:
                raise EnergyError(ErrorCode.DISCOVERY_LIMIT)
            name = state["attributes"].get("friendly_name")
            candidates[entity_id] = HomeAssistantCandidate(
                entity_id,
                name[:256] if isinstance(name, str) and name else entity_id,
                reading,
                reading.source.semantics == SensorSemantics.TOTAL,
            )
        return tuple(candidates.values())


def _parse_state(
    state: dict[str, object],
    selection: HomeAssistantSelection,
    device_key: str,
    requested_at: datetime,
    received_at: datetime,
) -> MeterReading:
    attributes = state.get("attributes")
    if not isinstance(attributes, dict):
        raise EnergyError(ErrorCode.INVALID_RESPONSE)
    try:
        unit = SourceUnit(attributes.get("unit_of_measurement"))
        semantics = SensorSemantics(attributes.get("state_class"))
    except ValueError:
        raise EnergyError(ErrorCode.INCOMPATIBLE_SENSOR) from None

    if unit.normalized == ReadingUnit.MILLIWATT_HOUR:
        suitable = attributes.get("device_class") == "energy" and semantics in (
            SensorSemantics.TOTAL_INCREASING,
            SensorSemantics.TOTAL,
        )
    else:
        suitable = (
            attributes.get("device_class") == "power"
            and semantics == SensorSemantics.INSTANTANEOUS
        )
    if not suitable:
        raise EnergyError(ErrorCode.INCOMPATIBLE_SENSOR)
    if (
        unit.normalized == ReadingUnit.MILLIWATT
        and selection.consumption_counter is not None
    ):
        raise EnergyError(ErrorCode.INCOMPATIBLE_SENSOR)

    raw = state.get("state")
    if raw is None or raw in ("unknown", "unavailable"):
        raise EnergyError(ErrorCode.UNAVAILABLE)
    value = normalize_reading(raw, unit)
    reported = _timestamp(state.get("last_reported"), received_at)
    updated = _timestamp(state.get("last_updated"), received_at)
    if reported is None:
        if updated is None:
            raise EnergyError(ErrorCode.INVALID_TIMESTAMP)
        quality = ReadingQuality.FRESHNESS_UNVERIFIABLE
    elif updated is not None and reported < updated:
        raise EnergyError(ErrorCode.INVALID_TIMESTAMP)
    elif received_at - reported > selection.max_age:
        quality = ReadingQuality.STALE
    else:
        quality = ReadingQuality.REPORTED

    return MeterReading(
        source=SourceIdentity(
            EnergyProvider.HOME_ASSISTANT,
            device_key,
            selection.entity_id,
            unit,
            semantics,
            selection.consumption_counter,
        ),
        value=value,
        quality=quality,
        source_at=reported or updated,
        report_id=reported.isoformat() if reported is not None else None,
        requested_at=requested_at,
        received_at=received_at,
        last_updated_at=updated,
    )


def _timestamp(value: object, received_at: datetime) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str) or not 19 <= len(value) <= 64:
        raise EnergyError(ErrorCode.INVALID_TIMESTAMP)
    try:
        timestamp = datetime.fromisoformat(value)
        if timestamp.utcoffset() is None:
            raise ValueError
        timestamp = timestamp.astimezone(UTC)
    except ValueError, OverflowError:
        raise EnergyError(ErrorCode.INVALID_TIMESTAMP) from None
    if timestamp > received_at + _FUTURE_TOLERANCE:
        raise EnergyError(ErrorCode.INVALID_TIMESTAMP)
    return timestamp
