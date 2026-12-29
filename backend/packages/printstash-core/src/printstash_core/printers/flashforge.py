"""Read-only LAN status for Flashforge Adventurer 5M, AD5X and Creator 5 families."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any, Self

import httpx

from ..filament import total_slicer_grams
from .dialing import http_client
from .flashforge_station import flashforge_station_status
from .models import (
    CHAMBER_SENSOR,
    FlashForgeConfig,
    ProviderError,
    remaining_minutes,
    telemetry_counter,
    telemetry_number,
)
from .monitoring import (
    MONITORING_CAPABILITIES,
    PollingMonitor,
    monitor_address,
    poll_transport,
)

FLASHFORGE_CAPABILITIES = MONITORING_CAPABILITIES
HttpClientFactory = Callable[..., httpx.AsyncClient]

_STATES = {
    "ready": "standby",
    "printing": "printing",
    "heating": "printing",
    "pausing": "printing",
    "pause": "paused",
    "paused": "paused",
    "completed": "complete",
    "cancel": "cancelled",
    "error": "attention",
    "canceling": "busy",
    "busy": "busy",
    "calibrate_doing": "busy",
    "downloading": "busy",
    "cloud_slicing": "busy",
    "sending": "busy",
    "unzipping": "busy",
    "loading": "busy",
}


def flashforge_address(url: str) -> httpx.URL:
    return monitor_address(url, "flashforge")


def _invalid_response() -> ProviderError:
    return ProviderError(
        "flashforge_invalid_response", code="provider_invalid_response"
    )


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise _invalid_response()
    return fields


def _detail(response: httpx.Response) -> Mapping[str, object]:
    if response.status_code in {401, 403}:
        raise ProviderError(
            "flashforge_authentication_failed", code="provider_authentication_failed"
        )
    if response.status_code == 404:
        raise ProviderError(
            "flashforge_endpoint_not_supported", code="provider_endpoint_not_supported"
        )
    if response.status_code != 200:
        raise ProviderError("flashforge_http_error", code="provider_transport_error")
    try:
        body = response.json(object_pairs_hook=_unique_fields)
    except ValueError, RecursionError:
        raise _invalid_response() from None
    if not isinstance(body, dict) or type(body.get("code")) is not int:
        raise _invalid_response()
    match body["code"]:
        case 1:
            raise ProviderError(
                "flashforge_authentication_failed",
                code="provider_authentication_failed",
            )
        case -2:
            raise ProviderError(
                "flashforge_lan_unavailable", code="provider_endpoint_not_supported"
            )
        case 0:
            detail = body.get("detail")
            if not isinstance(detail, dict):
                raise _invalid_response()
            return detail
        case _:
            raise ProviderError("flashforge_request_refused")


def _filename(value: object, config: FlashForgeConfig) -> str | None:
    if value is None or value == "" or (isinstance(value, str) and value.isspace()):
        return None
    if (
        not isinstance(value, str)
        or not value.isprintable()
        or len(value) > 4096
        or value in {".", ".."}
        or "/" in value
        or "\\" in value
        or config.serial in value
        or config.check_code in value
    ):
        raise _invalid_response()
    return value


def _layers(job: Mapping[str, object]) -> tuple[int | None, int | None]:
    current = telemetry_counter(job.get("printLayer"))
    total = telemetry_counter(job.get("targetPrintLayer"))
    if current and total and current > total:
        return None, None
    return current or None, total or None


def _override(detail: Mapping[str, object]) -> float | None:
    speed = telemetry_counter(detail.get("printSpeedAdjust"))
    limit = 500 if detail.get("pid") in (38, "0026") else 150
    return speed / 100 if speed is not None and 50 <= speed <= limit else None


def _estimated_grams(job: Mapping[str, object]) -> float | None:
    if (
        job.get("pid") not in (None, 35, 36, 38, "0023", "0024", "0026")
        or telemetry_counter(job.get("nozzleCnt", 1)) != 1
        or "nozzleTemps" in job
        or "nozzleTargetTemps" in job
        or telemetry_number(job.get("estimatedLeftWeight", 0)) != 0
    ):
        return None
    return (
        total_slicer_grams([telemetry_number(job.get("estimatedRightWeight"))]) or None
    )


def _tool_reading(values: object, index: int) -> float | None:
    if not isinstance(values, list) or len(values) != 4:
        return None
    return telemetry_number(values[index])


def _hotends(detail: Mapping[str, object]) -> dict[str, Any]:
    pid = detail.get("pid")
    pro = pid in (41, "0029", "29")
    if not pro and pid not in (40, "0028", "28") and detail.get("nozzleCnt") != 4:
        return {
            "extruder": {
                "temperature": telemetry_number(detail.get("rightTemp")),
                "target": telemetry_number(detail.get("rightTargetTemp")),
            }
        }
    station = detail.get("matlStationInfo")
    slot = (
        telemetry_counter(station.get("currentSlot"))
        if isinstance(station, Mapping)
        else None
    )
    status: dict[str, Any] = {
        "extruder": {"temperature": None, "target": None},
        "toolhead": {"extruder": None},
    }
    for index in range(4):
        heater = {
            "temperature": _tool_reading(detail.get("nozzleTemps"), index),
            "target": _tool_reading(detail.get("nozzleTargetTemps"), index),
        }
        status[f"temperature_sensor nozzle T{index}"] = heater
        if slot == index + 1:
            status["extruder"] = heater.copy()
            status["toolhead"] = {
                "extruder": f"extruder{index}" if index else "extruder"
            }
    if pro:
        current = telemetry_number(detail.get("chamberTemp"))
        target = telemetry_number(detail.get("chamberTargetTemp"))
        status[CHAMBER_SENSOR] = {
            "temperature": current if current is not None and current > 0 else None,
            "target": target if target is not None and target >= 0 else None,
        }
    return status


def _normalize(
    detail: Mapping[str, object], config: FlashForgeConfig
) -> dict[str, Any]:
    native = detail.get("status")
    if not isinstance(native, str) or not native:
        raise _invalid_response()
    state = _STATES.get(native, "unknown")
    active = state in {"printing", "paused"}
    job = detail if active or state in {"complete", "cancelled"} else {}
    current, total = _layers(job) if active else (None, None)
    filename = _filename(job.get("printFileName"), config)
    estimate = _estimated_grams(job) if filename and state != "cancelled" else None
    progress = telemetry_number(job.get("printProgress"))
    fan = telemetry_number(detail.get("coolingFanSpeed"))
    return {
        "print_stats": {
            "state": state,
            "filename": filename,
            "slicer_filament_g": estimate,
            "print_duration": telemetry_counter(job.get("printDuration")),
            "remaining_minutes": remaining_minutes(job.get("estimatedTime"))
            if native == "printing"
            else None,
            "external_current_layer": current,
            "external_total_layers": total,
        },
        "virtual_sdcard": {
            "progress": progress
            if progress is not None and 0 <= progress <= 1
            else None
        },
        "heater_bed": {
            "temperature": telemetry_number(detail.get("platTemp")),
            "target": telemetry_number(detail.get("platTargetTemp")),
        },
        **_hotends(detail),
        **flashforge_station_status(detail),
        "gcode_move": {"speed_factor": _override(detail)},
        "fan": {"speed": fan / 100 if fan is not None and 0 <= fan <= 100 else None},
    }


def _product_code(pid: object) -> str | None:
    if type(pid) is int and 0 <= pid <= 0xFFFF:
        return f"{pid:04x}"
    if isinstance(pid, str) and re.fullmatch(r"[0-9a-fA-F]{1,4}", pid):
        return pid.lower().zfill(4)
    return None


class FlashForgeClient(PollingMonitor):
    def __init__(
        self,
        base_url: str,
        *,
        serial: str,
        check_code: str,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
        http_client_factory: HttpClientFactory = http_client,
    ) -> None:
        self.config = FlashForgeConfig(base_url, serial, check_code)
        self._timeout = timeout
        self._transport = transport
        self._http_client_factory = http_client_factory

    @classmethod
    def from_config(
        cls,
        config: FlashForgeConfig,
        *,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
        http_client_factory: HttpClientFactory = http_client,
    ) -> Self:
        return cls(
            config.base_url,
            serial=config.serial,
            check_code=config.check_code,
            timeout=timeout,
            transport=transport,
            http_client_factory=http_client_factory,
        )

    async def _read(self) -> Mapping[str, object]:
        config = self._require_config(FlashForgeConfig)
        try:
            address = flashforge_address(config.base_url)
            async with self._http_client_factory(
                base_url=address,
                timeout=self._timeout,
                transport=poll_transport(self._transport),
                trust_env=False,
            ) as client:
                response = await client.post(
                    "/detail",
                    json={
                        "serialNumber": config.serial,
                        "checkCode": config.check_code,
                    },
                    follow_redirects=False,
                )
        except httpx.TimeoutException:
            raise ProviderError("flashforge_timeout", code="provider_timeout") from None
        except httpx.HTTPError, httpx.InvalidURL, ValueError:
            raise ProviderError(
                "flashforge_transport_error", code="provider_transport_error"
            ) from None
        return _detail(response)

    async def _status(self) -> dict[str, Any]:
        return _normalize(await self._read(), self._require_config(FlashForgeConfig))

    async def model_code(self) -> str | None:
        return _product_code((await self._read()).get("pid"))
