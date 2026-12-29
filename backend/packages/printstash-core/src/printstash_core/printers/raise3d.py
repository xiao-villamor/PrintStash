"""Read-only RaiseTouch Remote Access API for developer-enabled Pro2 printers."""

from __future__ import annotations

import asyncio
import hashlib
import re
from dataclasses import dataclass
from enum import StrEnum
from time import time_ns
from typing import Any, Never, Self

import httpx

from .history import LastRun
from .models import (
    ProviderError,
    Raise3DConfig,
    remaining_minutes,
    telemetry_counter,
    telemetry_number,
)
from .monitoring import PollingMonitor, monitor_address, poll_transport


def raise3d_address(value: str) -> httpx.URL:
    return monitor_address(value, "raise3d")


class _Endpoint(StrEnum):
    LOGIN = "/v1/login"
    STATUS = "/v1/printer/runningstatus"
    JOB = "/v1/job/currentjob"
    BASIC = "/v1/printer/basic"
    LEFT = "/v1/printer/nozzle1"
    RIGHT = "/v1/printer/nozzle2"


@dataclass(frozen=True, repr=False)
class _Session:
    config: Raise3DConfig
    token: str


class _ExpiredToken(Exception):
    pass


def _authentication_failed() -> ProviderError:
    return ProviderError(
        "raise3d_authentication_failed", code="provider_authentication_failed"
    )


def _invalid() -> ProviderError:
    return ProviderError("raise3d_invalid_response", code="provider_invalid_response")


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise _invalid()
    return result


def _check_error(code: int) -> Never:
    if code == 401:
        raise _ExpiredToken
    if code in (403, 10000):
        raise _authentication_failed()
    if code == 404:
        raise ProviderError(
            "raise3d_endpoint_not_supported", code="provider_endpoint_not_supported"
        )
    raise ProviderError("raise3d_http_error", code="provider_transport_error")


def _data(response: httpx.Response, endpoint: _Endpoint) -> dict[str, Any]:
    try:
        body = response.json(object_pairs_hook=_unique_fields)
    except ValueError, RecursionError:
        raise _invalid() from None
    if not isinstance(body, dict) or type(body.get("status")) is not int:
        raise _invalid()
    if body["status"] == 0:
        error = body.get("error")
        if not isinstance(error, dict) or type(error.get("code")) is not int:
            raise _invalid()
        if error["code"] == 404 and endpoint is _Endpoint.RIGHT:
            return {}
        _check_error(error["code"])
    if body["status"] != 1 or "error" in body or not isinstance(body.get("data"), dict):
        raise _invalid()
    return body["data"]


def _login_params(password: str) -> dict[str, str]:
    """RaiseTouch requires MD5 over the lowercase SHA-1 hex string and Unix milliseconds."""
    timestamp = str(time_ns() // 1_000_000)
    message = f"password={password}&timestamp={timestamp}".encode()
    digest = hashlib.sha1(message).hexdigest()
    return {"sign": hashlib.md5(digest.encode()).hexdigest(), "timestamp": timestamp}


def _state(machine: object, job: object) -> str:
    match machine:
        case "running":
            return "printing"
        case "paused":
            return "paused"
        case "busy":
            return "busy"
        case "error":
            return "attention"
        case "idle" | "completed":
            match job:
                case "completed":
                    return "complete"
                case "stopped":
                    return "cancelled"
                case _:
                    return "standby"
        case _:
            raise _invalid()


def _text(value: object) -> str | None:
    if (
        isinstance(value, str)
        and len(value) <= 4096
        and value.isprintable()
        and value.strip()
    ):
        return value
    return None


def _filename(value: object, job_id: str | None, session: _Session) -> str | None:
    path = _text(value)
    if not path or any(char in path for char in ":\\?#%"):
        return None
    parts = path.split("/")
    name = parts[-1]
    if not name.strip() or "." in parts or ".." in parts:
        return None
    identifiers = job_id.split("_", 2)[:-1] if job_id else []
    private = (session.config.password, session.token, job_id, *identifiers)
    folded = name.casefold()
    if any(secret and secret.casefold() in folded for secret in private):
        return None
    if re.search(r"[a-fA-F0-9]{32}", name):
        return None
    return name


def _counter(value: object) -> int | None:
    return telemetry_counter(value) if type(value) is int else None


def _number(value: object) -> float | None:
    return telemetry_number(value) if type(value) in (float, int) else None


def _percent(value: object) -> float | None:
    number = _number(value)
    return number / 100 if number is not None and 0 <= number <= 100 else None


def _temperature(value: object) -> float | None:
    number = _number(value)
    return number if number is not None and -273 < number < 2000 else None


def _heater(readings: dict[str, Any], kind: str) -> dict[str, float | None]:
    return {
        "temperature": _temperature(readings.get(f"{kind}_cur_temp")),
        "target": _temperature(readings.get(f"{kind}_tar_temp")),
    }


def _job_status(
    machine: object, job: dict[str, Any], session: _Session
) -> dict[str, Any]:
    native = job.get("job_status")
    state = _state(machine, native)
    if state not in ("complete", "cancelled") and not (
        state in ("printing", "paused") and native == machine
    ):
        job = {}
    job_id = _text(job.get("job_id"))
    elapsed = _counter(job.get("printed_time"))
    estimate = _counter(job.get("total_time"))
    current = _counter(job.get("printed_layer")) or None
    total = _counter(job.get("total_layer")) or None
    if current and total and current > total:
        current = total = None
    eta = None
    if state in ("printing", "paused") and elapsed is not None and estimate:
        eta = remaining_minutes(estimate - elapsed)
    return {
        "print_stats": {
            "state": state,
            "filename": _filename(job.get("file_name"), job_id, session),
            "run_id": hashlib.sha256(job_id.encode()).hexdigest() if job_id else None,
            "total_duration": elapsed,
            "remaining_minutes": eta,
            "external_current_layer": current,
            "external_total_layers": total,
        },
        "virtual_sdcard": {"progress": _percent(job.get("print_progress"))},
    }


class Raise3DClient(PollingMonitor):
    def __init__(
        self,
        base_url: str,
        *,
        password: str,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = Raise3DConfig(base_url, password)
        self._timeout = httpx.Timeout(timeout)
        self._transport = transport
        self._session: _Session | None = None
        self._lock = asyncio.Lock()
        self._run: tuple[str | None, str | None] | None = None
        self._shows_finished_job = False

    @classmethod
    def from_config(
        cls,
        config: Raise3DConfig,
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
        origin: httpx.URL,
        endpoint: _Endpoint,
        params: dict[str, str],
    ) -> dict[str, Any]:
        request = httpx.Request(
            "GET",
            origin.join(endpoint),
            params=params,
            extensions={"timeout": self._timeout.as_dict()},
        )
        response = await transport.handle_async_request(request)
        try:
            if not response.is_success:
                _check_error(response.status_code)
            if response.status_code != 200:
                raise _invalid()
            await response.aread()
            return _data(response, endpoint)
        finally:
            await response.aclose()

    async def _login(
        self,
        transport: httpx.AsyncBaseTransport,
        origin: httpx.URL,
        config: Raise3DConfig,
    ) -> _Session:
        try:
            login = await self._get(
                transport, origin, _Endpoint.LOGIN, _login_params(config.password)
            )
        except _ExpiredToken:
            raise _authentication_failed() from None
        token = _text(login.get("token"))
        if not token or not all("!" <= c <= "~" for c in token):
            raise _invalid()
        return _Session(config, token)

    async def write_token(self, transport: httpx.AsyncBaseTransport) -> str:
        config = self._require_config(Raise3DConfig)
        return (
            await self._login(transport, raise3d_address(config.base_url), config)
        ).token

    async def last_run(self) -> LastRun:
        """The newest run, without a state while its view keeps a new job out."""
        shown = (await self.query_snapshot()).print
        return LastRun(
            state=None if self._shows_finished_job else shown.state,
            filename=shown.filename,
            run_id=shown.run_id,
        )

    async def running_status(
        self, transport: httpx.AsyncBaseTransport, token: str
    ) -> object:
        """What the printer is doing, in its own word."""
        config = self._require_config(Raise3DConfig)
        origin = raise3d_address(config.base_url)
        try:
            machine = await self._get(
                transport, origin, _Endpoint.STATUS, {"token": token}
            )
        except _ExpiredToken:
            raise _authentication_failed() from None
        return machine.get("running_status")

    async def _status(self) -> dict[str, Any]:
        config = self._require_config(Raise3DConfig)
        try:
            origin = raise3d_address(config.base_url)
            async with self._lock, poll_transport(self._transport) as transport:
                for _ in range(2):
                    if self._session is None or self._session.config != config:
                        self._session = await self._login(transport, origin, config)
                    try:
                        return await self._poll(transport, origin, self._session)
                    except _ExpiredToken:
                        self._session = None
                raise _authentication_failed()
        except httpx.TimeoutException:
            raise ProviderError("raise3d_timeout", code="provider_timeout") from None
        except httpx.HTTPError, httpx.InvalidURL, ValueError:
            raise ProviderError(
                "raise3d_transport_error", code="provider_transport_error"
            ) from None

    def _following(self, status: dict[str, Any]) -> dict[str, Any]:
        """Keep naming the print while the printer pauses, resumes or stops it."""
        stats = status["print_stats"]
        if stats["state"] in ("printing", "paused"):
            self._run = stats["filename"], stats["run_id"]
        elif stats["state"] not in ("busy", "attention"):
            self._run = None
        elif self._run is not None:
            stats["filename"], stats["run_id"] = self._run
        return status

    async def _poll(
        self, transport: httpx.AsyncBaseTransport, origin: httpx.URL, session: _Session
    ) -> dict[str, Any]:
        params = {"token": session.token}
        machine = await self._get(transport, origin, _Endpoint.STATUS, params)
        self._shows_finished_job = machine.get("running_status") == "completed"
        job = await self._get(transport, origin, _Endpoint.JOB, params)
        basic = await self._get(transport, origin, _Endpoint.BASIC, params)
        left = await self._get(transport, origin, _Endpoint.LEFT, params)
        right = await self._get(transport, origin, _Endpoint.RIGHT, params)
        primary = _heater(left, "nozzle")
        feed = _number(basic.get("feed_cur_rate"))
        return {
            **self._following(_job_status(machine.get("running_status"), job, session)),
            "extruder": primary,
            "temperature_sensor nozzle T0": primary.copy(),
            "temperature_sensor nozzle T1": _heater(right, "nozzle"),
            "heater_bed": _heater(basic, "heatbed"),
            "fan": {"speed": _percent(basic.get("fan_cur_speed"))},
            "gcode_move": {
                "speed_factor": feed / 100
                if feed is not None and 1 <= feed <= 350
                else None
            },
        }
