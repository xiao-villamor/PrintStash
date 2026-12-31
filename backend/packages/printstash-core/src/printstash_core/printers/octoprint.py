"""Framework-neutral OctoPrint HTTP provider client."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime, timedelta
from math import isfinite
from pathlib import Path, PurePosixPath
from typing import Any, Never, Protocol, cast
from urllib.parse import quote, unquote

import httpx
from websockets.exceptions import InvalidHandshake, WebSocketException

from ..networking.http_address import require_http_address
from .contracts import PrinterClient, SnapshotCallback
from .dialing import http_client, printer_websocket
from .history import HistoryPage, ProviderRun, RunOutcome
from .http_start import start_outcome_uncertain
from .models import (
    CHAMBER_SENSOR,
    Capability,
    OctoPrintConfig,
    PrintArtifactFormat,
    PrinterConfig,
    PrinterSnapshot,
    ProviderCapabilities,
    ProviderError,
    ProviderId,
    progress_fraction,
    remaining_minutes,
    telemetry_number,
)


class OctoPrintError(RuntimeError):
    def __init__(self, detail: str, *, code: str = "provider_transport_error") -> None:
        super().__init__(detail)
        self.code = code


def _invalid_response() -> OctoPrintError:
    return OctoPrintError(
        "octoprint_invalid_response", code="provider_invalid_response"
    )


def _reports_failure(data: Mapping[str, object]) -> bool:
    return "error" in data or data.get("success") is False or data.get("ok") is False


OCTOPRINT_CAPABILITIES = ProviderCapabilities(
    supported=frozenset(
        {
            Capability.START,
            Capability.PAUSE,
            Capability.RESUME,
            Capability.CANCEL,
            Capability.LIVE_STATUS,
            Capability.UPLOAD,
            Capability.LIST_FILES,
            Capability.DELETE_FILE,
            Capability.SERVER_INFO,
            Capability.PRINT_HISTORY,
        }
    ),
    refuses_start_over_print=True,
    accepted_print_formats=frozenset({PrintArtifactFormat.GCODE_TEXT}),
    support_notes=(
        "Raw G-code controls and measured filament consumption are unavailable.",
        "Print history keeps only the latest run of each file, and counts a "
        "cancel as a failure.",
    ),
)

HttpClientFactory = Callable[..., httpx.AsyncClient]
_POLL_SECONDS = 2.0
# Where push is unavailable (a proxy without websockets, an old server), each
# poll would otherwise retry it; the caller rebuilds clients, so the back-off
# is kept per address for the process.
_PUSH_RETRY_SECONDS = 300.0
_PUSH_UNAVAILABLE_UNTIL: dict[str, float] = {}
_PUSH_RECEIVE_TIMEOUT = 60.0
# Push events that end a print, and the print state each one reports.
_FINISHING = "busy"
"""The print ended and the printer still moves, so it is not free for the next one."""
_TERMINAL_EVENTS = {
    "PrintDone": "complete",
    "PrintCancelled": "cancelled",
}


class _WebSocket(Protocol):
    async def send(self, message: str) -> None: ...

    async def recv(self) -> str | bytes: ...


WebSocketConnector = Callable[..., AbstractAsyncContextManager[_WebSocket]]


def _default_websocket_connector(
    url: str, **kwargs: Any
) -> AbstractAsyncContextManager[_WebSocket]:
    return cast(
        AbstractAsyncContextManager[_WebSocket], printer_websocket(url, **kwargs)
    )


class _PushUnavailable(Exception):
    """The push API cannot be used here; status falls back to polling."""


def _seconds(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if isfinite(value) and value >= 0 else None


def _closed_connection(text: object) -> dict[str, object]:
    """What ``/api/job`` says of a printer that ``/api/printer`` refuses to describe."""
    shown = text if isinstance(text, str) else ""
    flags = {"operational": False, "error": shown.startswith("Error")}
    return {"text": shown, "flags": flags}


def _connection_closed(text: object, flags: Mapping[str, Any]) -> bool:
    """Whether OctoPrint runs without its printer, which is off or still connecting.

    A firmware error leaves the connection there for somebody to look at. A cable that
    was pulled also counts as an error, and only the text tells them apart.
    """
    if isinstance(text, str) and text.startswith("Offline"):
        return True
    return not flags.get("error") and (
        flags.get("closedOrError") is True or flags.get("operational") is False
    )


def _message(state: str, text: object) -> str:
    """OctoPrint's text when it says more than the state, which it always names."""
    if not isinstance(text, str):
        return ""
    explains = state == "shutdown" or (state == "error" and text.startswith("Error:"))
    return text if explains else ""


def _temperatures(raw: object, *, push: bool) -> dict[str, dict[str, float | None]]:
    sensors = raw if isinstance(raw, Mapping) else {}
    readings: dict[str, dict[str, float | None]] = {}
    for source, key in (
        ("bed", "heater_bed"),
        ("tool0", "extruder"),
        ("chamber", CHAMBER_SENSOR),
    ):
        sensor = sensors.get(source)
        values = sensor if isinstance(sensor, Mapping) else {}
        reading = {
            field: telemetry_number(values.get(name))
            for name, field in (("actual", "temperature"), ("target", "target"))
            if not push or name in values
        }
        if (push or key == CHAMBER_SENSOR) and not any(
            value is not None for value in reading.values()
        ):
            continue
        readings[key] = reading
    return readings


def _last_run(item: Mapping[str, Any]) -> ProviderRun | None:
    """The most recent run of one file from its ``prints.last`` record.

    OctoPrint stamps ``last.date`` when the run ends and keeps no start, so
    the start is the end less the print time it recorded.
    """
    prints = item.get("prints")
    last = prints.get("last") if isinstance(prints, Mapping) else None
    if not isinstance(last, Mapping):
        return None
    ended = _seconds(last.get("date"))
    name = item.get("path") or item.get("name")
    if ended is None or ended == 0 or not isinstance(name, str) or not name:
        return None
    print_time = _seconds(last.get("printTime"))
    finished_at = datetime.fromtimestamp(ended, tz=UTC)
    success = last.get("success") is True
    return ProviderRun(
        filename=name,
        started_at=finished_at - timedelta(seconds=print_time or 0),
        outcome=RunOutcome.COMPLETED if success else RunOutcome.FAILED,
        status="success" if success else "failure",
        finished_at=finished_at,
        print_duration_s=print_time,
    )


def _run_count(item: Mapping[str, Any]) -> int:
    prints = item.get("prints")
    if not isinstance(prints, Mapping):
        return 0
    return sum(
        count
        for count in (prints.get("success"), prints.get("failure"))
        if isinstance(count, int) and not isinstance(count, bool) and count > 0
    )


class OctoPrintClient:
    """Client for the stable OctoPrint REST API."""

    capabilities = OCTOPRINT_CAPABILITIES

    def __init__(
        self,
        config: OctoPrintConfig,
        *,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
        http_client_factory: HttpClientFactory | None = None,
        websocket_connector: WebSocketConnector | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.config = config
        self.base_url = config.base_url.rstrip("/")
        self.api_key = config.api_key
        self.timeout = timeout
        self.transport = transport
        self._http_client_factory = http_client_factory or http_client
        self._websocket_connector = websocket_connector or _default_websocket_connector
        self._logger = logger or logging.getLogger(__name__)

    def _client(self) -> httpx.AsyncClient:
        return self._http_client_factory(
            base_url=self.base_url,
            headers={"Accept": "application/json", "X-Api-Key": self.api_key},
            timeout=self.timeout,
            transport=self.transport,
        )

    async def _request(
        self,
        method: str,
        path: str,
        *,
        starting: bool = False,
        expected_status: int | None = None,
        **kwargs: Any,
    ) -> Any:
        allow_not_found = bool(kwargs.pop("allow_not_found", False))
        try:
            require_http_address(self.base_url)
            async with self._client() as client:
                response = await client.request(method, path, **kwargs)
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            if starting and start_outcome_uncertain(exc):
                raise OctoPrintError(
                    "dispatch_outcome_unknown", code="dispatch_outcome_unknown"
                ) from exc
            if isinstance(exc, httpx.TimeoutException):
                raise OctoPrintError(
                    "octoprint_timeout", code="provider_timeout"
                ) from exc
            raise OctoPrintError(str(exc)) from exc
        if starting and start_outcome_uncertain(response):
            raise OctoPrintError(
                "dispatch_outcome_unknown", code="dispatch_outcome_unknown"
            )
        if response.status_code in {401, 403}:
            raise OctoPrintError(
                "octoprint_authentication_failed",
                code="provider_authentication_failed",
            )
        if response.status_code == 404:
            if allow_not_found:
                return {}
            raise OctoPrintError(
                "octoprint_endpoint_not_supported",
                code="provider_endpoint_not_supported",
            )
        if response.status_code == 409:
            raise OctoPrintError("octoprint_conflict", code="provider_no_active_job")
        if response.status_code >= 400:
            raise OctoPrintError(
                f"octoprint_http_{response.status_code}",
                code="provider_transport_error",
            )
        if expected_status is not None and response.status_code != expected_status:
            raise _invalid_response()
        if response.status_code == 204 or not response.content:
            return {"ok": True}
        try:
            return response.json()
        except ValueError as exc:
            if starting:
                raise OctoPrintError(
                    "dispatch_outcome_unknown", code="dispatch_outcome_unknown"
                ) from exc
            raise _invalid_response() from exc

    @staticmethod
    def _file_path(remote_filename: str) -> str:
        path = PurePosixPath(remote_filename.replace("\\", "/"))
        if (
            path.is_absolute()
            or not path.parts
            or any(part in {"", ".", ".."} for part in path.parts)
        ):
            raise OctoPrintError("remote_filename_invalid", code="provider_error")
        return "/".join(quote(part, safe="") for part in path.parts)

    async def info(self) -> dict[str, Any]:
        version = await self._request("GET", "/api/version")
        return {"result": {"provider": "octoprint", "version": version}}

    async def server_info(self) -> dict[str, Any]:
        return await self.info()

    async def server_config(self) -> dict[str, Any]:
        self._unsupported()

    async def printer_config(self) -> dict[str, Any]:
        self._unsupported()

    async def query_status(self) -> dict[str, Any]:
        printer, job = await asyncio.gather(
            self._printer(),
            self._request("GET", "/api/job", allow_not_found=True),
        )
        if printer is None:
            printer = {"state": _closed_connection(job.get("state"))}
        return {"result": {"status": self._normalize_status(printer, job)}}

    async def _printer(self) -> dict[str, Any] | None:
        """The printer's readings, or None while OctoPrint has no connection to it."""
        try:
            return await self._request("GET", "/api/printer", allow_not_found=True)
        except OctoPrintError as exc:
            if exc.code != "provider_no_active_job":
                raise
            return None

    async def query_snapshot(self) -> PrinterSnapshot:
        return PrinterSnapshot.from_legacy_payload(await self.query_status())

    @staticmethod
    def _normalize_status(
        printer: Mapping[str, Any], job: Mapping[str, Any], *, push: bool = False
    ) -> dict[str, Any]:
        raw_printer_state = printer.get("state")
        printer_state: dict[str, Any] = (
            raw_printer_state if isinstance(raw_printer_state, dict) else {}
        )
        raw_flags = printer_state.get("flags")
        flags: dict[str, Any] = raw_flags if isinstance(raw_flags, dict) else {}
        raw_job = job.get("job")
        job_data: dict[str, Any] = raw_job if isinstance(raw_job, dict) else {}
        raw_progress = job.get("progress")
        progress: dict[str, Any] = (
            raw_progress if isinstance(raw_progress, dict) else {}
        )
        raw_file = job_data.get("file")
        file_data: dict[str, Any] = raw_file if isinstance(raw_file, dict) else {}
        completion = progress_fraction(progress.get("completion"))

        if flags.get("paused") or flags.get("pausing"):
            state = "paused"
        elif flags.get("cancelling"):
            state = "cancelling"
        elif flags.get("printing") and flags.get("finishing"):
            state = _FINISHING
        elif flags.get("printing"):
            state = "printing"
        elif _connection_closed(printer_state.get("text"), flags):
            state = "shutdown"
        elif flags.get("error"):
            state = "error"
        elif completion is not None and completion >= 0.999 and file_data.get("name"):
            state = "complete"
        else:
            state = "standby"

        status: dict[str, Any] = _temperatures(printer.get("temperature"), push=push)
        stats: dict[str, Any] = {}
        reports_state = not push or isinstance(raw_flags, dict)
        if reports_state:
            stats["state"] = state
        reports_file = not push or "file" in job_data
        if reports_file:
            stats["filename"] = file_data.get("path") or file_data.get("name")
        active = any(
            flags.get(key) is True for key in ("printing", "paused", "pausing")
        ) and not any(
            flags.get(key) for key in ("cancelling", "error", "closedOrError")
        )
        if (
            reports_file
            or "printTimeLeft" in progress
            or (reports_state and not active)
        ):
            stats["remaining_minutes"] = (
                remaining_minutes(progress.get("printTimeLeft")) if active else None
            )
        if not push or "text" in printer_state:
            stats["message"] = _message(state, printer_state.get("text"))
        if not push or "printTime" in progress:
            stats["print_duration"] = progress.get("printTime")
        if not push or "completion" in progress:
            status["virtual_sdcard"] = {"progress": completion}
        if stats:
            status["print_stats"] = stats
        return status

    @staticmethod
    def _inventory_path(item: Mapping[str, object], parent: str | None) -> str | None:
        """A missing directory name still allows children with explicit paths."""
        path = item.get("path")
        name = item.get("name")
        for key in ("name", "path"):
            if key not in item:
                continue
            value = item[key]
            if (
                not isinstance(value, str)
                or not value.strip().lstrip("/").strip()
                or "\0" in value
            ):
                raise _invalid_response()
        if isinstance(path, str):
            return path
        if not isinstance(name, str) or parent is None:
            return None
        return f"{parent}/{name}" if parent else name

    @classmethod
    def _flatten_files(
        cls, items: list[Any], parent: str | None = ""
    ) -> list[Mapping[str, Any]]:
        result: list[Mapping[str, Any]] = []
        for item in items:
            if not isinstance(item, dict) or _reports_failure(item):
                raise _invalid_response()
            origin = item.get("origin", "local")
            if origin == "sdcard":
                continue
            if origin != "local":
                raise _invalid_response()
            item_type = item.get("type", "machinecode")
            if (
                not isinstance(item_type, str)
                or not item_type
                or item_type != item_type.strip()
            ):
                raise _invalid_response()
            if item_type == "folder":
                children = item.get("children")
                if not isinstance(children, list):
                    raise _invalid_response()
                result.extend(
                    cls._flatten_files(children, cls._inventory_path(item, parent))
                )
                continue
            if "children" in item:
                raise _invalid_response()
            if item_type != "machinecode":
                continue
            path = cls._inventory_path(item, parent)
            if path is None:
                raise _invalid_response()
            name = item.get("name", path)
            result.append(
                {
                    "path": path,
                    "filename": name,
                    "size": item.get("size"),
                    "modified": item.get("date"),
                }
            )
        return result

    async def list_files(self) -> list[Mapping[str, Any]]:
        body = await self._request(
            "GET", "/api/files?recursive=true", expected_status=200
        )
        if isinstance(body, dict):
            if _reports_failure(body):
                raise _invalid_response()
            files = body.get("files")
        else:
            files = body
        if not isinstance(files, list):
            raise _invalid_response()
        return self._flatten_files(files)

    async def upload(self, local_path: Path, remote_filename: str) -> dict[str, Any]:
        target = self._file_path(remote_filename)
        *parent_parts, filename = target.split("/")
        data = {"select": "false", "print": "false"}
        if parent_parts:
            data["path"] = "/".join(unquote(part) for part in parent_parts)
        with local_path.open("rb") as content:
            body = await self._request(
                "POST",
                "/api/files/local",
                files={"file": (filename, content, "application/octet-stream")},
                data=data,
            )
        return body if isinstance(body, dict) else {"ok": True}

    async def delete_file(self, remote_filename: str) -> dict[str, Any]:
        return await self._request(
            "DELETE", f"/api/files/local/{self._file_path(remote_filename)}"
        )

    async def start(self, remote_filename: str) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/api/files/local/{self._file_path(remote_filename)}",
            starting=True,
            json={"command": "select", "print": True},
        )

    async def pause(self) -> dict[str, Any]:
        return await self._request(
            "POST", "/api/job", json={"command": "pause", "action": "pause"}
        )

    async def resume(self) -> dict[str, Any]:
        return await self._request(
            "POST", "/api/job", json={"command": "pause", "action": "resume"}
        )

    async def cancel(self) -> dict[str, Any]:
        return await self._request("POST", "/api/job", json={"command": "cancel"})

    async def run_gcode(self, script: str) -> dict[str, Any]:
        del script
        self._unsupported()

    async def emergency_stop(self) -> dict[str, Any]:
        self._unsupported()

    @staticmethod
    def _unsupported() -> Never:
        raise OctoPrintError(
            "operation_not_supported_for_provider",
            code="operation_not_supported_for_provider",
        )

    async def print_history(self, *, since: datetime | None, limit: int) -> HistoryPage:
        """The latest run of each file that has one, oldest first.

        OctoPrint keeps per-file counters and the last run only, so earlier
        runs of a file are counted in ``total_runs`` but cannot be listed.
        """
        if limit <= 0:
            raise ValueError("history limit must be positive")
        body = await self._request("GET", "/api/files?recursive=true")
        files = body if isinstance(body, list) else body.get("files", [])
        items = self._file_items(files if isinstance(files, list) else [])
        runs = sorted(
            (
                run
                for item in items
                if (run := _last_run(item)) is not None
                and (since is None or run.started_at > since)
            ),
            key=lambda run: run.started_at,
        )
        return HistoryPage(
            runs=tuple(runs[:limit]),
            complete=len(runs) <= limit,
            total_runs=sum(_run_count(item) for item in items),
        )

    @classmethod
    def _file_items(cls, items: list[Any]) -> list[Mapping[str, Any]]:
        found: list[Mapping[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "folder":
                children = item.get("children")
                if isinstance(children, list):
                    found.extend(cls._file_items(children))
            elif item.get("type") in (None, "machinecode"):
                found.append(item)
        return found

    def _push_url(self) -> str:
        if self.base_url.startswith("https://"):
            return "wss://" + self.base_url[len("https://") :] + "/sockjs/websocket"
        if self.base_url.startswith("http://"):
            return "ws://" + self.base_url[len("http://") :] + "/sockjs/websocket"
        return self.base_url + "/sockjs/websocket"

    async def _push_session(self) -> str:
        """Log in passively with the API key; the push socket needs a session."""
        try:
            body = await self._request("POST", "/api/login", json={"passive": True})
        except OctoPrintError as exc:
            if exc.code in {
                "provider_endpoint_not_supported",
                "provider_invalid_response",
            }:
                raise _PushUnavailable(str(exc)) from exc
            raise
        name, session = body.get("name"), body.get("session")
        if not isinstance(name, str) or not isinstance(session, str):
            raise _PushUnavailable("octoprint login returned no session")
        return f"{name}:{session}"

    @classmethod
    def _push_status(cls, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Normalize a ``current`` or ``history`` push payload like a poll.

        A push carries temperatures only when they changed, so heaters are
        reported only when the payload has a reading.
        """
        temps = payload.get("temps")
        latest = temps[-1] if isinstance(temps, list) and temps else None
        printer = {"state": payload.get("state"), "temperature": latest}
        return cls._normalize_status(printer, payload, push=True)

    @staticmethod
    def _ending(filename: str, state: str, message: str = "") -> dict[str, Any]:
        """How a print ended. OctoPrint sends no event for one it lost while paused."""
        return {
            "print_stats": {
                "state": state,
                "filename": filename,
                "message": message,
                "remaining_minutes": None,
            }
        }

    @classmethod
    def _event_status(cls, event: Mapping[str, Any]) -> dict[str, Any] | None:
        kind = event.get("type")
        payload = event.get("payload")
        payload = payload if isinstance(payload, Mapping) else {}
        state = _TERMINAL_EVENTS.get(str(kind))
        if kind == "PrintFailed":
            state = "cancelled" if payload.get("reason") == "cancelled" else "error"
        filename = payload.get("path") or payload.get("name")
        if state is None or not isinstance(filename, str) or not filename:
            return None
        return cls._ending(filename, state)

    @classmethod
    def _tell_end(cls, status: dict[str, Any]) -> dict[str, Any]:
        """Report the end of a print to those who follow it.

        OctoPrint enters ``Finishing`` only from the end of a file, together with
        ``PrintDone``. A connection that opens later never receives that event.
        """
        stats = status.get("print_stats", {})
        filename = stats.get("filename")
        if stats.get("state") != _FINISHING or not filename:
            return status
        ending = cls._ending(filename, "complete")["print_stats"]
        return {**status, "print_stats": {**stats, **ending}}

    @staticmethod
    def _still_finishing(stats: Mapping[str, Any], done: str) -> bool:
        """Whether a frame after ``PrintDone`` still shows the print that ended.

        OctoPrint announces the end in its state ``Finishing``, which counts as
        printing until the printer has carried out its last moves.
        """
        return stats.get("state") == "printing" and stats.get("filename") in (
            None,
            "",
            done,
        )

    async def _subscribe_push(
        self,
        on_status: Callable[[dict[str, Any]], Awaitable[None]],
        stop_event: asyncio.Event | None,
    ) -> None:
        auth = await self._push_session()
        try:
            async with self._websocket_connector(
                self._push_url(), max_size=4 * 1024 * 1024
            ) as websocket:
                await websocket.send(json.dumps({"auth": auth}))
                printing: str | None = None
                done: str | None = None
                while stop_event is None or not stop_event.is_set():
                    try:
                        raw = await asyncio.wait_for(
                            websocket.recv(), timeout=_PUSH_RECEIVE_TIMEOUT
                        )
                    except asyncio.TimeoutError:
                        # An idle OctoPrint without a connected printer can
                        # stay quiet; confirm it is reachable by polling once.
                        status = await self.query_status()
                        await on_status(
                            self._tell_end(status.get("result", {}).get("status", {}))
                        )
                        continue
                    try:
                        message = json.loads(raw)
                    except ValueError:
                        continue
                    if not isinstance(message, dict):
                        continue
                    if "reauthRequired" in message:
                        return
                    for key in ("history", "current"):
                        payload = message.get(key)
                        if isinstance(payload, Mapping):
                            status = self._tell_end(self._push_status(payload))
                            stats = status.get("print_stats", {})
                            if done and self._still_finishing(stats, done):
                                stats |= self._ending(done, "complete")["print_stats"]
                            elif "state" in stats:
                                done = None
                            if printing and stats.get("state") == "shutdown":
                                await on_status(
                                    self._ending(
                                        printing, "error", stats.get("message", "")
                                    )
                                )
                            if "state" in stats:
                                active = stats["state"] in ("printing", "paused")
                                printing = (
                                    stats.get("filename") or printing
                                    if active
                                    else None
                                )
                            if status:
                                await on_status(status)
                    event = message.get("event")
                    if isinstance(event, Mapping):
                        status = self._event_status(event)
                        if event.get("type") == "PrintStarted":
                            done = None
                        if status is not None:
                            printing = None
                            ended = status["print_stats"]
                            done = (
                                ended["filename"]
                                if ended["state"] == "complete"
                                else None
                            )
                            await on_status(status)
        except InvalidHandshake as exc:
            # No push endpoint behind this address (a proxy, an old server).
            raise _PushUnavailable(str(exc)) from exc
        except (WebSocketException, OSError) as exc:
            raise OctoPrintError(f"octoprint push disconnected: {exc}") from exc

    async def _poll_once(
        self,
        on_status: Callable[[dict[str, Any]], Awaitable[None]],
        stop_event: asyncio.Event | None,
    ) -> None:
        """One reading, then a paced return so the caller's loop polls again."""
        status = await self.query_status()
        await on_status(self._tell_end(status.get("result", {}).get("status", {})))
        if stop_event is None:
            await asyncio.sleep(_POLL_SECONDS)
            return
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=_POLL_SECONDS)
        except asyncio.TimeoutError:
            return

    async def subscribe_status(
        self,
        on_status: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        """Follow the push API; poll every two seconds where it is unavailable.

        Push reports each state change as it happens, including the brief
        ``Cancelling`` state a poll can miss, and the terminal print events.
        Where push is unavailable this is one poll, as the caller loops; the
        push attempt is then skipped for a while rather than retried on
        every poll.
        """
        retry_at = _PUSH_UNAVAILABLE_UNTIL.get(self.base_url)
        if retry_at is None or time.monotonic() >= retry_at:
            try:
                await self._subscribe_push(on_status, stop_event)
                return
            except _PushUnavailable as exc:
                _PUSH_UNAVAILABLE_UNTIL[self.base_url] = (
                    time.monotonic() + _PUSH_RETRY_SECONDS
                )
                self._logger.info(
                    "octoprint push unavailable, polling instead: %s", exc
                )
        await self._poll_once(on_status, stop_event)

    async def subscribe_snapshots(
        self,
        on_snapshot: SnapshotCallback,
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        async def convert(status: dict[str, Any]) -> None:
            await on_snapshot(PrinterSnapshot.from_legacy_payload(status))

        await self.subscribe_status(convert, stop_event=stop_event)


class OctoPrintFactory:
    provider_id = ProviderId.OCTOPRINT
    capabilities = OCTOPRINT_CAPABILITIES

    def __init__(
        self,
        *,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
        http_client_factory: HttpClientFactory | None = None,
        websocket_connector: WebSocketConnector | None = None,
    ) -> None:
        self._timeout = timeout
        self._transport = transport
        self._http_client_factory = http_client_factory
        self._websocket_connector = websocket_connector

    def build(self, config: PrinterConfig) -> PrinterClient:
        if not isinstance(config, OctoPrintConfig):
            raise ProviderError(
                "provider_config_mismatch", code="provider_config_mismatch"
            )
        return OctoPrintClient(
            config,
            timeout=self._timeout,
            transport=self._transport,
            http_client_factory=self._http_client_factory,
            websocket_connector=self._websocket_connector,
        )
