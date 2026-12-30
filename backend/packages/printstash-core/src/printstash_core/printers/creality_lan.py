"""Read the status stream and the print history of stock Creality LAN firmware."""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import (
    AbstractAsyncContextManager,
    AsyncExitStack,
    aclosing,
    asynccontextmanager,
    suppress,
)
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol, Self
from urllib.parse import urlsplit

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, WebSocketException
from websockets.frames import CloseCode

from .catalog import PROVIDER_DEFINITIONS
from .creality_lan_cfs import CfsWatch
from .dialing import printer_websocket
from .history import HISTORY_UNANSWERED, HistoryPage, ProviderRun, RunOutcome
from .models import (
    CHAMBER_SENSOR,
    FEED_MAPPING_UNSUPPORTED,
    CrealityLanConfig,
    FileRefusal,
    PrintCommandFailure,
    ProviderError,
    ProviderId,
    StartRefusal,
    remaining_minutes,
    telemetry_counter,
    telemetry_number,
)
from .monitoring import MonitoringClient

_STATES = {
    0: "standby",
    1: "printing",
    2: "complete",
    3: "error",
    4: "cancelled",
    5: "paused",
    6: "printing",
    7: "busy",
    8: "paused",
    9: "busy",
}
_ACTIVE = {1, 5, 6, 8}
_INACTIVE = {0, 2, 3, 4}
_START_COUNTERS = {"printJobTime", "printProgress", "usedMaterialLength"}
_LAYERS = {"layer", "TotalLayer"}
_MEASUREMENTS = (
    _START_COUNTERS | _LAYERS | {"printId", "printStartTime", "printLeftTime"}
)
_START_EVIDENCE = _MEASUREMENTS | {"state", "printFileName", "model"}
_FIELDS = _MEASUREMENTS | {
    "state",
    "model",
    "printFileName",
    "nozzleTemp",
    "targetNozzleTemp",
    "bedTemp0",
    "targetBedTemp0",
    "boxTemp",
    "curFeedratePct",
    "curFlowratePct",
    "modelFanPct",
}


_GCODE_ROOTS = ("/usr/data/printer_data/gcodes", "/mnt/UDISK/printer_data/gcodes")
_FILE_LISTINGS = {"retGcodeFileInfo", "retGcodeFileInfo2"}
_HISTORY = "historyList"
_OUTCOMES = {1: RunOutcome.COMPLETED, 0: RunOutcome.FAILED}
_HEARTBEAT = "heart_beat"
_ACKNOWLEDGEMENT = "ok"
_FILE_LISTING_BYTES = 16 * 1024 * 1024
_LISTING_RETRY_S = 1
_UPLOAD_INDEXING_S = 8
_CONTROL_S = 12
_STOPPING_S = 90
_START_PREPARATION_S = 12
_START_CONFIRMATION_S = 12


class _Socket(Protocol):
    async def recv(self) -> str | bytes: ...

    async def send(self, message: str) -> None: ...


Connector = Callable[..., AbstractAsyncContextManager[_Socket]]


class _DirectConnection(connect):
    def process_redirect(self, exc: Exception) -> Exception:
        return exc


def _connect_directly(url: str, **options: Any) -> AbstractAsyncContextManager[Any]:
    return printer_websocket(url, connect=_DirectConnection, **options)


def creality_address(url: str) -> str:
    try:
        parts = urlsplit(url)
        valid = (
            parts.scheme == "ws"
            and parts.hostname
            and parts.port
            and parts.path in ("", "/")
            and all(
                c.isprintable() and not c.isspace() and c not in "@\\?#" for c in url
            )
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("creality_url_invalid")
    return url


def _invalid_response() -> ProviderError:
    return ProviderError("creality_invalid_response", code="provider_invalid_response")


class _BrokenHistory(ProviderError):
    """An unreadable history message, which says nothing about the status."""

    def __init__(self) -> None:
        super().__init__("creality_invalid_history", code="provider_invalid_response")


def _unreadable(raw: str | bytes) -> ProviderError:
    text = raw if isinstance(raw, str) else raw.decode(errors="replace")
    return _BrokenHistory() if f'"{_HISTORY}"' in text else _invalid_response()


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise _invalid_response()
    return result


def _decode(raw: str | bytes) -> dict[str, object]:
    try:
        frame = json.loads(raw, object_pairs_hook=_unique_fields)
    except ValueError, RecursionError, ProviderError:
        raise _unreadable(raw) from None
    if not isinstance(frame, dict):
        raise _invalid_response()
    if "state" in frame and (
        type(frame["state"]) is not int or frame["state"] not in _STATES
    ):
        raise _invalid_response()
    return frame


async def _receive(socket: _Socket) -> dict[str, object]:
    """The next message about the printer, answering heartbeats on the way.

    Firmware that gets no answer to a heartbeat closes the connection.
    """
    while True:
        raw = await socket.recv()
        if raw in (_ACKNOWLEDGEMENT, _ACKNOWLEDGEMENT.encode()):
            continue
        frame = _decode(raw)
        if frame.get("ModeCode") == _HEARTBEAT:
            await socket.send(_ACKNOWLEDGEMENT)
        elif frame.keys() != {"connectionCount"}:
            return frame


async def _receive_past_history(socket: _Socket) -> dict[str, object]:
    """The next message, or nothing for a history that cannot be read.

    Every client gets the history that any of them asked for.
    """
    try:
        return await _receive(socket)
    except _BrokenHistory:
        return {}


async def _readings(socket: _Socket, cfs: CfsWatch | None = None) -> dict[str, object]:
    """The status in the next message, or nothing when it brings none."""
    frame = await _receive_past_history(socket)
    if cfs is not None:
        cfs.hear(frame)
    return {key: value for key, value in frame.items() if key in _FIELDS}


def _filename(value: object) -> str | None:
    if value in ("", None):
        return None
    if not isinstance(value, str) or not value.isprintable() or len(value) > 4096:
        raise _invalid_response()
    name = value
    for root in _GCODE_ROOTS:
        if value.startswith(f"{root}/"):
            name = value.removeprefix(f"{root}/")
            break
    if "\\" in name or any(
        not part.strip() or part in (".", "..")
        for part in name.removeprefix("/").split("/")
    ):
        raise _invalid_response()
    return name


def _identifier(value: object) -> str | None:
    if (
        isinstance(value, str)
        and value.strip()
        and value.isprintable()
        and len(value) <= 128
    ):
        return value
    return None


def _identity_changed(
    previous: Mapping[str, object], delta: Mapping[str, object]
) -> bool:
    return any(
        previous.get(k) and delta.get(k) and previous[k] != delta[k]
        for k in ("printId", "printStartTime", "printFileName")
    )


def _new_run(previous: Mapping[str, object], delta: Mapping[str, object]) -> bool:
    if previous.get("state") in _INACTIVE and delta.get("state") in _ACTIVE | {9}:
        return True
    if _identity_changed(previous, delta):
        return True
    elapsed = telemetry_counter(previous.get("printJobTime"))
    current = telemetry_counter(delta.get("printJobTime"))
    return elapsed is not None and current is not None and current < elapsed


def _omitted_readings(
    previous: Mapping[str, object], delta: Mapping[str, object]
) -> dict[str, int]:
    if (
        previous.get("state") not in _INACTIVE
        or delta.get("state") not in _ACTIVE
        or not _identifier(delta.get("printId"))
        or not telemetry_counter(delta.get("printStartTime"))
        or (
            previous.get("printId") == delta["printId"]
            and previous.get("printStartTime") == delta["printStartTime"]
        )
        or not _filename(delta.get("printFileName", previous.get("printFileName")))
    ):
        return {}
    omitted: dict[str, int] = {}
    for key in _START_COUNTERS - delta.keys():
        if telemetry_counter(previous.get(key)) == 0:
            omitted[key] = 0
    for key in _LAYERS - delta.keys():
        if count := telemetry_counter(previous.get(key)):
            omitted[key] = count
    return omitted


def _merge(report: dict[str, object], delta: dict[str, object]) -> None:
    if "state" not in report and "state" not in delta:
        raise _invalid_response()
    if delta.get("state", report.get("state")) in (2, 3, 4) and not _identity_changed(
        report, delta
    ):
        for field in ("printJobTime", "usedMaterialLength"):
            if telemetry_counter(delta.get(field)) == 0 and telemetry_counter(
                report.get(field)
            ):
                delta.pop(field)
    if _new_run(report, delta):
        if (
            report.get("state") == 9
            and telemetry_counter(report.get("printProgress")) == 0
        ):
            delta.setdefault("printProgress", report["printProgress"])
        for key in _MEASUREMENTS:
            report.pop(key, None)
    if delta.get("state") == 7 and report.get("state") in _ACTIVE:
        delta.pop("state")
    report.update(delta)


def _percent(value: object, maximum: int = 100) -> float | None:
    amount = telemetry_number(value)
    return amount / 100 if amount is not None and 0 <= amount <= maximum else None


def _layers(report: Mapping[str, object]) -> tuple[int | None, int | None]:
    current = telemetry_counter(report.get("layer")) or None
    total = telemetry_counter(report.get("TotalLayer")) or None
    if current and total and current > total:
        return None, None
    return current, total


def _normalize(report: Mapping[str, Any]) -> dict[str, Any]:
    state = _STATES[report["state"]]
    active = state in {"printing", "paused"}
    job = report if active or state in {"complete", "cancelled", "error"} else {}
    chamber = telemetry_number(report.get("boxTemp"))
    if chamber == 0 and report.get("model") in ("F005", "F018"):
        chamber = None
    current, total = _layers(job) if active else (None, None)
    return {
        "print_stats": {
            "state": state,
            "filename": _filename(job.get("printFileName")),
            "run_id": _identifier(job.get("printId")),
            "run_started_at": telemetry_counter(job.get("printStartTime")) or None,
            "print_duration": telemetry_counter(job.get("printJobTime")),
            "filament_used": telemetry_counter(job.get("usedMaterialLength")),
            "remaining_minutes": remaining_minutes(job.get("printLeftTime"))
            if active
            else None,
            "external_current_layer": current,
            "external_total_layers": total,
        },
        "virtual_sdcard": {"progress": _percent(job.get("printProgress"))},
        "extruder": {
            "temperature": telemetry_number(report.get("nozzleTemp")),
            "target": telemetry_number(report.get("targetNozzleTemp")),
        },
        "heater_bed": {
            "temperature": telemetry_number(report.get("bedTemp0")),
            "target": telemetry_number(report.get("targetBedTemp0")),
        },
        CHAMBER_SENSOR: {"temperature": chamber},
        "fan": {"speed": _percent(report.get("modelFanPct"))},
        "gcode_move": {
            "speed_factor": _percent(report.get("curFeedratePct"), 1000),
            "extrude_factor": _percent(report.get("curFlowratePct"), 1000),
        },
    }


def _require_idle(frame: Mapping[str, object]) -> None:
    if frame.get("state", 0) not in _INACTIVE:
        raise ProviderError("creality_printing", code="provider_busy")


def _ended_run(row: object) -> ProviderRun | None:
    """One ended print, or None when its record cannot say how or when it ran.

    A record keeps its zeros from the start of the print until its end is
    written, so one without time used has no known result. A result of 0 covers a
    cancel and a failure alike. Its ``id`` is the start time again and not the
    ``printId`` of the status, so it is no run ID. Whether the time used includes
    pauses is not known, which makes the end the earliest possible one.
    """
    if not isinstance(row, dict):
        return None
    try:
        filename = _filename(row.get("filename"))
    except ProviderError:
        return None
    started = telemetry_counter(row.get("starttime"))
    seconds = telemetry_counter(row.get("usagetime"))
    result = telemetry_counter(row.get("printfinish"))
    if not filename or not started or not seconds or result not in _OUTCOMES:
        return None
    started_at = datetime.fromtimestamp(started, UTC)
    used_mm = telemetry_number(row.get("usagematerial"))
    return ProviderRun(
        filename=filename,
        started_at=started_at,
        finished_at=started_at + timedelta(seconds=seconds),
        outcome=_OUTCOMES[result],
        status=str(result),
        total_duration_s=seconds,
        filament_used_mm=used_mm if used_mm is not None and used_mm >= 0 else None,
    )


class CrealityLanClient(MonitoringClient):
    capabilities = PROVIDER_DEFINITIONS[ProviderId.CREALITY_LAN].capabilities

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 15.0,
        websocket_connector: Connector = _connect_directly,
    ) -> None:
        self.config = CrealityLanConfig(base_url)
        self._timeout = timeout
        self._connect = websocket_connector

    @classmethod
    def from_config(
        cls,
        config: CrealityLanConfig,
        *,
        timeout: float = 15.0,
        websocket_connector: Connector = _connect_directly,
    ) -> Self:
        return cls(
            config.base_url, timeout=timeout, websocket_connector=websocket_connector
        )

    def _connection(
        self, timeout: float, *, close_timeout: float = 2
    ) -> AbstractAsyncContextManager[_Socket]:
        options: dict[str, Any] = {
            "open_timeout": timeout,
            "close_timeout": close_timeout,
            "compression": None,
            "max_size": _FILE_LISTING_BYTES,
        }
        if "proxy" in inspect.signature(connect).parameters:
            options["proxy"] = None
        config = self._require_config(CrealityLanConfig)
        return self._connect(creality_address(config.base_url), **options)

    async def _confirm_readings(
        self,
        report: dict[str, object],
        omitted: dict[str, int],
    ) -> None:
        timeout = min(self._timeout, 0.2)
        try:
            async with AsyncExitStack() as stack, asyncio.timeout(timeout):
                socket = await stack.enter_async_context(
                    self._connection(timeout, close_timeout=0.05)
                )
                fresh = await _readings(socket)
        except ProviderError, WebSocketException, OSError, ValueError:
            return
        if any(
            fresh.get(key) != report[key] for key in _START_EVIDENCE & report.keys()
        ):
            return
        current, total = _layers(fresh)
        for key, value in omitted.items():
            if key in _LAYERS and current is None and total is None:
                continue
            if telemetry_counter(fresh.get(key)) == value:
                report[key] = fresh[key]

    async def _stream(
        self, stop_event: asyncio.Event | None = None
    ) -> AsyncGenerator[dict[str, Any]]:
        if stop_event is not None and stop_event.is_set():
            return
        try:
            async with self._connection(self._timeout) as socket:
                report: dict[str, object] = {}
                prior_file: object = None
                cfs = CfsWatch(asyncio.get_running_loop().time)
                async with asyncio.timeout(self._timeout):
                    greeting = await _readings(socket, cfs)
                if stop_event is not None and stop_event.is_set():
                    return
                _merge(report, greeting)
                yield _normalize(report) | cfs.status()
                while stop_event is None or not stop_event.is_set():
                    if question := cfs.question():
                        await socket.send(question)
                    if cfs.has_news:
                        yield _normalize(report) | cfs.status()
                    try:
                        async with asyncio.timeout(
                            1 if stop_event is not None else None
                        ):
                            delta = await _readings(socket, cfs)
                    except TimeoutError:
                        continue
                    if delta:
                        omitted = _omitted_readings(report, delta)
                        if report.get("state") in _INACTIVE and delta.get("state") == 9:
                            prior_file = report.pop("printFileName", None)
                        _merge(report, delta)
                        if prior_file is not None and report.get("state") != 9:
                            report.setdefault("printFileName", prior_file)
                            prior_file = None
                        if omitted:
                            await self._confirm_readings(report, omitted)
                        if stop_event is not None and stop_event.is_set():
                            return
                        yield _normalize(report) | cfs.status()
        except TimeoutError:
            raise ProviderError("creality_timeout", code="provider_timeout") from None
        except WebSocketException, OSError, ValueError:
            raise ProviderError(
                "creality_transport_error", code="provider_transport_error"
            ) from None

    async def query_status(self) -> dict[str, Any]:
        async with aclosing(self._stream()) as stream:
            return {"result": {"status": await anext(stream)}}

    @asynccontextmanager
    async def _idle_connection(self) -> AsyncGenerator[_Socket]:
        """A connection of its own, so that no answer costs the monitor."""
        try:
            async with (
                asyncio.timeout(self._timeout),
                self._connection(self._timeout) as socket,
            ):
                greeting = await _receive(socket)
                if "state" not in greeting:
                    raise _invalid_response()
                _require_idle(greeting)
                yield socket
        except TimeoutError:
            raise ProviderError("creality_timeout", code="provider_timeout") from None
        except WebSocketException, OSError, ValueError:
            raise ProviderError(
                "creality_transport_error", code="provider_transport_error"
            ) from None

    async def _history(self) -> list[object]:
        """The rows of the history, or the silence of a printer that is still idle.

        A printer that was switched off or began a print is silent too, so silence
        counts only once the printer has greeted a new connection.
        """
        silent = False
        try:
            async with self._idle_connection() as socket:
                await socket.send(
                    json.dumps({"method": "get", "params": {"reqHistory": 1}})
                )
                silent = True
                while True:
                    frame = await _receive(socket)
                    _require_idle(frame)
                    if _HISTORY in frame:
                        silent = False
                        rows = frame[_HISTORY]
                        if not isinstance(rows, list):
                            raise _invalid_response()
                        return rows
        except ProviderError as exc:
            if not silent or exc.code != "provider_timeout":
                raise
        async with self._idle_connection():
            pass
        raise ProviderError("creality_history_unanswered", code=HISTORY_UNANSWERED)

    async def print_history(self, *, since: datetime | None, limit: int) -> HistoryPage:
        """Ended prints, oldest first, read only while the printer is idle.

        A recorded K2 Pro left the requests sent during a print unanswered.
        """
        if limit < 1:
            raise ValueError("history limit must be positive")
        runs = sorted(
            (
                run
                for row in await self._history()
                if (run := _ended_run(row)) is not None
                and (since is None or run.started_at > since)
            ),
            key=lambda run: run.started_at,
        )
        return HistoryPage(runs=tuple(runs[:limit]), complete=len(runs) <= limit)

    async def model_code(self) -> str | None:
        try:
            async with (
                asyncio.timeout(self._timeout),
                self._connection(self._timeout) as socket,
            ):
                greeting = await _receive(socket)
        except TimeoutError:
            raise ProviderError("creality_timeout", code="provider_timeout") from None
        except WebSocketException, OSError, ValueError:
            raise ProviderError(
                "creality_transport_error", code="provider_transport_error"
            ) from None
        return _identifier(greeting.get("model"))

    async def subscribe_status(
        self,
        on_status: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        async with aclosing(self._stream(stop_event)) as stream:
            async for status in stream:
                await on_status(status)


def _listed_path(frame: Mapping[str, object], name: str) -> str | None:
    allowed = {f"{root}/{name}" for root in _GCODE_ROOTS}
    files = frame.get("retGcodeFileInfo2")
    if isinstance(files, list):
        for entry in files:
            if (
                isinstance(entry, dict)
                and isinstance(path := entry.get("path"), str)
                and path in allowed
            ):
                return path
    legacy = frame.get("retGcodeFileInfo")
    if isinstance(legacy, dict) and isinstance(entries := legacy.get("fileInfo"), str):
        for row in entries.split(";"):
            match row.split(":"):
                case [root, filename, *_] if root in _GCODE_ROOTS and filename == name:
                    return f"{root}/{name}"
                case _:
                    continue
    return None


def _command_socket(url: str) -> AbstractAsyncContextManager[_Socket]:
    options: dict[str, Any] = {
        "compression": None,
        "close_timeout": 1,
        "max_size": _FILE_LISTING_BYTES,
    }
    if "proxy" in inspect.signature(connect).parameters:
        options["proxy"] = None
    return _connect_directly(creality_address(url), **options)


async def control_print(url: str, action: Literal["pause", "resume", "cancel"]) -> None:
    """Confirm a command from a state change on the same connection.

    Parking or reheating can take a minute. The printer says at once that it is
    carrying the command out, and that already proves it was taken. A cancel ends the
    print's record, so it waits until the printer has stopped.
    """
    allowed, params, reached = {
        "pause": ({1}, {"pause": 1}, {5, 6}),
        "resume": ({5}, {"pause": 0}, {1, 8}),
        "cancel": (_ACTIVE, {"stop": 1}, {4}),
    }[action]
    stopping = False
    try:
        async with (
            asyncio.timeout(_CONTROL_S) as limit,
            _command_socket(url) as socket,
        ):
            greeting = await _readings(socket)
            if greeting.get("state") not in allowed:
                raise ProviderError(
                    "provider_command_rejected", code="provider_command_rejected"
                )
            await socket.send(json.dumps({"method": "set", "params": params}))
            while True:
                update = await _readings(socket)
                if _identity_changed(greeting, update):
                    raise _invalid_response()
                if update.get("state") in reached:
                    return
                if update.get("state") in _INACTIVE:
                    raise _invalid_response()
                if update.get("state") == 7 and not stopping:
                    stopping = True
                    limit.reschedule(asyncio.get_running_loop().time() + _STOPPING_S)
    except TimeoutError:
        if not stopping:
            raise
        raise ProviderError(
            PrintCommandFailure.UNCONFIRMED, code=PrintCommandFailure.UNCONFIRMED
        ) from None


class StartNotSent(ProviderError):
    """The start order never left, so nothing can have begun."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason, code=reason)


def _require_startable(frame: Mapping[str, object]) -> None:
    if frame.get("state", 0) not in _INACTIVE:
        raise StartNotSent(StartRefusal.BUSY)
    if frame.get("cfsConnect"):
        raise StartNotSent(FEED_MAPPING_UNSUPPORTED)


async def _startable_path(socket: _Socket, name: str) -> str:
    """The listed path of a file that a free printer can print unattended.

    A listing can predate the upload: the printer had not indexed the file yet, or
    it was answering another client. So a listing without the file is asked again.
    """
    greeting = await _receive(socket)
    if "state" not in greeting:
        raise _invalid_response()
    _require_startable(greeting)
    clock = asyncio.get_running_loop().time
    give_up = clock() + _UPLOAD_INDEXING_S
    while True:
        await socket.send(json.dumps({"method": "get", "params": {"reqGcodeFile": 1}}))
        retry_at: float | None = None
        wait = asyncio.timeout_at(None)
        try:
            async with wait:
                while True:
                    frame = await _receive_past_history(socket)
                    _require_startable(frame)
                    if path := _listed_path(frame, name):
                        return path
                    if retry_at is None and frame.keys() & _FILE_LISTINGS:
                        retry_at = clock() + _LISTING_RETRY_S
                        if retry_at > give_up:
                            raise StartNotSent(FileRefusal.NOT_VISIBLE)
                        wait.reschedule(retry_at)
        except TimeoutError:
            if not wait.expired():
                raise


async def _prepare_start(
    connections: AsyncExitStack, url: str, name: str
) -> tuple[_Socket, str]:
    """Everything before the start order, where any failure proves no start."""
    try:
        async with asyncio.timeout(_START_PREPARATION_S):
            socket = await connections.enter_async_context(_command_socket(url))
            return socket, await _startable_path(socket, name)
    except ConnectionClosed as exc:
        too_large = exc.sent is not None and exc.sent.code == CloseCode.MESSAGE_TOO_BIG
        raise StartNotSent(
            FileRefusal.LIST_TOO_LARGE if too_large else StartRefusal.NO_ANSWER
        ) from None
    except WebSocketException, OSError, ValueError:
        raise StartNotSent(StartRefusal.NO_ANSWER) from None
    except ProviderError as exc:
        if isinstance(exc, StartNotSent):
            raise
        raise StartNotSent(StartRefusal.NO_ANSWER) from exc


async def _printing(url: str, name: str) -> None:
    """Wait for the print to show. A reading that fails says nothing about it."""
    client = CrealityLanClient(url)
    async with asyncio.timeout(_START_CONFIRMATION_S):
        while True:
            with suppress(ProviderError):
                snapshot = await client.query_snapshot()
                if snapshot.state == "printing" and snapshot.filename == name:
                    return
            await asyncio.sleep(0.5)


async def start_listed_file(url: str, name: str) -> None:
    """Issue one start only after seeing the exact name on the controller.

    A connected CFS refuses every start: this route cannot choose its slots. The
    connection stays open until the print shows, because a printer can lose a start
    whose connection closes right behind it.
    """
    async with AsyncExitStack() as connections:
        socket, path = await _prepare_start(connections, url, name)
        await socket.send(
            json.dumps({"method": "set", "params": {"opGcodeFile": "printprt:" + path}})
        )
        await _printing(url, name)
