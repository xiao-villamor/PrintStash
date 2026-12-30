"""Read-only local UltiMaker v1 status for printers exposing the legacy API."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Never, Self

import httpx

from .catalog import PROVIDER_DEFINITIONS
from .history import HistoryPage, ProviderRun, RunOutcome
from .models import (
    ProviderError,
    ProviderId,
    UltiMakerConfig,
    telemetry_counter,
    telemetry_number,
)
from .monitoring import PollingMonitor, monitor_address, poll_transport
from .print_stage import PrintStage
from .ultimaker_pause import PAUSE_SOURCE_PATH, pause_stage

_RESULTS = {"Finished": "complete", "Aborted": "cancelled", "Failed": "error"}
_PRINTER_STATES = {
    "booting": "busy",
    "waiting_for_peripherals": "busy",
    "idle": "standby",
    "printing": "busy",
    "error": "attention",
    "maintenance": "busy",
}
_JOB_STATES = {
    "printing": "printing",
    "pausing": "printing",
    "paused": "paused",
    "resuming": "paused",
    "pre_print": "busy",
    "post_print": "busy",
    "wait_user_action": "busy",
    "wait_cleanup": "busy",
}


_JOB_STATE_PATH = "/api/v1/print_job/state"
_PAUSE_SOURCE_SECONDS = 2.0


def ultimaker_address(value: str) -> httpx.URL:
    return monitor_address(value, "ultimaker")


def _invalid() -> ProviderError:
    return ProviderError("ultimaker_invalid_response", code="provider_invalid_response")


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise _invalid()
    return result


def _invalid_constant(_: str) -> Never:
    raise _invalid()


async def _document(response: httpx.Response) -> object:
    content = bytearray()
    async for chunk in response.aiter_bytes():
        if len(content) + len(chunk) > 1024 * 1024:
            raise _invalid()
        content.extend(chunk)
    try:
        body = json.loads(
            content, object_pairs_hook=_unique_fields, parse_constant=_invalid_constant
        )
    except ValueError, RecursionError:
        raise _invalid() from None
    return body


def _state(native: object, states: dict[str, str]) -> str:
    if not isinstance(native, str) or native not in states:
        raise _invalid()
    return states[native]


def _filename(value: object) -> str | None:
    if (
        isinstance(value, str)
        and len(value) <= 4096
        and value.isprintable()
        and value.strip() not in ("", ".", "..")
        and not any(c in value for c in "/\\:?#")
    ):
        return value
    return None


def _run_id(value: object) -> str | None:
    if isinstance(value, str) and re.fullmatch(
        r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value
    ):
        return value
    return None


def _number(value: object) -> float | None:
    return telemetry_number(value) if type(value) in (int, float) else None


def _temperature(value: object) -> float | None:
    reading = _number(value)
    return reading if reading is not None and -273 < reading < 2000 else None


def _heater(source: object) -> dict[str, float | None]:
    pair = source.get("temperature") if isinstance(source, dict) else None
    if not isinstance(pair, dict):
        return {"temperature": None, "target": None}
    return {
        "temperature": _temperature(pair.get("current")),
        "target": _temperature(pair.get("target")),
    }


def _hardware(printer: dict[str, object]) -> dict[str, dict[str, float | None]]:
    readings = {"heater_bed": _heater(printer.get("bed")), "extruder": _heater(None)}
    heads = printer.get("heads")
    if not isinstance(heads, list):
        return readings
    index = 0
    for head in heads:
        if not isinstance(head, dict) or not isinstance(
            extruders := head.get("extruders"), list
        ):
            break
        for extruder in extruders:
            if isinstance(extruder, dict) and isinstance(extruder.get("hotend"), dict):
                pair = _heater(extruder["hotend"])
                if index == 0:
                    readings["extruder"] = pair
                readings[f"temperature_sensor nozzle T{index}"] = pair
            index += 1
    return readings


def _job_status(
    machine: str, job: dict[str, object] | None, stage: PrintStage | None = None
) -> dict[str, Any]:
    if job is None or job.get("state") == "none":
        return {
            "print_stats": {
                "state": machine,
                "stage": None,
                "filename": None,
                "run_id": None,
                "total_duration": None,
            },
            "virtual_sdcard": {"progress": None},
        }
    native = job.get("state")
    state = _state(native, _JOB_STATES)
    result = job.get("result")
    if native == "wait_cleanup" and isinstance(result, str):
        state = _RESULTS.get(result, state)
    progress = _number(job.get("progress"))
    elapsed = job.get("time_elapsed")
    return {
        "print_stats": {
            "state": state,
            "stage": stage,
            "filename": _filename(job.get("name")),
            "run_id": _run_id(job.get("uuid")),
            "total_duration": telemetry_counter(elapsed)
            if type(elapsed) is int
            else None,
        },
        "virtual_sdcard": {
            "progress": progress
            if progress is not None and 0 <= progress <= 1
            else None
        },
    }


_OUTCOMES = {
    "Finished": RunOutcome.COMPLETED,
    "Aborted": RunOutcome.CANCELLED,
    "Failed": RunOutcome.FAILED,
}
_HISTORY_PATH = "/api/v1/history/print_jobs"
_PAGE_SIZE = 50
_MAX_HISTORY = 5000


def _instant(value: object) -> datetime:
    """Legacy printers omit the offset on their UTC system clock."""
    if not isinstance(value, str) or not re.match(
        r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", value
    ):
        raise _invalid()
    try:
        instant = datetime.fromisoformat(value)
        if instant.tzinfo is None:
            return instant.replace(tzinfo=UTC)
        return instant.astimezone(UTC)
    except ValueError, OverflowError:
        raise _invalid() from None


def _history_run(item: object) -> ProviderRun | None:
    if not isinstance(item, dict):
        raise _invalid()
    result = item.get("result")
    if not isinstance(result, str) or result not in _OUTCOMES:
        return None
    run_id = _run_id(item.get("uuid"))
    filename = _filename(item.get("name"))
    if run_id is None or filename is None:
        raise _invalid()
    started = _instant(item.get("datetime_started"))
    end = item.get("datetime_finished")
    finished = None if end in ("", None) else _instant(end)
    if finished is not None and finished < started:
        raise _invalid()
    elapsed = _number(item.get("time_elapsed"))
    return ProviderRun(
        filename=filename,
        run_id=run_id,
        started_at=started,
        finished_at=finished,
        outcome=_OUTCOMES[result],
        status=result,
        total_duration_s=elapsed
        if elapsed is not None and 0 <= elapsed <= 2**31 - 1
        else None,
    )


@dataclass(frozen=True)
class _Continuation:
    config: UltiMakerConfig
    boundary: datetime
    snapshot: tuple[ProviderRun, ...]


class UltiMakerClient(PollingMonitor):
    capabilities = PROVIDER_DEFINITIONS[ProviderId.ULTIMAKER].capabilities

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = UltiMakerConfig(base_url)
        self._timeout = httpx.Timeout(timeout)
        self._transport = transport
        self._continuation: _Continuation | None = None

    @classmethod
    def from_config(
        cls,
        config: UltiMakerConfig,
        *,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> Self:
        return cls(config.base_url, timeout=timeout, transport=transport)

    async def _get(self, transport: httpx.AsyncBaseTransport, url: httpx.URL) -> object:
        request = httpx.Request(
            "GET", url, extensions={"timeout": self._timeout.as_dict()}
        )
        response = await transport.handle_async_request(request)
        try:
            if response.status_code in {401, 403}:
                raise ProviderError(
                    "ultimaker_authentication_failed",
                    code="provider_authentication_failed",
                )
            if response.status_code == 404:
                if url.path in ("/api/v1/print_job", _JOB_STATE_PATH):
                    return None
                raise ProviderError(
                    "ultimaker_endpoint_not_supported",
                    code="provider_endpoint_not_supported",
                )
            if not response.is_success:
                raise ProviderError(
                    "ultimaker_http_error", code="provider_transport_error"
                )
            if response.status_code != 200:
                raise _invalid()
            document = await _document(response)
            if document is None:
                raise _invalid()
            return document
        finally:
            await response.aclose()

    @asynccontextmanager
    async def _connection(
        self,
    ) -> AsyncGenerator[tuple[httpx.AsyncBaseTransport, httpx.URL]]:
        config = self._require_config(UltiMakerConfig)
        try:
            origin = ultimaker_address(config.base_url)
            async with poll_transport(self._transport) as transport:
                yield transport, origin
        except httpx.TimeoutException:
            raise ProviderError("ultimaker_timeout", code="provider_timeout") from None
        except httpx.HTTPError, httpx.InvalidURL, ValueError:
            raise ProviderError(
                "ultimaker_transport_error", code="provider_transport_error"
            ) from None

    async def job_state(self) -> object:
        """The state of the current job in the printer's own word, or None."""
        async with self._connection() as (transport, origin):
            return await self._get(transport, origin.join(_JOB_STATE_PATH))

    async def _status(self) -> dict[str, Any]:
        async with self._connection() as (transport, origin):
            printer = await self._get(transport, origin.join("/api/v1/printer"))
            if not isinstance(printer, dict):
                raise _invalid()
            machine = _state(printer.get("status"), _PRINTER_STATES)
            job = await self._get(transport, origin.join("/api/v1/print_job"))
            if job is not None and not isinstance(job, dict):
                raise _invalid()
            stage = None
            if job is not None and job.get("state") == "paused":
                stage = await self._pause_stage(transport, origin)
        return {**_hardware(printer), **_job_status(machine, job, stage)}

    async def _pause_stage(
        self, transport: httpx.AsyncBaseTransport, origin: httpx.URL
    ) -> PrintStage | None:
        """Who paused the print. Without a prompt answer the print is still paused."""
        try:
            async with asyncio.timeout(_PAUSE_SOURCE_SECONDS):
                source = await self._get(transport, origin.join(PAUSE_SOURCE_PATH))
        except ProviderError, httpx.HTTPError, TimeoutError:
            return None
        return pause_stage(source)

    async def _history(self) -> tuple[ProviderRun, ...]:
        """Read a bounded snapshot before slicing the printer's newest-first history."""
        by_id: dict[str, ProviderRun] = {}
        previous_page: list[object] | None = None
        async with self._connection() as (transport, origin):
            for offset in range(0, _MAX_HISTORY + 1, _PAGE_SIZE):
                url = origin.join(_HISTORY_PATH).copy_merge_params(
                    {"offset": offset, "count": _PAGE_SIZE}
                )
                items = await self._get(transport, url)
                if not isinstance(items, list) or len(items) > _PAGE_SIZE:
                    raise _invalid()
                if items == previous_page:
                    raise _invalid()
                previous_page = items
                for item in items:
                    run = _history_run(item)
                    if run is None:
                        continue
                    assert run.run_id is not None
                    if by_id.setdefault(run.run_id, run) != run:
                        raise _invalid()
                if offset + len(items) > _MAX_HISTORY:
                    break
                if len(items) < _PAGE_SIZE:
                    return tuple(
                        sorted(
                            by_id.values(),
                            key=lambda run: (run.started_at, run.run_id or ""),
                        )
                    )
        raise ProviderError(
            "ultimaker_history_limit", code="provider_history_incomplete"
        )

    async def print_history(self, *, since: datetime | None, limit: int) -> HistoryPage:
        if limit < 1:
            raise ValueError("history limit must be positive")
        config = self._require_config(UltiMakerConfig)
        previous, self._continuation = self._continuation, None
        if (
            previous is not None
            and since is not None
            and previous.config == config
            and timedelta() <= previous.boundary - since <= timedelta(microseconds=1)
        ):
            snapshot = previous.snapshot
        else:
            snapshot = await self._history()
        runs = tuple(run for run in snapshot if since is None or run.started_at > since)
        if len(runs) > limit:
            self._continuation = _Continuation(
                config, runs[limit - 1].started_at, snapshot
            )
        return HistoryPage(runs=runs[:limit], complete=len(runs) <= limit)
