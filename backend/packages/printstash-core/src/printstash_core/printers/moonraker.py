"""Framework-neutral Moonraker HTTP and WebSocket client."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from typing import Any, AsyncContextManager, Protocol, cast
from urllib.parse import quote
from weakref import WeakValueDictionary

import httpx
from websockets.exceptions import WebSocketException

from ..networking.http_address import require_http_address
from .contracts import PrinterClient, SnapshotCallback
from .dialing import http_client, printer_websocket
from .history import HistoryPage, LastRun, ProviderRun
from .material_stations import STATION_STATUS_KEY, StationTracker, StationUnread
from .models import (
    CHAMBER_HEATER,
    CHAMBER_SENSOR,
    Capability,
    MachineControlConflict,
    MachineControlError,
    MoonrakerConfig,
    MotionAxis,
    PrintArtifactFormat,
    PrintCommandFailure,
    PrinterConfig,
    PrinterControl,
    PrinterSnapshot,
    PrintObjects,
    ProviderCapabilities,
    ProviderError,
    ProviderId,
    StartRefusal,
    TuningControl,
    telemetry_counter,
)
from .moonraker_lanes import LANE_NAMESPACE, LanePace
from .moonraker_objects import (
    EXCLUDE_OBJECT_OBJECTS,
    PRINT_OBJECTS_QUERY,
    ObjectCounts,
    UnprovenSkips,
    print_objects,
    run_start,
    skip_script,
)
from .moonraker_runs import (
    HistoryEntryError,
    IdleTracker,
    RunTracker,
    ShutdownTracker,
    history_start,
    may_still_print,
    run_from_history_job,
)
from .moonraker_spoolman import (
    InvalidSpoolmanResponse,
    SpoolmanComponentAbsent,
    SpoolmanComponentState,
    SpoolmanObservation,
    SpoolmanUnavailable,
    SpoolmanUnavailableReason,
    moonraker_instance_id,
    native_spoolman_status,
    spoolman_component,
)
from .moonraker_variants import VariantStatus, has_spoolman, start_may_have_begun
from .qidi_box import QIDI_FILAMENTS_PATH, QidiFilaments, parse_qidi_filaments


class MoonrakerError(RuntimeError):
    """Raised when a Moonraker request fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        invalid_response: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.invalid_response = invalid_response


class _InvalidResponse(MoonrakerError):
    code = "provider_invalid_response"

    def __init__(self, message: str) -> None:
        super().__init__(message, invalid_response=True)


class _StartOutcomeUnknown(MoonrakerError):
    code = "dispatch_outcome_unknown"

    def __init__(self) -> None:
        super().__init__(self.code)


class _CommandOutcomeUnknown(MoonrakerError):
    code = "printer_command_outcome_unknown"

    def __init__(self) -> None:
        super().__init__(self.code)


class _AlreadyPrinting(MoonrakerError):
    """Klipper refused the start because a file from its SD card is printing."""

    code = StartRefusal.BUSY.value


class _CommandInProgress(MoonrakerError):
    code = PrintCommandFailure.IN_PROGRESS.value

    def __init__(self) -> None:
        super().__init__(self.code)


class _CommandUnconfirmed(MoonrakerError):
    """The command left for the printer, which has not said what came of it."""

    code = PrintCommandFailure.UNCONFIRMED.value

    def __init__(self) -> None:
        super().__init__(self.code)


class _KlipperUnavailable(MoonrakerError):
    """Moonraker still answers, but Klipper has not come back behind it."""


_GCODE_FILES_PATH = "/server/files/list?root=gcodes"
_SD_BUSY = re.compile(r"""(["'])message\1:\s*(["'])SD busy\2""")

_PRE_SEND_ERRORS = (
    httpx.PoolTimeout,
    httpx.ConnectTimeout,
    httpx.ConnectError,
    httpx.ProxyError,
    httpx.UnsupportedProtocol,
    httpx.LocalProtocolError,
    httpx.InvalidURL,
)


SUBSCRIPTIONS: dict[str, list[str] | None] = {
    "print_stats": [
        "state",
        "filename",
        "print_duration",
        "total_duration",
        "filament_used",
        "message",
    ],
    "virtual_sdcard": ["progress", "file_position", "file_size"],
    "heater_bed": ["temperature", "target"],
    "extruder": ["temperature", "target", "can_extrude"],
    CHAMBER_SENSOR: ["temperature"],
    CHAMBER_HEATER: ["temperature"],
    "toolhead": ["position", "homed_axes", "axis_minimum", "axis_maximum", "extruder"],
    "gcode_move": [
        "gcode_position",
        "speed_factor",
        "extrude_factor",
        "absolute_coordinates",
        "absolute_extrude",
    ],
    "fan": ["speed"],  # Optional Klipper object; absent hardware returns no speed.
    "idle_timeout": ["state"],
    "webhooks": ["state", "state_message"],
    **EXCLUDE_OBJECT_OBJECTS,
}

_BED_MEASUREMENT_OBJECTS = {
    "bed_mesh": ["probed_matrix"],
    "probe": None,
    "configfile": ["settings"],
    "gcode": ["commands"],
    "manual_probe": ["is_active"],
}
_MEASURE_BED_COMMAND = "BED_MESH_CALIBRATE"
_BED_MEASUREMENT_TIMEOUT = 105.0  # Probe grids commonly outlast an ordinary request.
_BED_MEASUREMENT_READ_TIMEOUT = 5.0
_SPOOLMAN_READ_TIMEOUT = 5.0
_LAST_RUN_TIMEOUT = 4.5
_PRINT_COMMAND_TIMEOUT = 120.0
_STATION_READ_TIMEOUT = 5.0
_LANE_READ_TIMEOUT = 2.0
_IDLE_PING_S = 60.0
_IDLE_CONFIRMATION_S = 30.0
_KLIPPER_RESTART_GRACE_S = 60.0
_LAST_RUN_HISTORY_TIMEOUT = 2.0
_UNSEEN_END_READS = 5
_UNSEEN_END_RETRY_S = 0.3
_KLIPPER_NOT_READY = frozenset({"startup", "shutdown", "error"})
_IDLE_PRINT_STATES = frozenset({"standby", "complete", "cancelled"})
_UNFINISHED_PRINT_STATES = frozenset({"printing", "paused"})
_LIVE_PRINT_STATES = _IDLE_PRINT_STATES | _UNFINISHED_PRINT_STATES

# API, dispatch and provider clients are separate objects. Serialize commands
# for the same Moonraker controller within this process, without retaining
# locks for removed printers. Emergency stop always bypasses this queue.
_COMMAND_LOCKS: WeakValueDictionary[
    tuple[asyncio.AbstractEventLoop, str], asyncio.Lock
] = WeakValueDictionary()

_PRINT_COMMANDS_RUNNING: dict[str, object] = {}
_UNPROVEN_SKIPS: dict[str, UnprovenSkips] = {}


def _coordinate(position: tuple[int | float, ...] | None, index: int) -> int | float:
    if position is None or len(position) <= index:
        raise MachineControlError(MachineControlConflict.UNAVAILABLE)
    return position[index]


def _gcode_decimal(value: float) -> str:
    # Scientific notation would introduce an E parameter in a traditional G-code.
    return f"{value:.9f}".rstrip("0").rstrip(".")


MOONRAKER_CAPABILITIES = ProviderCapabilities(
    supported=frozenset(Capability),
    accepted_print_formats=frozenset({PrintArtifactFormat.GCODE_TEXT}),
    controls=frozenset({PrinterControl.SKIP_OBJECT}),
)


class _WebSocket(Protocol):
    async def send(self, message: str) -> None: ...

    async def recv(self) -> str | bytes: ...

    async def ping(self) -> Any: ...


WebSocketConnector = Callable[..., AsyncContextManager[_WebSocket]]
HttpClientFactory = Callable[[], httpx.AsyncClient]


def _default_websocket_connector(
    url: str, **kwargs: Any
) -> AsyncContextManager[_WebSocket]:
    return cast(AsyncContextManager[_WebSocket], printer_websocket(url, **kwargs))


class MoonrakerClient:
    """Client for the Moonraker wire API using a typed core configuration."""

    capabilities = MOONRAKER_CAPABILITIES

    def __init__(
        self,
        config: MoonrakerConfig,
        *,
        timeout: float = 30.0,
        http_client_factory: HttpClientFactory | None = None,
        websocket_connector: WebSocketConnector | None = None,
        logger: logging.Logger | None = None,
        klipper_restart_grace: float = _KLIPPER_RESTART_GRACE_S,
    ) -> None:
        self.config = config
        self.klipper_restart_grace = klipper_restart_grace
        self.base_url = config.base_url.rstrip("/")
        self.api_key = config.api_key
        self.timeout = timeout
        self._http_client = (http_client_factory or http_client)()
        self._websocket_connector = websocket_connector or _default_websocket_connector
        self._logger = logger or logging.getLogger(__name__)

    async def aclose(self) -> None:
        await self._http_client.aclose()

    def _headers(self) -> dict[str, str]:
        if self.api_key:
            return {"X-Api-Key": self.api_key}
        return {}

    async def _request(
        self,
        method: str,
        path: str,
        *,
        timeout: float | httpx.Timeout | None = None,
        expected_status: int | None = None,
        require_gcode_receipt: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        try:
            require_http_address(url)
            response = await self._http_client.request(
                method,
                url,
                headers=self._headers(),
                timeout=self.timeout if timeout is None else timeout,
                **kwargs,
            )
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise MoonrakerError(f"transport error: {exc}") from exc
        if not 200 <= response.status_code < 300:
            raise MoonrakerError(
                f"moonraker {response.status_code}: {response.text[:200]}",
                status_code=response.status_code,
            )
        if expected_status is not None and response.status_code != expected_status:
            raise _InvalidResponse("unexpected Moonraker response status")
        try:
            payload: object = response.json()
        except ValueError:
            if require_gcode_receipt and response.text.strip().lower() != "ok":
                raise MoonrakerError("no G-code receipt") from None
            return {"raw": response.text}
        if not isinstance(payload, dict):
            raise _InvalidResponse("invalid Moonraker response: expected a JSON object")
        if require_gcode_receipt and (
            payload.get("result") != "ok" or "error" in payload
        ):
            raise MoonrakerError("no G-code receipt")
        return payload

    async def info(self) -> dict[str, Any]:
        return await self._request("GET", "/printer/info")

    async def server_info(self) -> dict[str, Any]:
        return await self._request("GET", "/server/info")

    async def server_config(self) -> dict[str, Any]:
        return await self._request("GET", "/server/config")

    async def inspect_spoolman(self) -> SpoolmanObservation:
        """Read current tracking evidence for this controller within one deadline."""
        try:
            async with asyncio.timeout(min(self.timeout, _SPOOLMAN_READ_TIMEOUT)):
                return await self._inspect_spoolman()
        except TimeoutError:
            reason = SpoolmanUnavailableReason.TIMEOUT
        except (InvalidSpoolmanResponse, MoonrakerError) as error:
            if isinstance(error, InvalidSpoolmanResponse) or error.invalid_response:
                reason = SpoolmanUnavailableReason.INVALID_RESPONSE
            elif error.status_code in (401, 403):
                reason = SpoolmanUnavailableReason.ACCESS_DENIED
            elif error.status_code is not None:
                reason = SpoolmanUnavailableReason.HTTP_ERROR
            elif isinstance(error.__cause__, httpx.TimeoutException):
                reason = SpoolmanUnavailableReason.TIMEOUT
            else:
                reason = SpoolmanUnavailableReason.TRANSPORT_ERROR
        return SpoolmanUnavailable(datetime.now(UTC), reason)

    async def _inspect_spoolman(self) -> SpoolmanObservation:
        inventory = await self._request("GET", "/server/info", follow_redirects=False)
        component = spoolman_component(inventory)
        if component is SpoolmanComponentState.FAILED:
            return SpoolmanUnavailable(
                datetime.now(UTC), SpoolmanUnavailableReason.COMPONENT_FAILED
            )
        if component is SpoolmanComponentState.INCONSISTENT:
            return SpoolmanUnavailable(
                datetime.now(UTC), SpoolmanUnavailableReason.INCONSISTENT_COMPONENT
            )
        listed = component is SpoolmanComponentState.LOADED
        try:
            status = await self._request(
                "GET", "/server/spoolman/status", follow_redirects=False
            )
        except MoonrakerError as error:
            if error.status_code != 404:
                raise
            if listed:
                return SpoolmanUnavailable(
                    datetime.now(UTC), SpoolmanUnavailableReason.INCONSISTENT_COMPONENT
                )
        else:
            if not listed:
                return SpoolmanUnavailable(
                    datetime.now(UTC), SpoolmanUnavailableReason.INCONSISTENT_COMPONENT
                )
            # An empty queue can also mean Moonraker has started a delivery.
            return native_spoolman_status(status, datetime.now(UTC))

        # A missing status route only corroborates a validated component inventory.
        try:
            identity = await self._request(
                "GET",
                "/server/database/item",
                params={"namespace": "moonraker", "key": "instance_id"},
                follow_redirects=False,
            )
        except MoonrakerError as error:
            if error.status_code != 404:
                raise
            return SpoolmanUnavailable(
                datetime.now(UTC),
                SpoolmanUnavailableReason.INSTANCE_IDENTITY_UNAVAILABLE,
            )
        return SpoolmanComponentAbsent(
            datetime.now(UTC), moonraker_instance_id(identity)
        )

    async def _query_objects(
        self, objects: dict[str, list[str] | None]
    ) -> dict[str, Any]:
        params = "&".join(
            (f"{name}={','.join(fields)}" if fields else name)
            for name, fields in objects.items()
        )
        return await self._request("GET", f"/printer/objects/query?{params}")

    async def _active_spool_id(self) -> object:
        if not has_spoolman(self.config.variant):
            return None
        try:
            spool = await self._request("GET", "/server/spoolman/spool_id")
        except MoonrakerError:
            return None
        result = spool.get("result")
        return result.get("spool_id") if isinstance(result, Mapping) else result

    async def query_status(self) -> dict[str, Any]:
        variant = VariantStatus(self.config.variant)
        status = await self._query_objects(variant.objects(SUBSCRIPTIONS))
        material_slots = self.spoolman_material_slots(await self._active_spool_id())
        status_result = status.get("result")
        if isinstance(status_result, dict) and isinstance(
            status_result.get("status"), dict
        ):
            live_status = variant.normalize(
                ObjectCounts().reduce(ShutdownTracker().read(status_result["status"]))
            )
            status_result["status"] = live_status
            live_status["material_slots"] = material_slots
            live_status[STATION_STATUS_KEY] = StationUnread()
            tracker = RunTracker()
            tracker.observe_status(live_status)
            if tracker.has_file:
                tracker.observe_history_job(await self.latest_history_job())
            run = tracker.changed()
            print_stats = live_status.get("print_stats")
            if run is not None and isinstance(print_stats, dict):
                print_stats.update(run)
        return status

    async def _shown_print(self) -> tuple[str | None, str | None]:
        """The state and file Klipper shows now, each None when it is missing.

        ``print_stats`` keeps its last state while Klipper is not ready, so the
        state is then Klipper's own.
        """
        status = await self._query_objects(
            {"print_stats": ["state", "filename"], "webhooks": ["state"]}
        )
        result = status.get("result")
        objects = result.get("status") if isinstance(result, Mapping) else None
        shown = objects if isinstance(objects, Mapping) else {}
        stats = shown.get("print_stats")
        stats = stats if isinstance(stats, Mapping) else {}
        webhooks = shown.get("webhooks")
        webhooks = webhooks if isinstance(webhooks, Mapping) else {}
        state, filename = stats.get("state"), stats.get("filename")
        if webhooks.get("state") in _KLIPPER_NOT_READY:
            state = webhooks["state"]
        return (
            state.lower() if isinstance(state, str) and state else None,
            filename if isinstance(filename, str) and filename else None,
        )

    async def _prints_another_file(self, remote_filename: str) -> bool:
        """Whether Klipper is certainly busy with a file that is not this one.

        "SD busy" alone proves nothing: a user's macro around
        ``SDCARD_PRINT_FILE`` can start this file and have its own ``M24``
        refused. Klipper finds files whatever their case and leading slash.
        """
        try:
            state, filename = await self._shown_print()
        except MoonrakerError:
            return False
        if state not in _UNFINISHED_PRINT_STATES or filename is None:
            return False
        ours, shown = (
            name.lstrip("/").casefold() for name in (remote_filename, filename)
        )
        return ours != shown

    async def _may_print(self, filename: object) -> bool:
        """Whether Klipper shows this file unfinished, or does not say."""
        try:
            state, shown = await self._shown_print()
        except MoonrakerError:
            return True
        return state in _UNFINISHED_PRINT_STATES and shown in (None, filename)

    async def last_run(self) -> LastRun:
        """The newest history job, whatever Klipper's own status still shows.

        Restarting Klipper empties ``print_stats``, so the status alone can
        lose the previous run while the history keeps it. The state also
        decides whether a start is allowed, so a slow history never costs it:
        a print that refuses the start is answered without its history, and
        otherwise the history gets only what is left of the whole answer.
        """
        answer_by = asyncio.get_running_loop().time() + _LAST_RUN_TIMEOUT
        state, filename = await self._shown_print()
        if state in _UNFINISHED_PRINT_STATES:
            return LastRun(state=state, filename=filename)
        now = asyncio.get_running_loop().time()
        try:
            async with asyncio.timeout_at(
                min(now + _LAST_RUN_HISTORY_TIMEOUT, answer_by)
            ):
                data = await self._request(
                    "GET",
                    "/server/history/list",
                    params={"limit": 1, "order": "desc"},
                )
        except MoonrakerError, TimeoutError:
            data = {}
        listing = data.get("result")
        jobs = listing.get("jobs") if isinstance(listing, Mapping) else None
        job = jobs[0] if isinstance(jobs, list) and jobs else None
        job_id = job.get("job_id") if isinstance(job, Mapping) else None
        return LastRun(
            state=state,
            filename=filename,
            run_id=str(job_id) if job_id not in (None, "") else None,
            started_at=history_start(job) if isinstance(job, Mapping) else None,
            history_empty=isinstance(jobs, list) and not jobs,
        )

    async def latest_history_job(self) -> Mapping[str, Any] | None:
        """The newest history job, or None when history is unavailable.

        Moonraker's history component is optional; live status must not
        depend on it.
        """
        try:
            data = await self._request(
                "GET",
                "/server/history/list",
                params={"limit": 1, "order": "desc"},
            )
        except MoonrakerError:
            return None
        result = data.get("result")
        jobs = result.get("jobs") if isinstance(result, Mapping) else None
        if isinstance(jobs, list) and jobs and isinstance(jobs[0], Mapping):
            return jobs[0]
        return None

    @staticmethod
    def spoolman_material_slots(spool_id: object) -> list[dict[str, Any]]:
        if isinstance(spool_id, bool) or (
            isinstance(spool_id, float) and not spool_id.is_integer()
        ):
            spool_id = None
        try:
            normalized = (
                int(spool_id) if isinstance(spool_id, (str, int, float)) else None
            )
        except TypeError, ValueError:
            normalized = None
        if normalized is not None and normalized <= 0:
            normalized = None
        return [
            {
                "slot_key": "tool0",
                "label": "Moonraker active spool",
                "tool_key": "tool0",
                "state": "loaded" if normalized is not None else "unknown",
                "external_spool_id": normalized,
            }
        ]

    async def query_snapshot(self) -> PrinterSnapshot:
        report = await self.query_status()
        result = report.get("result")
        status = result.get("status") if isinstance(result, dict) else None
        if isinstance(status, dict):
            status.pop(STATION_STATUS_KEY, None)
        return PrinterSnapshot.from_legacy_payload(report)

    async def query_configfile(self) -> dict[str, Any]:
        return await self._request("GET", "/printer/objects/query?configfile")

    async def printer_config(self) -> dict[str, Any]:
        return await self.query_configfile()

    async def list_gcode_files(self) -> dict[str, Any]:
        return await self._request("GET", _GCODE_FILES_PATH)

    async def list_files(self) -> list[Mapping[str, Any]]:
        body = await self._request("GET", _GCODE_FILES_PATH, expected_status=200)
        result = body.get("result")
        if "error" in body or not isinstance(result, list):
            raise _InvalidResponse("invalid Moonraker file listing")
        for entry in result:
            path = entry.get("path") if isinstance(entry, dict) else None
            if not isinstance(path, str) or not path.strip().lstrip("/").strip():
                raise _InvalidResponse("invalid Moonraker file entry")
        return result

    async def delete_gcode_file(self, remote_filename: str) -> dict[str, Any]:
        encoded = "/".join(quote(part, safe="") for part in remote_filename.split("/"))
        return await self._request(
            "DELETE",
            "/server/files/gcodes/" + encoded.lstrip("/"),
        )

    async def delete_file(self, remote_filename: str) -> dict[str, Any]:
        return await self.delete_gcode_file(remote_filename)

    async def upload_gcode(
        self,
        local_path: Path,
        remote_filename: str,
        *,
        start_print: bool = False,
    ) -> dict[str, Any]:
        url = f"{self.base_url}/server/files/upload"
        data = {"root": "gcodes", "print": "true" if start_print else "false"}
        with local_path.open("rb") as handle:
            files = {"file": (remote_filename, handle, "application/octet-stream")}
            try:
                require_http_address(url)
                response = await self._http_client.post(
                    url,
                    headers=self._headers(),
                    data=data,
                    files=files,
                    timeout=None,
                )
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                raise MoonrakerError(f"upload transport error: {exc}") from exc
        if not 200 <= response.status_code < 300:
            raise MoonrakerError(
                f"upload failed {response.status_code}: {response.text[:200]}"
            )
        return cast(dict[str, Any], response.json())

    async def upload(self, local_path: Path, remote_filename: str) -> dict[str, Any]:
        return await self.upload_gcode(local_path, remote_filename, start_print=False)

    async def start_print(self, remote_filename: str) -> dict[str, Any]:
        if self._print_command_running():
            raise _AlreadyPrinting(StartRefusal.BUSY.value)
        async with self._command_lock():
            try:
                receipt = await self._request(
                    "POST", "/printer/print/start", params={"filename": remote_filename}
                )
            except MoonrakerError as error:
                if isinstance(error.__cause__, _PRE_SEND_ERRORS):
                    raise
                if start_may_have_begun(self.config.variant, error.status_code):
                    raise _StartOutcomeUnknown() from error
                if error.status_code == 400 and _SD_BUSY.search(str(error)):
                    if await self._prints_another_file(remote_filename):
                        raise _AlreadyPrinting(str(error), status_code=400) from error
                    raise _StartOutcomeUnknown() from error
                if error.status_code is not None and error.status_code < 500:
                    raise
                raise _StartOutcomeUnknown() from error
            # An ambiguous reply can arrive after Klipper accepted the start.
            if receipt.get("result") != "ok" or "error" in receipt:
                raise _StartOutcomeUnknown()
            return receipt

    async def start(self, remote_filename: str) -> dict[str, Any]:
        return await self.start_print(remote_filename)

    async def pause_print(self) -> dict[str, Any]:
        return await self._print_command("/printer/print/pause")

    async def pause(self) -> dict[str, Any]:
        return await self.pause_print()

    async def resume_print(self) -> dict[str, Any]:
        return await self._print_command("/printer/print/resume")

    async def resume(self) -> dict[str, Any]:
        return await self.resume_print()

    async def cancel_print(self) -> dict[str, Any]:
        return await self._print_command("/printer/print/cancel")

    async def cancel(self) -> dict[str, Any]:
        return await self.cancel_print()

    async def _print_command(self, path: str) -> dict[str, Any]:
        """Send one command that Moonraker answers when its macro has ended."""
        command = object()
        if _PRINT_COMMANDS_RUNNING.setdefault(self.base_url, command) is not command:
            raise _CommandInProgress()
        try:
            async with self._command_lock():
                return await self._request(
                    "POST",
                    path,
                    timeout=httpx.Timeout(self.timeout, read=_PRINT_COMMAND_TIMEOUT),
                )
        except MoonrakerError as error:
            if isinstance(error.__cause__, _PRE_SEND_ERRORS):
                raise
            if error.status_code is not None and error.status_code < 500:
                raise
            raise _CommandUnconfirmed() from error
        finally:
            del _PRINT_COMMANDS_RUNNING[self.base_url]

    def _print_command_running(self) -> bool:
        return self.base_url in _PRINT_COMMANDS_RUNNING

    @asynccontextmanager
    async def _control(self) -> AsyncGenerator[None]:
        """Take this printer's turn, unless a print command would hold it up."""
        if self._print_command_running():
            raise _CommandInProgress()
        async with self._command_lock():
            yield

    async def run_gcode(self, script: str) -> dict[str, Any]:
        async with self._control():
            return await self._send_gcode(script)

    async def _send_gcode(
        self, script: str, *, timeout: float | None = None
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/printer/gcode/script",
            params={"script": script},
            timeout=timeout,
            require_gcode_receipt=True,
        )

    def _command_lock(self) -> asyncio.Lock:
        key = (asyncio.get_running_loop(), self.base_url)
        lock = _COMMAND_LOCKS.get(key)
        if lock is None:
            lock = _COMMAND_LOCKS[key] = asyncio.Lock()
        return lock

    async def _machine_state(self, *, idle: bool) -> PrinterSnapshot:
        variant = VariantStatus(self.config.variant)
        report = await self._query_objects(variant.objects(SUBSCRIPTIONS))
        result = report.get("result")
        if isinstance(result, dict) and isinstance(result.get("status"), dict):
            result["status"] = variant.normalize(result["status"])
        return self._validate_machine_state(report, idle=idle)

    @staticmethod
    def _validate_machine_state(
        report: dict[str, Any], *, idle: bool
    ) -> PrinterSnapshot:
        result = report.get("result")
        if not isinstance(result, Mapping) or not isinstance(
            result.get("status"), Mapping
        ):
            raise MachineControlError(MachineControlConflict.UNAVAILABLE)
        snapshot = PrinterSnapshot.from_legacy_payload(report)
        if snapshot.webhook_state != "ready":
            raise MachineControlError(MachineControlConflict.NOT_READY)
        if snapshot.state not in _LIVE_PRINT_STATES:
            raise MachineControlError(MachineControlConflict.UNAVAILABLE)
        if idle and snapshot.state not in _IDLE_PRINT_STATES:
            raise MachineControlError(MachineControlConflict.BUSY)
        return snapshot

    @staticmethod
    def _require_idle_motion(snapshot: PrinterSnapshot) -> None:
        idle_timeout = snapshot.extra.get("idle_timeout")
        state = idle_timeout.get("state") if isinstance(idle_timeout, Mapping) else None
        if state == "Printing":
            raise MachineControlError(MachineControlConflict.BUSY)
        if state not in ("Idle", "Ready"):
            raise MachineControlError(MachineControlConflict.UNAVAILABLE)

    async def home(self, axes: tuple[MotionAxis, ...]) -> dict[str, Any]:
        async with self._control():
            snapshot = await self._machine_state(idle=True)
            self._require_idle_motion(snapshot)
            script = " ".join(("G28", *(axis.value.upper() for axis in axes)))
            return await self._send_gcode(script)

    async def jog(self, axis: MotionAxis, distance: float) -> dict[str, Any]:
        if not 0.1 <= abs(distance) <= 10:
            raise ValueError(
                "Jog distance must be between 0.1 and 10 mm in either direction"
            )
        async with self._control():
            snapshot = await self._machine_state(idle=True)
            if snapshot.homed_axes is None:
                raise MachineControlError(MachineControlConflict.UNAVAILABLE)
            if axis.value not in snapshot.homed_axes:
                raise MachineControlError(MachineControlConflict.AXIS_NOT_HOMED)
            self._check_jog_bounds(snapshot, axis, distance)
            move = snapshot.gcode_move
            if move.absolute_coordinates is None:
                raise MachineControlError(MachineControlConflict.UNAVAILABLE)
            return await self._linear_move(
                axis.value.upper(),
                axis.coordinate_index,
                distance,
                move.position,
                move.absolute_coordinates,
            )

    @staticmethod
    def _check_jog_bounds(
        snapshot: PrinterSnapshot, axis: MotionAxis, distance: float
    ) -> None:
        # Klipper checks its full kinematic envelope, including geometries
        # that cannot be described by three individual min/max ranges.
        if snapshot.axis_minimum is None and snapshot.axis_maximum is None:
            return
        index = axis.coordinate_index
        minimum = _coordinate(snapshot.axis_minimum, index)
        maximum = _coordinate(snapshot.axis_maximum, index)
        target = _coordinate(snapshot.position, index) + distance
        if not minimum <= target <= maximum:
            raise MachineControlError(MachineControlConflict.OUT_OF_BOUNDS)

    async def extrude(self, distance: float) -> dict[str, Any]:
        if not 0.1 <= abs(distance) <= 50:
            raise ValueError(
                "Extrusion distance must be between 0.1 and 50 mm in either direction"
            )
        async with self._control():
            snapshot = await self._machine_state(idle=True)
            extruder = snapshot.extruder
            if (
                snapshot.active_extruder != "extruder"
                or extruder is None
                or extruder.can_extrude is None
            ):
                raise MachineControlError(MachineControlConflict.UNAVAILABLE)
            if not extruder.can_extrude:
                raise MachineControlError(MachineControlConflict.COLD_EXTRUDER)
            move = snapshot.gcode_move
            if (
                move.absolute_coordinates is None
                or move.absolute_extrude is None
                or move.extrude_factor is None
                or move.extrude_factor <= 0
            ):
                raise MachineControlError(MachineControlConflict.UNAVAILABLE)
            return await self._linear_move(
                "E",
                3,
                distance / move.extrude_factor,
                move.position,
                move.absolute_coordinates and move.absolute_extrude,
            )

    async def _linear_move(
        self,
        axis: str,
        index: int,
        distance: float,
        position: tuple[int | float, ...] | None,
        absolute: bool,
    ) -> dict[str, Any]:
        value = _coordinate(position, index) + distance if absolute else distance
        if not math.isfinite(value):
            raise MachineControlError(MachineControlConflict.UNAVAILABLE)
        # A single G1 avoids leaving G90/G91, M82/M83, feed rate, or overrides
        # changed if Klipper rejects the move or the response is lost.
        return await self._send_gcode(f"G1 {axis}{_gcode_decimal(value)}")

    async def tune(self, control: TuningControl, percent: float) -> dict[str, Any]:
        if control is TuningControl.FAN:
            if not 0 <= percent <= 100:
                raise ValueError("Fan percentage must be between 0 and 100")
        elif not 50 <= percent <= 150:
            raise ValueError("Print override percentage must be between 50 and 150")
        async with self._control():
            snapshot = await self._machine_state(idle=False)
            if control is TuningControl.FAN:
                if snapshot.fan_speed is None or not 0 <= snapshot.fan_speed <= 1:
                    raise MachineControlError(MachineControlConflict.FAN_UNAVAILABLE)
                return await self._send_gcode(
                    f"M106 S{_gcode_decimal(percent * 255 / 100)}"
                )
            if control is TuningControl.SPEED:
                factor, command = snapshot.gcode_move.speed_factor, "M220"
            else:
                factor, command = snapshot.gcode_move.extrude_factor, "M221"
            if factor is None or factor <= 0:
                raise MachineControlError(MachineControlConflict.UNAVAILABLE)
            return await self._send_gcode(f"{command} S{_gcode_decimal(percent)}")

    async def print_objects(self) -> PrintObjects:
        """The objects of the current print, as Klipper shows them now."""
        report = await self._query_objects(PRINT_OBJECTS_QUERY)
        snapshot = self._validate_machine_state(report, idle=False)
        if snapshot.state not in _UNFINISHED_PRINT_STATES:
            raise MachineControlError(MachineControlConflict.NOT_PRINTING)
        filename = snapshot.print.filename
        if not filename:
            raise MachineControlError(MachineControlConflict.UNAVAILABLE)
        reading = report["result"]["status"].get("exclude_object")
        return PrintObjects(
            filename, print_objects(reading), run_start(snapshot.print.total_duration)
        )

    async def skip_object(
        self, name: str, filename: str, started_at: datetime | None
    ) -> dict[str, Any]:
        """Leave out one object of one run of ``filename``, which is final.

        Klipper neither checks the name nor keeps one object for itself, so both
        are decided here, on a new reading and on the skips it does not show yet.
        Only the reading that follows proves the skip, whatever the command answered.
        """
        async with self._command_lock():
            shown = await self.print_objects()
            if not shown.is_run(filename, started_at):
                raise MachineControlError(MachineControlConflict.PRINT_CHANGED)
            wanted = shown.named(name)
            if wanted is None:
                raise MachineControlError(MachineControlConflict.OBJECT_NOT_FOUND)
            if wanted.skipped:
                return {"result": "ok"}
            if shown.left == 1:
                raise MachineControlError(MachineControlConflict.LAST_OBJECT)
            unproven = self._unproven_skips(shown) | {name}
            if shown.left <= len(unproven):
                raise MachineControlError(MachineControlConflict.SKIP_UNPROVEN)
            script = skip_script(name)
            if script is None:
                raise MachineControlError(MachineControlConflict.OBJECT_NAME_UNSAFE)
            _UNPROVEN_SKIPS[self.base_url] = UnprovenSkips(
                shown.filename, shown.started_at, unproven
            )
            try:
                await self._send_gcode(script)
            except MoonrakerError as exc:
                self._logger.info("moonraker skip object unanswered: %s", exc)
            try:
                proof = await self.print_objects()
            except (MoonrakerError, MachineControlError) as exc:
                raise _CommandOutcomeUnknown() from exc
            after = proof.named(name)
            if after is None or not after.skipped:
                raise _CommandOutcomeUnknown()
            self._unproven_skips(proof)
            return {"result": "ok"}

    def _unproven_skips(self, shown: PrintObjects) -> frozenset[str]:
        """The names sent and not shown as skipped, kept only while there are any."""
        kept = _UNPROVEN_SKIPS.get(self.base_url)
        names = frozenset() if kept is None else kept.within(shown)
        if not names:
            _UNPROVEN_SKIPS.pop(self.base_url, None)
        return names

    async def emergency_stop(self) -> dict[str, Any]:
        return await self._request("POST", "/printer/emergency_stop")

    async def print_history(self, *, since: datetime | None, limit: int) -> HistoryPage:
        """Finished runs that started after ``since``, oldest first.

        A print outlives a Moonraker that restarts, but its history job does not.
        That job is left out while Klipper shows the print or does not answer.
        """
        if limit <= 0:
            raise ValueError("history limit must be positive")
        params: dict[str, Any] = {"limit": limit, "order": "asc"}
        if since is not None:
            params["since"] = since.timestamp()
        data = await self._request("GET", "/server/history/list", params=params)
        result = data.get("result")
        jobs = result.get("jobs") if isinstance(result, Mapping) else None
        if not isinstance(jobs, list):
            raise MoonrakerError("invalid Moonraker history: expected a job list")
        if not all(isinstance(job, Mapping) for job in jobs):
            raise MoonrakerError("invalid Moonraker history: expected job objects")
        newest = max(jobs, key=lambda job: history_start(job) or 0.0, default=None)
        outlived = (
            newest is not None
            and may_still_print(newest)
            and await self._may_print(newest.get("filename"))
        )
        runs: list[tuple[float, ProviderRun]] = []
        for job in jobs:
            if outlived and job is newest:
                continue
            try:
                run = run_from_history_job(job)
            except HistoryEntryError as exc:
                raise MoonrakerError(str(exc)) from exc
            if run is not None:
                runs.append((job["start_time"], run))
        runs.sort(key=lambda entry: entry[0])
        return HistoryPage(
            runs=tuple(run for _, run in runs),
            complete=len(jobs) < limit,
            total_runs=await self._total_jobs(),
        )

    async def _total_jobs(self) -> int | None:
        try:
            data = await self._request("GET", "/server/history/totals")
        except MoonrakerError:
            return None
        result = data.get("result")
        totals = result.get("job_totals") if isinstance(result, Mapping) else None
        total = totals.get("total_jobs") if isinstance(totals, Mapping) else None
        return telemetry_counter(total) if isinstance(total, (int, float)) else None

    def _ws_url(self) -> str:
        if self.base_url.startswith("https://"):
            return "wss://" + self.base_url[len("https://") :] + "/websocket"
        if self.base_url.startswith("http://"):
            return "ws://" + self.base_url[len("http://") :] + "/websocket"
        return self.base_url.rstrip("/") + "/websocket"

    async def subscribe(
        self,
        on_status: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        stop_event: asyncio.Event | None = None,
        reconnect: bool = True,
    ) -> None:
        """Subscribe to flat status updates, preserving the legacy callback shape."""

        try:
            require_http_address(self.base_url)
        except httpx.InvalidURL as exc:
            raise MoonrakerError(f"transport error: {exc}") from exc
        url = self._ws_url()
        backoff = 1.0
        request_ids = count(1)

        while True:
            if stop_event is not None and stop_event.is_set():
                return
            try:
                self._logger.info("moonraker ws connect %s", url)
                async with self._websocket_connector(
                    url, max_size=8 * 1024 * 1024
                ) as websocket:
                    if self.api_key:
                        request_id = next(request_ids)
                        identify_payload = {
                            "jsonrpc": "2.0",
                            "method": "server.connection.identify",
                            "params": {
                                "client_name": "PrintStash",
                                "version": "1",
                                "type": "agent",
                                "url": "https://printstash.io",
                                "api_key": self.api_key,
                            },
                            "id": request_id,
                        }
                        await websocket.send(json.dumps(identify_payload))
                        async with asyncio.timeout(self.timeout):
                            identify_response = await _next_reply(websocket)
                        if (
                            identify_response.get("id") != request_id
                            or "error" in identify_response
                        ):
                            error = identify_response.get("error", {})
                            detail = (
                                error.get("message", "authentication failed")
                                if isinstance(error, Mapping)
                                else "authentication failed"
                            )
                            raise MoonrakerError(
                                f"moonraker websocket authentication failed: {detail}"
                            )

                    subscription = _StatusSubscription(
                        self, websocket, on_status, request_ids
                    )
                    await subscription.request()
                    backoff = 1.0

                    while True:
                        if stop_event is not None and stop_event.is_set():
                            return
                        patience = subscription.patience()
                        try:
                            raw = await asyncio.wait_for(
                                websocket.recv(), timeout=patience
                            )
                        except asyncio.TimeoutError:
                            await websocket.ping()
                            # Python 3.12 reimplemented `asyncio.wait_for` to
                            # await the coroutine directly instead of wrapping
                            # it in a task, so a `recv()` that finishes without
                            # suspending no longer yields to the event loop.
                            # Without this hop the receive/ping loop can spin
                            # and starve the rest of the process — including
                            # the stop event this loop is watching for.
                            await asyncio.sleep(0)
                            continue
                        try:
                            message = cast(dict[str, Any], json.loads(raw))
                        except ValueError:
                            continue
                        await subscription.receive(message)
            except (WebSocketException, OSError, _KlipperUnavailable) as exc:
                if not reconnect:
                    if isinstance(exc, _KlipperUnavailable):
                        raise
                    raise MoonrakerError("moonraker websocket disconnected") from exc
                self._logger.warning(
                    "moonraker ws error (%s); reconnect in %.1fs", exc, backoff
                )
                try:
                    await asyncio.wait_for(
                        stop_event.wait()
                        if stop_event is not None
                        else asyncio.sleep(backoff),
                        timeout=backoff,
                    )
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2, 30.0)

    async def subscribe_status(
        self,
        on_status: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        # The caller owns reconnects and invalidates its cached status on failure.
        await self.subscribe(on_status, stop_event=stop_event, reconnect=False)

    async def console_history(self) -> dict[str, Any]:
        return await self._request("GET", "/server/gcode_store", params={"count": 100})

    async def printer_objects(self) -> dict[str, Any]:
        return await self._request("GET", "/printer/objects/list")

    async def listed_objects(self) -> list[str] | None:
        """The names of the printer's Klipper objects, or None when unavailable."""
        try:
            data = await self._request(
                "GET", "/printer/objects/list", timeout=_STATION_READ_TIMEOUT
            )
        except MoonrakerError:
            return None
        result = data.get("result")
        objects = result.get("objects") if isinstance(result, Mapping) else None
        if not isinstance(objects, list):
            return None
        return [name for name in objects if isinstance(name, str)]

    async def qidi_filaments(self) -> QidiFilaments | None:
        """What the numbers saved for a QIDI Box slot stand for, if it says."""
        try:
            data = await self._request(
                "GET", QIDI_FILAMENTS_PATH, timeout=_STATION_READ_TIMEOUT
            )
        except MoonrakerError:
            return None
        text = data.get("raw")
        return parse_qidi_filaments(text) if isinstance(text, str) else None

    async def lane_data(self) -> object | None:
        """The ``lane_data`` namespace as written, or None when nobody wrote it.

        A live subscription waits for this reading, so it gives up early.
        """
        try:
            data = await self._request(
                "GET",
                "/server/database/item",
                params={"namespace": LANE_NAMESPACE},
                timeout=_LANE_READ_TIMEOUT,
            )
        except MoonrakerError as error:
            if error.status_code != 404:
                raise
            return None
        result = data.get("result")
        if not isinstance(result, Mapping) or "value" not in result:
            raise _InvalidResponse("invalid Moonraker database response")
        return result["value"]

    async def temperature_store(self) -> dict[str, Any]:
        return await self._request("GET", "/server/temperature_store")

    async def bed_mesh_status(self) -> dict[str, Any]:
        return await self._request("GET", "/printer/objects/query?bed_mesh")

    @staticmethod
    def _bed_measurement_supported(status: Mapping[str, Any]) -> bool:
        mesh, probe = status.get("bed_mesh"), status.get("probe")
        config, gcode = status.get("configfile"), status.get("gcode")
        settings = config.get("settings") if isinstance(config, Mapping) else None
        commands = gcode.get("commands") if isinstance(gcode, Mapping) else None
        # Klipper's automatic bed mesh uses the registered "probe" object.
        # BLTouch, eddy current, and other compatible plugins can publish it
        # even when their config section isn't named [probe].
        return (
            isinstance(mesh, Mapping)
            and "probed_matrix" in mesh
            and isinstance(probe, Mapping)
            and bool(probe)
            and isinstance(settings, Mapping)
            and "bed_mesh" in settings
            and not any(
                section.lower().split() == ["gcode_macro", "bed_mesh_calibrate"]
                for section in settings
            )
            and isinstance(commands, Mapping)
            and _MEASURE_BED_COMMAND in commands
        )

    async def bed_measurement_supported(self) -> bool:
        report = await self._query_objects(_BED_MEASUREMENT_OBJECTS)
        result = report.get("result")
        status = result.get("status") if isinstance(result, Mapping) else None
        if not isinstance(status, Mapping):
            raise MoonrakerError("invalid bed measurement status")
        return self._bed_measurement_supported(status)

    async def measure_bed(self) -> dict[str, Any]:
        lock = self._command_lock()
        if lock.locked():
            raise MachineControlError(MachineControlConflict.BUSY)
        async with lock:
            try:
                async with asyncio.timeout(_BED_MEASUREMENT_READ_TIMEOUT):
                    report = await self._query_objects(
                        {**SUBSCRIPTIONS, **_BED_MEASUREMENT_OBJECTS}
                    )
            except (MoonrakerError, TimeoutError) as exc:
                raise ProviderError("printer_offline", code="printer_offline") from exc
            snapshot = self._validate_machine_state(report, idle=True)
            self._require_idle_motion(snapshot)
            if not set("xyz").issubset(snapshot.homed_axes or ""):
                raise MachineControlError(MachineControlConflict.BED_AXES_NOT_HOMED)
            status = report["result"]["status"]
            if not self._bed_measurement_supported(status):
                raise MachineControlError(
                    MachineControlConflict.BED_MEASUREMENT_UNSUPPORTED
                )
            manual = status.get("manual_probe")
            if isinstance(manual, Mapping) and manual.get("is_active") is True:
                raise MachineControlError(MachineControlConflict.BUSY)

            try:
                async with asyncio.timeout(_BED_MEASUREMENT_TIMEOUT):
                    receipt = await self._send_gcode(
                        _MEASURE_BED_COMMAND, timeout=_BED_MEASUREMENT_TIMEOUT
                    )
                if receipt.get("result") != "ok":
                    raise MoonrakerError("no bed measurement receipt")
            except (MoonrakerError, TimeoutError) as exc:
                raise ProviderError(
                    "bed_measurement_unknown", code="bed_measurement_unknown"
                ) from exc

            try:
                async with asyncio.timeout(_BED_MEASUREMENT_READ_TIMEOUT):
                    return await self.bed_mesh_status()
            except (MoonrakerError, TimeoutError) as exc:
                raise ProviderError(
                    "bed_measurement_mesh_unavailable",
                    code="bed_measurement_mesh_unavailable",
                ) from exc

    async def subscribe_snapshots(
        self,
        on_snapshot: SnapshotCallback,
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        async def convert(status: dict[str, Any]) -> None:
            status.pop(STATION_STATUS_KEY, None)
            await on_snapshot(PrinterSnapshot.from_legacy_payload(status))

        await self.subscribe(convert, stop_event=stop_event)


async def _next_reply(websocket: _WebSocket) -> dict[str, Any]:
    """The next message that answers a request, past the notifications before it."""
    while True:
        message = cast(dict[str, Any], json.loads(await websocket.recv()))
        if "method" not in message:
            return message


class _StatusSubscription:
    """One connection's status subscription, renewed when Klipper restarts.

    Moonraker drops every subscription when Klipper disconnects but keeps the
    WebSocket open, and announces when Klipper is ready to be asked again. The
    run tracker outlives the restart so the next report retracts the old run.
    """

    def __init__(
        self,
        client: MoonrakerClient,
        websocket: _WebSocket,
        on_status: Callable[[dict[str, Any]], Awaitable[None]],
        request_ids: Iterator[int],
    ) -> None:
        self._client = client
        self._websocket = websocket
        self._on_status = on_status
        self._request_ids = request_ids
        self._request_id = 0
        self._runs = RunTracker()
        self._variant = VariantStatus(client.config.variant)
        self._objects = ObjectCounts()
        self._shutdown = ShutdownTracker()
        self._idle = IdleTracker()
        self._station = StationTracker()
        self._lane_pace = LanePace()
        self._outage: tuple[str, float] | None = None

    async def request(self) -> None:
        self._outage = None
        self._variant = VariantStatus(self._client.config.variant)
        self._objects = ObjectCounts()
        self._shutdown = ShutdownTracker()
        self._idle = IdleTracker()
        self._station.announce(await self._client.listed_objects())
        if self._station.may_have_qidi_box:
            self._station.qidi_filaments = await self._client.qidi_filaments()
        self._lane_pace = LanePace()
        if self._station.reads_lanes:
            await self._read_lanes()
        self._request_id = next(self._request_ids)
        await self._websocket.send(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": "printer.objects.subscribe",
                    "params": {
                        "objects": {
                            **self._variant.objects(SUBSCRIPTIONS),
                            **self._station.objects,
                        }
                    },
                    "id": self._request_id,
                }
            )
        )

    def patience(self) -> float:
        """How long to wait for a message; raises once Klipper stayed away too long."""
        if self._outage is None:
            return _IDLE_PING_S
        reason, deadline = self._outage
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise _KlipperUnavailable(f"klipper unavailable: {reason}")
        return min(remaining, _IDLE_PING_S)

    async def receive(self, message: Mapping[str, Any]) -> None:
        if message.get("id") == self._request_id:
            await self._receive_reply(message)
            return
        params = message.get("params")
        first = params[0] if isinstance(params, list) and params else None
        match message.get("method"):
            case "notify_status_update":
                if isinstance(first, Mapping):
                    status = self._shutdown.read(first)
                    await self._report_unseen_end(status)
                    self._runs.observe_status(status)
                    await self._report(status)
            case "notify_history_changed":
                if isinstance(first, Mapping):
                    self._runs.observe_history_job(first.get("job"))
                    run = self._runs.changed()
                    if run is not None:
                        await self._on_status({"print_stats": run})
            case "notify_active_spool_set":
                slots = self._client.spoolman_material_slots(first)
                await self._on_status({"material_slots": slots})
            case "notify_klippy_disconnected":
                self._begin_outage("disconnected")
            case "notify_klippy_ready":
                await self.request()
            case _:
                pass

    async def _receive_reply(self, message: Mapping[str, Any]) -> None:
        if "error" in message:
            error = message["error"]
            detail = error.get("message") if isinstance(error, Mapping) else None
            self._begin_outage(str(detail or "subscription refused"))
            return
        result = message.get("result")
        status = result.get("status") if isinstance(result, Mapping) else None
        if not isinstance(status, Mapping) or not status:
            return
        status = self._shutdown.read(status)
        self._runs.observe_status(status)
        if self._runs.has_file:
            self._runs.observe_history_job(await self._client.latest_history_job())
        await self._report(status)

    async def _report_unseen_end(self, status: Mapping[str, Any]) -> None:
        """Say how a print ended when the macro that ended it also cleared it.

        Klipper reports only its last state, so the end is in the history alone,
        and Moonraker closes that job a moment after it sends this delta.
        """
        run = self._runs.lost_run(status)
        if run is None:
            return
        for attempt in range(_UNSEEN_END_READS):
            if attempt:
                await asyncio.sleep(_UNSEEN_END_RETRY_S)
            job = await self._client.latest_history_job()
            if job is None:
                return
            if (state := run.ending_in(job)) is not None:
                await self._on_status({"print_stats": {"state": state}})
                return

    async def _read_lanes(self) -> None:
        try:
            reading = self._station.hear_lanes(await self._client.lane_data())
        except MoonrakerError:
            reading = self._station.lose_lanes()
        self._lane_pace.read(asyncio.get_running_loop().time(), reading)

    async def _report(self, status: Mapping[str, Any]) -> None:
        now = asyncio.get_running_loop().time()
        status = self._idle.confirm(status, now, every=_IDLE_CONFIRMATION_S)
        shared = self._objects.reduce(status)
        self._lane_pace.observe(status, now)
        if self._station.reads_lanes and self._lane_pace.due(now):
            await self._read_lanes()
        await self._on_status(
            _subscription_status(
                self._station.absorb(shared), self._runs, self._variant
            )
        )

    def _begin_outage(self, reason: str) -> None:
        if self._outage is None:
            deadline = (
                asyncio.get_running_loop().time() + self._client.klipper_restart_grace
            )
            self._outage = (reason, deadline)


def _subscription_status(
    frame: Mapping[str, Any], runs: RunTracker, variant: VariantStatus
) -> dict[str, Any]:
    """Attach a changed run identity to the status delta it belongs to."""
    status = variant.normalize(dict(frame))
    run = runs.changed()
    if run is None:
        return status
    print_stats = status.get("print_stats")
    status["print_stats"] = {
        **(dict(print_stats) if isinstance(print_stats, Mapping) else {}),
        **run,
    }
    return status


class MoonrakerFactory:
    provider_id = ProviderId.MOONRAKER
    capabilities = MOONRAKER_CAPABILITIES

    def __init__(
        self,
        *,
        timeout: float = 30.0,
        http_client_factory: HttpClientFactory | None = None,
        websocket_connector: WebSocketConnector | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self._timeout = timeout
        self._http_client_factory = http_client_factory
        self._websocket_connector = websocket_connector
        self._logger = logger

    def build(self, config: PrinterConfig) -> PrinterClient:
        if not isinstance(config, MoonrakerConfig):
            raise ProviderError(
                "provider_config_mismatch", code="provider_config_mismatch"
            )
        return MoonrakerClient(
            config,
            timeout=self._timeout,
            http_client_factory=self._http_client_factory,
            websocket_connector=self._websocket_connector,
            logger=self._logger,
        )
