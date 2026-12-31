"""Typed evidence from Moonraker's native Spoolman integration."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from math import isfinite
from uuid import UUID


class SpoolmanUnavailableReason(StrEnum):
    COMPONENT_FAILED = "component_failed"
    INCONSISTENT_COMPONENT = "inconsistent_component"
    ACCESS_DENIED = "access_denied"
    HTTP_ERROR = "http_error"
    INSTANCE_IDENTITY_UNAVAILABLE = "instance_identity_unavailable"
    INVALID_RESPONSE = "invalid_response"
    TIMEOUT = "timeout"
    TRANSPORT_ERROR = "transport_error"


@dataclass(frozen=True)
class SpoolmanComponentAbsent:
    observed_at: datetime
    instance_id: UUID


@dataclass(frozen=True)
class SpoolmanNativeStatus:
    """Current native tracking facts, without evidence of a balance adjustment."""

    observed_at: datetime
    connected: bool
    active_spool_id: int | None
    pending_spool_ids: frozenset[int]


@dataclass(frozen=True)
class SpoolmanUnavailable:
    observed_at: datetime
    reason: SpoolmanUnavailableReason


type SpoolmanObservation = (
    SpoolmanComponentAbsent | SpoolmanNativeStatus | SpoolmanUnavailable
)


class InvalidSpoolmanResponse(ValueError):
    """Moonraker did not return all the required facts in their expected shape."""


class SpoolmanComponentState(StrEnum):
    ABSENT = "absent"
    LOADED = "loaded"
    FAILED = "failed"
    INCONSISTENT = "inconsistent"


def _result(payload: Mapping[str, object]) -> Mapping[str, object]:
    result = payload.get("result")
    if "error" in payload or not isinstance(result, Mapping):
        raise InvalidSpoolmanResponse
    return result


def _component_names(value: object) -> set[str]:
    if not isinstance(value, list) or not all(
        isinstance(name, str) and name and name == name.strip() for name in value
    ):
        raise InvalidSpoolmanResponse
    names = set(value)
    if len(names) != len(value):
        raise InvalidSpoolmanResponse
    return names


def spoolman_component(payload: Mapping[str, object]) -> SpoolmanComponentState:
    result = _result(payload)
    components = _component_names(result.get("components"))
    failed = _component_names(result.get("failed_components"))
    # Moonraker loads its own database before configuring optional components.
    # A missing core component cannot corroborate an optional route's 404.
    if (
        any(
            name != name.casefold() and name.casefold() in {"spoolman", "database"}
            for name in components | failed
        )
        or "database" in failed
    ):
        return SpoolmanComponentState.INCONSISTENT
    if "database" not in components:
        raise InvalidSpoolmanResponse
    if "spoolman" in failed:
        return SpoolmanComponentState.FAILED
    if "spoolman" in components:
        return SpoolmanComponentState.LOADED
    return SpoolmanComponentState.ABSENT


def _spool_id(value: object) -> int:
    if type(value) is not int or value <= 0:
        raise InvalidSpoolmanResponse
    return value


def native_spoolman_status(
    payload: Mapping[str, object], observed_at: datetime
) -> SpoolmanNativeStatus:
    result = _result(payload)
    connected = result.get("spoolman_connected")
    pending = result.get("pending_reports")
    if not isinstance(connected, bool) or not isinstance(pending, list):
        raise InvalidSpoolmanResponse
    if "spool_id" not in result:
        raise InvalidSpoolmanResponse
    active = result["spool_id"]
    active_spool_id = None if active is None else _spool_id(active)
    pending_spool_ids: set[int] = set()
    for report in pending:
        if not isinstance(report, Mapping):
            raise InvalidSpoolmanResponse
        spool = _spool_id(report.get("spool_id"))
        used = report.get("filament_used")
        if (
            not isinstance(used, (int, float))
            or isinstance(used, bool)
            or (isinstance(used, float) and not isfinite(used))
            or used <= 0
            or spool in pending_spool_ids
        ):
            raise InvalidSpoolmanResponse
        pending_spool_ids.add(spool)
    return SpoolmanNativeStatus(
        observed_at, connected, active_spool_id, frozenset(pending_spool_ids)
    )


def moonraker_instance_id(payload: Mapping[str, object]) -> UUID:
    result = _result(payload)
    value = result.get("value")
    if (
        result.get("namespace") != "moonraker"
        or result.get("key") != "instance_id"
        or not isinstance(value, str)
        or re.fullmatch(r"[a-fA-F0-9]{32}", value) is None
    ):
        raise InvalidSpoolmanResponse
    instance_id = UUID(hex=value)
    if not instance_id.int:
        raise InvalidSpoolmanResponse
    return instance_id
