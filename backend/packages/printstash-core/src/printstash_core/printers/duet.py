"""Read-only Duet 3 SBC telemetry via the Duet Software Framework HTTP API."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from typing import Any, Self

import httpx

from .models import (
    CHAMBER_HEATER,
    DuetConfig,
    ProviderError,
    remaining_minutes,
    telemetry_counter,
    telemetry_number,
)
from .monitoring import PollingMonitor, monitor_address, poll_transport


def duet_address(url: str) -> httpx.URL:
    return monitor_address(url, "duet")


def _invalid() -> ProviderError:
    return ProviderError("duet_invalid_response", code="provider_invalid_response")


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise _invalid()
    return result


def _object(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json(object_pairs_hook=_unique_fields)
    except ValueError, RecursionError:
        raise _invalid() from None
    if not isinstance(body, dict):
        raise _invalid()
    return body


def _session_key(response: httpx.Response) -> str:
    key = _object(response).get("sessionKey")
    if (
        not isinstance(key, str)
        or not 1 <= len(key) <= 4096
        or not all("!" <= c <= "~" for c in key)
    ):
        raise _invalid()
    return key


_STATES = {
    "idle": "standby",
    "processing": "printing",
    "pausing": "printing",
    "paused": "paused",
    "held": "paused",
    "resuming": "paused",
    "starting": "busy",
    "updating": "busy",
    "busy": "busy",
    "cancelling": "busy",
    "changingTool": "busy",
    "simulating": "busy",
    "off": "attention",
    "halted": "attention",
}
_CLOSING = ("busy", "cancelling", "changingTool")
_FAREWELL_S = 3


def _mapping(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _counter(value: object) -> int | None:
    return telemetry_counter(value) if type(value) is int else None


def _filename(value: object, password: str | None, key: str) -> str | None:
    if not isinstance(value, str) or len(value) > 4096 or not value.isprintable():
        return None
    parts = value.split("/")
    name = parts[-1]
    if (
        not name.strip()
        or "\\" in value
        or ".." in parts
        or "." in parts
        or key in name
        or (password and password in name)
    ):
        return None
    return name


def _last_result(
    job: dict[str, Any], password: str | None, key: str
) -> tuple[str, str | None, int | None]:
    name = _filename(job.get("lastFileName"), password, key)
    duration = _counter(job.get("lastDuration"))
    file = job.get("file") if job.get("file") is not None else {}
    if (
        name
        and duration is not None
        and job.get("lastFileSimulated") is False
        and job.get("duration") is None
        and isinstance(file, dict)
        and file.get("fileName") is None
    ):
        match job.get("lastFileAborted"), job.get("lastFileCancelled"):
            case False, False:
                return "complete", name, duration
            case True, False:
                return "error", name, duration
            case False, True:
                return "cancelled", name, duration
            case _:
                return "standby", None, None
    return "standby", None, None


def _eta(job: dict[str, Any]) -> int | None:
    times = _mapping(job.get("timesLeft"))
    for source in ("slicer", "filament", "file"):
        if (seconds := _counter(times.get(source))) is not None:
            return remaining_minutes(seconds)
    return None


def _progress(position: object, size: object) -> dict[str, int | float | None]:
    if (
        type(position) is int
        and type(size) is int
        and 0 <= position <= size < 2**63
        and size
    ):
        return {
            "progress": position / size,
            "file_position": position,
            "file_size": size,
        }
    return {"progress": None, "file_position": None, "file_size": None}


def _number(value: object) -> float | None:
    return telemetry_number(value) if type(value) in (float, int) else None


def _at(values: object, index: object = 0) -> object:
    if isinstance(values, list) and type(index) is int and 0 <= index < len(values):
        return values[index]
    return None


def _tool(tools: object, number: object) -> dict[str, Any]:
    if not isinstance(tools, list) or _counter(number) is None:
        return {}
    matches = [
        tool
        for tool in tools
        if isinstance(tool, dict) and _counter(tool.get("number")) == number
    ]
    return matches[0] if len(matches) == 1 else {}


def _heater_index(heat: dict[str, Any], kind: str) -> object:
    mapping = heat.get(kind + "HeaterMapping")
    if mapping:
        return _at(_at(mapping))
    return _at(heat.get(kind + "Heaters"))


def _temperature(value: object) -> float | None:
    temp = _number(value)
    return temp if temp is not None and -273 < temp < 2000 else None


def _heater(heaters: object, index: object) -> dict[str, float | None]:
    heater = _mapping(_at(heaters, index))
    state = heater.get("state")
    reading = _temperature(heater.get("current"))
    if state == "off":
        target = 0
    elif state in ("active", "standby"):
        target = _temperature(heater.get(state))
    else:
        target = None
    return {"temperature": reading, "target": target}


def _hardware(model: dict[str, Any], machine: dict[str, Any]) -> dict[str, Any]:
    tool = _tool(model.get("tools"), machine.get("currentTool"))
    heat = _mapping(model.get("heat"))
    heaters = heat.get("heaters")
    fan = _mapping(_at(model.get("fans"), _at(tool.get("fans"))))
    speed = _number(fan.get("actualValue"))
    factor = _number(_mapping(model.get("move")).get("speedFactor"))
    return {
        "heater_bed": _heater(heaters, _heater_index(heat, "bed")),
        CHAMBER_HEATER: _heater(heaters, _heater_index(heat, "chamber")),
        "extruder": _heater(heaters, _at(tool.get("heaters"))),
        "fan": {"speed": speed if speed is not None and 0 <= speed <= 1 else None},
        "gcode_move": {
            "speed_factor": factor if factor is not None and factor >= 0.01 else None
        },
    }


def _normalize(model: dict[str, Any], password: str | None, key: str) -> dict[str, Any]:
    machine = _mapping(model.get("state"))
    native = machine.get("status")
    if native == "disconnected":
        raise ProviderError("duet_board_disconnected", code="provider_transport_error")
    if (
        not isinstance(native, str)
        or native not in _STATES
        or machine.get("machineMode", "FFF") != "FFF"
    ):
        raise _invalid()
    state = _STATES[native]
    job = _mapping(model.get("job"))
    active = job if state in ("printing", "paused") else {}
    file = _mapping(active.get("file"))
    if native == "idle":
        state, name, duration = _last_result(job, password, key)
    else:
        name = _filename(file.get("fileName"), password, key)
        duration = _counter(active.get("duration"))
    current = _counter(active.get("layer")) or None
    total = _counter(file.get("numLayers")) or None
    if current and total and current > total:
        current = total = None
    return {
        **_hardware(model, machine),
        "print_stats": {
            "state": state,
            "filename": name,
            "print_duration": duration,
            "remaining_minutes": _eta(active),
            "external_current_layer": current,
            "external_total_layers": total,
        },
        "virtual_sdcard": _progress(active.get("filePosition"), file.get("size")),
    }


class DuetClient(PollingMonitor):
    def __init__(
        self,
        base_url: str,
        *,
        password: str | None = None,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = DuetConfig(base_url, password)
        self._timeout = httpx.Timeout(timeout)
        self._transport = transport
        self._last_job: dict[str, Any] | None = None

    @classmethod
    def from_config(
        cls,
        config: DuetConfig,
        *,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> Self:
        return cls(
            config.base_url,
            password=config.password,
            timeout=timeout,
            transport=transport,
        )

    async def _get(
        self,
        transport: httpx.AsyncBaseTransport,
        url: httpx.URL,
        *,
        key: str | None = None,
        expected: int = 200,
    ) -> httpx.Response:
        """Use the transport directly to keep the connect query out of HTTPX request logs."""
        request = httpx.Request(
            "GET",
            url,
            headers={"X-Session-Key": key} if key else {},
            extensions={"timeout": self._timeout.as_dict()},
        )
        response = await transport.handle_async_request(request)
        try:
            if response.status_code in {401, 403}:
                raise ProviderError(
                    "duet_authentication_failed", code="provider_authentication_failed"
                )
            if response.status_code == 404:
                raise ProviderError(
                    "duet_endpoint_not_supported",
                    code="provider_endpoint_not_supported",
                )
            if not response.is_success:
                raise ProviderError("duet_http_error", code="provider_transport_error")
            if response.status_code != expected:
                raise _invalid()
            await response.aread()
            return response
        finally:
            await response.aclose()

    async def _status(self) -> dict[str, Any]:
        try:
            return await self._poll()
        except httpx.TimeoutException:
            raise ProviderError("duet_timeout", code="provider_timeout") from None
        except httpx.HTTPError, httpx.InvalidURL, ValueError:
            raise ProviderError(
                "duet_transport_error", code="provider_transport_error"
            ) from None

    async def _poll(self) -> dict[str, Any]:
        async with (
            poll_transport(self._transport) as transport,
            self.session(transport) as key,
        ):
            model = await self._model(transport, key)
            return self._following(model, self._normalized(model, key))

    async def read(
        self, transport: httpx.AsyncBaseTransport, key: str
    ) -> dict[str, Any]:
        """Read the status inside a session that the caller holds."""
        return self._normalized(await self._model(transport, key), key)

    async def _model(
        self, transport: httpx.AsyncBaseTransport, key: str
    ) -> dict[str, Any]:
        origin = duet_address(self._require_config(DuetConfig).base_url)
        reply = await self._get(transport, origin.join("/machine/status"), key=key)
        return _object(reply)

    def _normalized(self, model: dict[str, Any], key: str) -> dict[str, Any]:
        return _normalize(model, self._require_config(DuetConfig).password, key)

    def _following(
        self, model: dict[str, Any], status: dict[str, Any]
    ) -> dict[str, Any]:
        """Hold the last reading of a print until the board can say how it ended.

        It cancels and runs its closing macro first, and it can turn idle a moment
        before DSF publishes the result, so one idle reading without it is held too.
        """
        stats = status["print_stats"]
        job = {key: status[key] for key in ("print_stats", "virtual_sdcard")}
        if stats["state"] in ("printing", "paused"):
            self._last_job = job
            return status
        held = self._last_job
        native = _mapping(model.get("state")).get("status")
        if native not in _CLOSING:
            self._last_job = None
        if held is None or native not in (*_CLOSING, "idle"):
            return status
        if native == "idle" and stats["filename"] == held["print_stats"]["filename"]:
            return status
        return {**status, **held}

    async def _connect(self, transport: httpx.AsyncBaseTransport) -> str:
        config = self._require_config(DuetConfig)
        connect = duet_address(config.base_url).join("/machine/connect")
        if config.password is not None:
            connect = connect.copy_add_param("password", config.password)
        return _session_key(await self._get(transport, connect))

    async def _disconnect(self, transport: httpx.AsyncBaseTransport, key: str) -> None:
        origin = duet_address(self._require_config(DuetConfig).base_url)
        await self._get(
            transport, origin.join("/machine/disconnect"), key=key, expected=204
        )

    @asynccontextmanager
    async def session(self, transport: httpx.AsyncBaseTransport) -> AsyncGenerator[str]:
        key = await self._connect(transport)
        completed = False
        try:
            yield key
            completed = True
        finally:
            try:
                await self._disconnect(transport, key)
            except ProviderError, httpx.HTTPError:
                if completed:
                    raise

    @asynccontextmanager
    async def command_session(
        self, transport: httpx.AsyncBaseTransport
    ) -> AsyncGenerator[str]:
        """A session whose end neither delays nor changes the result of a command."""
        key = await self._connect(transport)
        try:
            yield key
        finally:
            with suppress(TimeoutError, ProviderError, httpx.HTTPError):
                async with asyncio.timeout(_FAREWELL_S):
                    await self._disconnect(transport, key)
