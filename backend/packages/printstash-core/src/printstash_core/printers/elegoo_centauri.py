"""Framework-neutral Elegoo Centauri Carbon provider client."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
import time
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Generator,
    Mapping,
    Sequence,
)
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from enum import IntEnum
from math import isfinite
from pathlib import Path
from typing import Any, Never, Protocol, cast

from pycentauri.cc2 import CC2Printer
from pycentauri.client import PrinterError, RequestTimeoutError
from pycentauri.models import PrintStatus
from websockets.exceptions import WebSocketException

from .contracts import PrinterClient, SnapshotCallback
from .dialing import dial_host_async
from .elegoo_canvas import CanvasWatch
from .elegoo_faults import faults_of
from .elegoo_sharing import CarbonPrinter, Heard, NotLent, SharedConnection
from .elegoo_stage import stage_of
from .history import HistoryPage, ProviderRun, RunOutcome
from .models import (
    CHAMBER_SENSOR,
    Capability,
    ElegooCentauriConfig,
    FileRefusal,
    PrintArtifactFormat,
    PrintCommandFailure,
    PrinterConfig,
    PrinterSnapshot,
    ProviderCapabilities,
    ProviderError,
    ProviderId,
    StartRefusal,
    progress_fraction,
    remaining_minutes,
    telemetry_counter,
    telemetry_number,
)


class ElegooCentauriError(RuntimeError):
    def __init__(self, detail: str, *, code: str = "provider_transport_error") -> None:
        super().__init__(detail)
        self.code = code


class _StartOutcomeUnknown(ElegooCentauriError):
    def __init__(self) -> None:
        super().__init__("dispatch_outcome_unknown", code="dispatch_outcome_unknown")


class _CommandUnconfirmed(ElegooCentauriError):
    def __init__(self) -> None:
        super().__init__(
            PrintCommandFailure.UNCONFIRMED, code=PrintCommandFailure.UNCONFIRMED
        )


class _FileNotVisible(ElegooCentauriError):
    """The printer answered a start that it cannot find the file.

    Elegoo's own SDK (elegoo-link) gives each model's code this meaning.
    """

    def __init__(self) -> None:
        super().__init__(FileRefusal.NOT_VISIBLE, code=FileRefusal.NOT_VISIBLE)


_CARBON_FILE_NOT_FOUND = 2
_CARBON_2_FILE_NOT_FOUND = 1021
_FILE_VISIBLE_RETRIES = 5
_FILE_VISIBLE_WAIT_S = 2.0

_CARBON_2_ANSWER_S = 15.0
_CARBON_2_LATE_ANSWER_S = 5.0
_CARBON_2_STATUS_S = 5.0
_AT_REST = frozenset(
    {
        PrintStatus.IDLE,
        PrintStatus.PAUSED,
        PrintStatus.STOPPED,
        PrintStatus.COMPLETED,
        PrintStatus.PRINTING,
        PrintStatus.ERROR,
    }
)

_CONNECTION_LOST = (OSError, asyncio.TimeoutError, WebSocketException)

# Allow time for pycentauri's fallback status poll before declaring an outage.
_STATUS_UPDATE_TIMEOUT = 30.0


ELEGOO_CENTAURI_CAPABILITIES = ProviderCapabilities(
    supported=frozenset(
        {
            Capability.START,
            Capability.PAUSE,
            Capability.RESUME,
            Capability.CANCEL,
            Capability.LIVE_STATUS,
            Capability.SERVER_INFO,
            Capability.UPLOAD,
            Capability.PRINT_HISTORY,
        }
    ),
    accepted_print_formats=frozenset({PrintArtifactFormat.GCODE_TEXT}),
    support_notes=(
        "Centauri Carbon uses local SDCP; Carbon 2 uses local authenticated MQTT.",
        "Upload runs over plain HTTP, independent of the SDCP/MQTT control channel.",
        "Print history is read only while the printer is not printing.",
        "File inventory and deletion remain unavailable.",
    ),
)

# SDCP history commands, sent exactly as specified: the Carbon's daemon can
# crash on a command it does not know.
_CMD_HISTORY_IDS = 320
_CMD_HISTORY_DETAIL = 321
_CC2_METHOD_HISTORY = 1036
_HISTORY_DETAIL_BATCH = 20
_CC1_OUTCOMES = {
    1: RunOutcome.COMPLETED,
    2: RunOutcome.FAILED,  # SDCP "exceptional"
    3: RunOutcome.CANCELLED,  # stopped before the last layer
}
_CC2_OUTCOMES = {1: RunOutcome.COMPLETED, 2: RunOutcome.CANCELLED}
_ACTIVE_PRINT_STATES = frozenset({"printing", "paused"})
_BUSY_STATES = _ACTIVE_PRINT_STATES | {"busy"}


class _PrintStep(IntEnum):
    """Steps before the first layer, as Elegoo's SDK (elegoo-link) names them."""

    IDLE = 0
    HOMING = 1
    CHECKING_FILE = 10
    CHECKING_PRINTER = 11
    LEVELLING = 15
    PREHEATING = 16
    TESTING_RESONANCE = 17
    LEVELLED = 19
    PREHEATED = 20
    HOMED = 21
    RESONANCE_TESTED = 22


class _CarbonMachine(IntEnum):
    """SDCP ``CurrentStatus`` values that decide what a step belongs to."""

    IDLE = 0
    PRINTING = 1
    RECEIVING_FILE = 2


_LIVE_PERIOD_MS = 5000
_QUESTION_PERIOD_MS = 1000

_CARBON_2_PRINTING = 2
_CARBON_2_STOPPED = 2504
_STOP_REASON_WAIT_S = 2.0
_CARBON_2_CALIBRATING_PID = 6


class _FilamentStep(IntEnum):
    """What pycentauri calls a Carbon 2 that loads, swaps or unloads filament."""

    LOADING = 27
    LOADED = 28
    UNLOADING = 29


def _step_state(step: _PrintStep, machine: Collection[int], *, carbon_2: bool) -> str:
    """What a step says about the bed, read together with the machine state.

    A Carbon keeps showing the last step once it is idle, and both models run
    the same steps from their menus without a print.
    """
    printing = _CARBON_2_PRINTING if carbon_2 else _CarbonMachine.PRINTING
    if printing in machine:
        return "printing"
    if step is _PrintStep.IDLE:
        return "standby"
    if carbon_2:
        return "busy"
    if not machine:
        return "printing"
    if set(machine) <= {_CarbonMachine.IDLE, _CarbonMachine.RECEIVING_FILE}:
        return "standby"
    return "busy"


def _filament_state(machine: Collection[int], job: object) -> str:
    """What a filament operation belongs to: a print, or the printer's menu."""
    if _CARBON_2_PRINTING in machine:
        return "printing"
    return job if isinstance(job, str) and job in _ACTIVE_PRINT_STATES else "busy"


def _carbon_2_job(status: object) -> object:
    """The Carbon 2's own word for its print, as :class:`_Carbon2Printer` keeps it."""
    raw = getattr(status, "raw", None)
    cc2 = raw.get("_cc2") if isinstance(raw, Mapping) else None
    return cc2.get("print_state") if isinstance(cc2, Mapping) else None


def _print_state(status: object, *, carbon_2: bool) -> str:
    state = _coded_state(status, carbon_2=carbon_2)
    if state in ("cancelled", "standby") and _carbon_2_job(status) == "error":
        return "error"
    return state


def _coded_state(status: object, *, carbon_2: bool) -> str:
    print_state = getattr(status, "print_status", None)
    state_map = {
        5: "paused",
        6: "paused",
        7: "cancelled",
        8: "cancelled",
        9: "complete",
        12: "printing",
        13: "printing",
        14: "error",
        18: "printing",
    }
    machine = getattr(status, "current_status", None)
    if machine is None:
        machine = ()
    if carbon_2 and _CARBON_2_CALIBRATING_PID in machine:
        return "busy"
    if print_state in _PrintStep:
        return _step_state(_PrintStep(print_state), machine, carbon_2=carbon_2)
    if print_state in _FilamentStep:
        return _filament_state(machine, _carbon_2_job(status))
    return state_map.get(
        cast(int, print_state),
        "standby" if print_state is None else "unknown",
    )


def _history_instant(value: object) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not isfinite(value) or value <= 0:
        return None
    # SDCP documents seconds; a millisecond value would land millennia ahead.
    seconds = value / 1000 if value > 100_000_000_000 else value
    return datetime.fromtimestamp(seconds, tz=UTC)


def _history_run(
    *,
    run_id: object,
    name: object,
    status: object,
    begin: object,
    end: object,
    outcomes: Mapping[int, RunOutcome],
) -> ProviderRun | None:
    """One finished task, or None when it lacks an outcome, file, or start."""
    outcome = (
        outcomes.get(status)
        if isinstance(status, int) and not isinstance(status, bool)
        else None
    )
    filename = name.rsplit("/", 1)[-1].strip() if isinstance(name, str) else ""
    started_at = _history_instant(begin)
    if outcome is None or not filename or started_at is None:
        return None
    finished_at = _history_instant(end)
    if finished_at is not None and finished_at < started_at:
        finished_at = None
    return ProviderRun(
        filename=filename,
        started_at=started_at,
        outcome=outcome,
        status=str(status),
        run_id=run_id.strip() if isinstance(run_id, str) and run_id.strip() else None,
        finished_at=finished_at,
        total_duration_s=(finished_at - started_at).total_seconds()
        if finished_at is not None
        else None,
    )


async def _validated_status(read: Awaitable[object]) -> object:
    try:
        return await read
    except ValueError, TypeError, OverflowError:
        raise ElegooCentauriError(
            "Invalid Centauri status", code="provider_invalid_response"
        ) from None


def _reported_progress(
    status: object, raw: Mapping[str, Any], connection: _CentauriConnection | None
) -> float | None:
    info = raw.get("PrintInfo")
    value = (
        info.get("Progress")
        if isinstance(info, Mapping)
        else getattr(status, "progress", None)
    )
    cc2 = raw.get("_cc2")
    if isinstance(cc2, Mapping) and "reported_progress" in cc2:
        return progress_fraction(cc2["reported_progress"])
    progress = progress_fraction(value)
    if "_cc2" in raw and value == 0:
        result = getattr(connection, "_last_full_result", None)
        if isinstance(result, Mapping):
            machine = result.get("machine_status")
            if (
                getattr(connection, "_latest_status", None) is not status
                or not isinstance(machine, Mapping)
                or telemetry_number(machine.get("progress")) != 0
            ):
                return None
    return progress


def _part_cooling(raw: Mapping[str, Any]) -> float | None:
    if "_cc2" in raw:
        cc2 = raw["_cc2"]
        value = cc2.get("model_fan_pwm") if isinstance(cc2, Mapping) else None
        scale = 255
    else:
        fans = raw.get("CurrentFanSpeed")
        if not isinstance(fans, Mapping):
            return None
        value = fans.get("ModelFan", fans.get("ModeFan"))
        scale = 100
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value / scale if 0 <= value <= scale else None


def _carbon_speed(raw: Mapping[str, Any]) -> float | None:
    info = raw.get("PrintInfo")
    if "_cc2" in raw or not isinstance(info, Mapping):
        return None
    value = info.get("PrintSpeedPct")
    if isinstance(value, (int, float)) and value in (50, 100, 130, 160):
        return value / 100
    return None


def _carbon_remaining_minutes(info: Mapping[str, Any]) -> int | None:
    elapsed = telemetry_number(info.get("CurrentTicks"))
    total = telemetry_number(info.get("TotalTicks"))
    if (
        elapsed is None
        or total is None
        or not 0 <= elapsed <= total < 2**31
        or total == 0
    ):
        return None
    return remaining_minutes(total - elapsed)


def _elapsed(state: str, print_info: object) -> float | None:
    """The elapsed time of the print, which a Carbon at rest resets to zero."""
    ticks: float | None = getattr(print_info, "current_ticks", None)
    return ticks if ticks or state in _ACTIVE_PRINT_STATES else None


def _reported_layer(value: object) -> int | None:
    layer = telemetry_counter(value)
    return layer if layer is not None and layer > 0 else None


def _live_print_stats(state: str, raw: Mapping[str, Any]) -> dict[str, int | None]:
    minutes = current = total = None
    info = raw.get("PrintInfo")
    if state in _ACTIVE_PRINT_STATES and isinstance(info, Mapping):
        current = _reported_layer(info.get("CurrentLayer"))
        if "_cc2" in raw:
            cc2 = raw["_cc2"]
            if isinstance(cc2, Mapping):
                minutes = remaining_minutes(cc2.get("remaining_time_sec"))
        else:
            minutes = _carbon_remaining_minutes(info)
            total = _reported_layer(info.get("TotalLayer"))
            if current is not None and total is not None and current > total:
                current = total = None
    return {
        "remaining_minutes": minutes,
        "external_current_layer": current,
        "external_total_layers": total,
    }


def _sdcp_data(message: object) -> Mapping[str, Any]:
    inner = getattr(message, "inner", None)
    data = inner.get("Data") if isinstance(inner, Mapping) else None
    return data if isinstance(data, Mapping) else {}


def _cc2_refusal(error: Exception) -> int | None:
    """The error code the Carbon 2 answered the request itself with, if it did.

    pycentauri exposes a rejected start or control through the error text.
    Unrecognized replies leave the outcome uncertain.
    """
    answer = isinstance(error, PrinterError) and re.fullmatch(
        r"CC2 method [0-9]+ returned error_code=([1-9][0-9]*)", str(error)
    )
    return int(answer[1]) if answer else None


def _ack(reply: object) -> int | None:
    ack = _sdcp_data(reply).get("Ack")
    return ack if type(ack) is int else None


def _carbon_2_run_changed(previous: Mapping[str, Any], incoming: object) -> bool:
    if not isinstance(incoming, Mapping):
        return False
    if any(
        key in incoming and incoming[key] != previous.get(key)
        for key in ("uuid", "filename")
    ):
        return True
    before = telemetry_number(previous.get("print_duration"))
    after = telemetry_number(incoming.get("print_duration"))
    return before is not None and after is not None and 0 <= after < before


def _registration_refusal(payload: str | bytes) -> str | None:
    try:
        reply = json.loads(payload)
    except ValueError:
        return None
    error = reply.get("error") if isinstance(reply, Mapping) else None
    return error if isinstance(error, str) and error not in ("", "ok") else None


def _stops_without_reason(
    current: Mapping[str, Any] | None, delta: Mapping[str, Any]
) -> bool:
    """Whether a print reached the step of a cancel and of a failure, still unnamed."""
    machine = delta.get("machine_status")
    job = delta.get("print_status")
    before = current.get("print_status") if current is not None else None
    return (
        isinstance(machine, Mapping)
        and machine.get("sub_status") == _CARBON_2_STOPPED
        and (job is None or (isinstance(job, Mapping) and "state" not in job))
        and isinstance(before, Mapping)
        and before.get("state") in _ACTIVE_PRINT_STATES
    )


class _Carbon2Printer(CC2Printer):
    registration_refusal: str | None = None
    pushed_canvas: object = None
    _unexplained: tuple[dict[str, Any], ...] = ()
    _admitted = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._heard = Heard()
        self._answers = 0
        self._silent_after: int | None = None

    @property
    def usable(self) -> bool:
        """Whether the printer serves this client now.

        The MQTT client reconnects by itself, and each time the printer has to
        accept it again. A printer that forgot this client answers nothing, and
        yet what it tells the others is heard here.
        """
        return (
            not self._closed
            and self._admitted
            and self._heard.recently
            and self._silent_after != self._answers
        )

    def borrowed(self, *, enable_control: bool) -> _BorrowedCarbon2:
        return _BorrowedCarbon2(self, enable_control=enable_control)

    def _on_connect(self, *args: Any, **kwargs: Any) -> None:
        self._admitted = False
        super()._on_connect(*args, **kwargs)

    def _on_disconnect(self, *args: Any, **kwargs: Any) -> None:
        self._admitted = False
        super()._on_disconnect(*args, **kwargs)

    def _on_message(self, client: Any, userdata: Any, msg: Any) -> None:
        """Keep why the printer refused this client; pycentauri takes any reply as yes."""
        own = f"elegoo/{self._serial_number}/{self._request_id_prefix}"
        if msg.topic == f"{own}/register_response":
            self.registration_refusal = _registration_refusal(msg.payload)
            self._admitted = self.registration_refusal is None
        super()._on_message(client, userdata, msg)

    def _resolve_request(self, req_id: int, result: dict[str, Any]) -> None:
        self._heard.now()
        self._answers += 1
        super()._resolve_request(req_id, result)

    def _fill_total_layer(self, payload: dict[str, Any]) -> None:
        """Preserve native measurements on this frame and skip the file-list lookup."""
        result = self._last_full_result
        if result is None:
            return
        fans = result.get("fans")
        model = fans.get("fan") if isinstance(fans, Mapping) else None
        machine = result.get("machine_status")
        payload["_cc2"]["model_fan_pwm"] = (
            model.get("speed") if isinstance(model, Mapping) else None
        )
        payload["_cc2"]["reported_progress"] = (
            machine.get("progress") if isinstance(machine, Mapping) else None
        )
        job = result.get("print_status")
        payload["_cc2"]["print_state"] = (
            job.get("state") if isinstance(job, Mapping) else None
        )

    def _apply_push(self, result: dict[str, Any]) -> None:
        """Hold a stop until the printer says why, or for a moment if it never does."""
        self._heard.now()
        job = result.get("print_status")
        if self._unexplained and isinstance(job, Mapping) and "state" in job:
            self._release_stop({"state": job["state"]})
        elif self._unexplained:
            self._unexplained += (result,)
            return
        elif _stops_without_reason(self._last_full_result, result):
            self._unexplained = (result,)
            asyncio.get_running_loop().call_later(
                _STOP_REASON_WAIT_S, self._release_stop
            )
            return
        self._merge_push(result)

    def _release_stop(self, reason: Mapping[str, object] | None = None) -> None:
        held, self._unexplained = self._unexplained, ()
        if held:
            first, *rest = held
            job = {**first.get("print_status", {}), **(reason or {})}
            self._merge_push({**first, "print_status": job})
            for delta in rest:
                self._merge_push(delta)

    def _merge_push(self, result: dict[str, Any]) -> None:
        """Expire the previous job's readings before pycentauri merges the delta."""
        self.pushed_canvas = result.get("canvas_info", self.pushed_canvas)
        if self._last_full_result is not None and self._latest_status is not None:
            previous = self._last_full_result.get("print_status")
            active = (
                _print_state(self._latest_status, carbon_2=True) in _ACTIVE_PRINT_STATES
            )
            changed = isinstance(previous, dict) and _carbon_2_run_changed(
                previous, result.get("print_status")
            )
            if not active or changed:
                machine = self._last_full_result.get("machine_status")
                if isinstance(machine, dict):
                    machine.pop("progress", None)
                if isinstance(previous, dict):
                    for key in (
                        "remaining_time_sec",
                        "current_layer",
                        "print_duration",
                    ):
                        previous.pop(key, None)
        super()._apply_push(result)


class _BorrowedCarbon2(_Carbon2Printer):
    """The questions and commands of a client that has no connection of its own.

    A question given up without an answer counts against the connection, unless it was
    given up too soon to tell. An answer about the status stays here. Merged into what the lender follows, it
    could show a print as over before the push that says why it ended.
    """

    def __init__(self, lender: _Carbon2Printer, *, enable_control: bool) -> None:
        super().__init__(
            lender.host,
            enable_control=enable_control,
            serial_number=lender._serial_number,
            mainboard_id=lender.mainboard_id,
        )
        self._lender = lender

    async def _cc2_request(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        before, asked = self._lender._answers, time.monotonic()
        try:
            return await self._lender._cc2_request(*args, **kwargs)
        except RequestTimeoutError:
            self._lender._silent_after = before
            raise
        except asyncio.CancelledError:
            if time.monotonic() - asked >= _CARBON_2_STATUS_S:
                self._lender._silent_after = before
            raise


class _CentauriConnection(Protocol):
    async def wait_for_mainboard(self) -> str: ...

    async def status(self) -> object: ...

    def watch(self) -> AsyncIterator[object]: ...

    async def upload_file(
        self, local_path: str | Path, *, remote_name: str | None = None
    ) -> str: ...

    async def start_print(self, filename: str, **kwargs: Any) -> Any: ...

    async def pause(self) -> Any: ...

    async def resume(self) -> Any: ...

    async def stop(self) -> Any: ...

    async def close(self) -> None: ...


Connector = Callable[[bool], Awaitable[_CentauriConnection]]
AsyncAction = Callable[..., Awaitable[Any]]


@contextmanager
def _transport_errors() -> Generator[None]:
    try:
        yield
    except (PrinterError, *_CONNECTION_LOST) as exc:
        raise ElegooCentauriError(str(exc)) from exc


async def _call_supported_kwargs(action: AsyncAction, *args: Any, **kwargs: Any) -> Any:
    """Call across the supported pycentauri range without guessing its version."""

    try:
        parameters = inspect.signature(action).parameters.values()
    except TypeError, ValueError:
        return await action(*args, **kwargs)
    if not any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters
    ):
        accepted = {parameter.name for parameter in parameters}
        kwargs = {key: value for key, value in kwargs.items() if key in accepted}
    return await action(*args, **kwargs)


async def _carbon_2_answer(
    connection: _CentauriConnection, command: Awaitable[Any]
) -> Any:
    """Wait for the answer to a command for as long as the printer acts on it.

    A Carbon 2 answers when it has moved and heated, which takes over a minute, and
    pycentauri waits 90 seconds for that. The status names the step meanwhile. A
    printer at rest, or one that does not answer for its status either, has no
    answer left to give.
    """
    answer = asyncio.ensure_future(command)
    try:
        await asyncio.wait({answer}, timeout=_CARBON_2_ANSWER_S)
        acting = True
        while acting and not answer.done():
            acting = await _is_acting(connection)
            await asyncio.wait({answer}, timeout=_CARBON_2_LATE_ANSWER_S)
        if not answer.done():
            raise TimeoutError
        return await answer
    finally:
        answer.cancel()


async def _is_acting(connection: _CentauriConnection) -> bool:
    try:
        async with asyncio.timeout(_CARBON_2_STATUS_S):
            status = await _validated_status(connection.status())
    except (ElegooCentauriError, PrinterError, *_CONNECTION_LOST):
        return False
    return getattr(status, "print_status", None) not in _AT_REST


class ElegooCentauriClient:
    """Client for both Centauri generations using pycentauri as transport."""

    capabilities = ELEGOO_CENTAURI_CAPABILITIES

    def __init__(
        self,
        config: ElegooCentauriConfig,
        *,
        connector: Connector | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.config = config
        self.host = config.host
        self.model = config.model
        self.access_code = config.access_code
        self.mainboard_id = config.mainboard_id
        self._connector = connector or self._connect
        self._live_connector = connector or self._connect_live
        self._logger = logger or logging.getLogger(__name__)
        self._shared = SharedConnection()

    def share(self, connection: SharedConnection) -> None:
        """Lend or borrow the live connection together with other clients of this printer."""
        self._shared = connection

    async def _connect_live(self, enable_control: bool) -> _CentauriConnection:
        """A connection kept open to follow the printer."""
        return await self._connect(enable_control, push_period_ms=_LIVE_PERIOD_MS)

    async def _connect(
        self, enable_control: bool, *, push_period_ms: int = _QUESTION_PERIOD_MS
    ) -> _CentauriConnection:
        """A connection for one question or command.

        pycentauri waits one push period and a second for the first push, and only
        then requests the status. A Carbon can take the whole period, or never
        push, and at the usual five seconds the start stops waiting before that.
        """
        try:
            if self.model == "elegoo_centauri_carbon_2":
                if not self.access_code:
                    raise ElegooCentauriError(
                        "elegoo_centauri_access_code_required",
                        code="provider_credentials_missing",
                    )
                connect = cast(AsyncAction, _Carbon2Printer.connect)
                connection = await _call_supported_kwargs(
                    connect,
                    await dial_host_async(self.host),
                    enable_control=enable_control,
                    access_code=self.access_code,
                    mainboard_id=self.mainboard_id,
                )
                await self._require_registration(connection)
                return cast(_CentauriConnection, connection)
            connect = cast(AsyncAction, CarbonPrinter.connect)
            return cast(
                _CentauriConnection,
                await _call_supported_kwargs(
                    connect,
                    await dial_host_async(self.host),
                    enable_control=enable_control,
                    mainboard_id=self.mainboard_id,
                    push_period_ms=push_period_ms,
                ),
            )
        except ElegooCentauriError:
            raise
        except PrinterError as exc:
            detail = str(exc)
            code = (
                "provider_authentication_failed"
                if "access" in detail.lower() or "auth" in detail.lower()
                else "provider_transport_error"
            )
            raise ElegooCentauriError(detail, code=code) from exc
        except _CONNECTION_LOST as exc:
            raise ElegooCentauriError(str(exc)) from exc

    async def _require_registration(self, connection: object) -> None:
        """Say so when the printer takes no more clients, instead of timing out.

        An unregistered client gets no answer, and an unanswered start would
        hold the printer as if a print might have begun.
        """
        if (
            isinstance(connection, _Carbon2Printer)
            and connection.registration_refusal is not None
        ):
            await self._close_quietly(cast(_CentauriConnection, connection))
            raise ElegooCentauriError(
                f"The printer refused the connection: {connection.registration_refusal}"
            )

    async def _close_quietly(self, connection: _CentauriConnection) -> None:
        try:
            await connection.close()
        except Exception as exc:
            self._logger.debug("centauri connection close failed: %s", exc)

    async def _with_connection(
        self,
        enable_control: bool,
        action: Callable[[_CentauriConnection], Awaitable[Any]],
    ) -> Any:
        connection = await self._connector(enable_control)
        try:
            with _transport_errors():
                return await action(connection)
        finally:
            await self._close_quietly(connection)

    async def _question(
        self, action: Callable[[_CentauriConnection], Awaitable[Any]]
    ) -> Any:
        """Ask over the live connection, or over a new one while there is none."""
        try:
            with _transport_errors():
                return await self._shared.use(False, action)
        except NotLent:
            return await self._with_connection(False, action)

    async def _control(
        self, action: Callable[[_CentauriConnection], Awaitable[Any]]
    ) -> dict[str, Any]:
        """Send one command, over the live connection while there is one.

        It is sent once. Only :class:`NotLent` proves that nothing left, so nothing
        else is tried again over a new connection. A Carbon 2 that names an error
        refused the command. Any other failure once it is on its way leaves the
        outcome open, and so does a reply of the Carbon whose ``Ack`` is not the 0
        that means success.
        """
        carbon_2 = self.model == "elegoo_centauri_carbon_2"

        async def send(connection: _CentauriConnection) -> None:
            await connection.wait_for_mainboard()
            command = action(connection)
            try:
                reply = await (
                    _carbon_2_answer(connection, command) if carbon_2 else command
                )
            except Exception as exc:
                if _cc2_refusal(exc) is not None:
                    raise
                raise _CommandUnconfirmed() from exc
            if not carbon_2 and _ack(reply) != 0:
                raise _CommandUnconfirmed()

        try:
            with _transport_errors():
                await self._shared.use(True, send)
        except NotLent:
            await self._with_connection(True, send)
        return {"ok": True}

    async def info(self) -> dict[str, Any]:
        return {
            "result": {
                "provider": "elegoo_centauri",
                "model": self.model,
                "host": self.host,
            }
        }

    async def server_info(self) -> dict[str, Any]:
        return await self.info()

    async def server_config(self) -> dict[str, Any]:
        self._unsupported()

    async def printer_config(self) -> dict[str, Any]:
        self._unsupported()

    async def query_status(self) -> dict[str, Any]:
        async def read(connection: _CentauriConnection) -> dict[str, Any]:
            status = await _validated_status(connection.status())
            return self.normalize_status(status, connection=connection)

        return {"result": {"status": await self._question(read)}}

    async def query_snapshot(self) -> PrinterSnapshot:
        return PrinterSnapshot.from_legacy_payload(await self.query_status())

    @staticmethod
    def normalize_status(
        status: object, *, connection: _CentauriConnection | None = None
    ) -> dict[str, Any]:
        raw = getattr(status, "raw", {})
        raw_mapping = raw if isinstance(raw, Mapping) else {}
        state = _print_state(status, carbon_2="_cc2" in raw_mapping)
        progress = _reported_progress(status, raw_mapping, connection)
        print_info = getattr(status, "print_info", None)
        task_id = getattr(print_info, "task_id", None) if print_info else None
        faults = faults_of(state, raw_mapping)
        message = (
            raw_mapping.get("Message")
            or raw_mapping.get("Error")
            or faults.stop_code(state)
            or ""
        )
        return {
            "print_stats": {
                "state": state,
                "stage": stage_of(state, raw_mapping),
                **_live_print_stats(state, raw_mapping),
                "filename": getattr(status, "filename", None),
                "message": str(message),
                "print_duration": _elapsed(state, print_info),
                # The Carbon's TaskId and the Carbon 2's uuid name one run and
                # are the IDs its history reports.
                "run_id": task_id.strip()
                if isinstance(task_id, str) and task_id.strip()
                else None,
            },
            "virtual_sdcard": {"progress": progress},
            "fan": {"speed": _part_cooling(raw_mapping)},
            "gcode_move": {"speed_factor": _carbon_speed(raw_mapping)},
            "heater_bed": {
                "temperature": getattr(status, "temp_bed", None),
                "target": getattr(status, "temp_bed_target", None),
            },
            "extruder": {
                "temperature": getattr(status, "temp_nozzle", None),
                "target": getattr(status, "temp_nozzle_target", None),
            },
            CHAMBER_SENSOR: {"temperature": getattr(status, "temp_chamber", None)},
            "faults": faults.section(),
        }

    async def list_files(self) -> list[Mapping[str, Any]]:
        self._unsupported()

    async def print_history(self, *, since: datetime | None, limit: int) -> HistoryPage:
        """Finished tasks the printer keeps, oldest first.

        Read only while the printer is idle: these commands are untested on
        every stock firmware, and a daemon crash must not cost a print.
        """
        if limit <= 0:
            raise ValueError("history limit must be positive")

        async def read(connection: _CentauriConnection) -> list[ProviderRun]:
            state = self.normalize_status(await connection.status())["print_stats"][
                "state"
            ]
            if state in _BUSY_STATES:
                raise ElegooCentauriError(
                    "Centauri history is read only while the printer is idle",
                    code="provider_busy",
                )
            if self.model == "elegoo_centauri_carbon_2":
                return await self._cc2_history(connection)
            return await self._cc1_history(connection)

        runs = await self._question(read)
        runs = sorted(
            (run for run in runs if since is None or run.started_at > since),
            key=lambda run: run.started_at,
        )
        return HistoryPage(runs=tuple(runs[:limit]), complete=len(runs) <= limit)

    async def _cc1_history(self, connection: Any) -> list[ProviderRun]:
        mainboard = await connection.wait_for_mainboard()
        ids_reply = await connection._request(_CMD_HISTORY_IDS, {}, mainboard)
        ids = _sdcp_data(ids_reply).get("HistoryData")
        task_ids: Sequence[object] = ids if isinstance(ids, list) else []
        task_ids = [task for task in task_ids if isinstance(task, str) and task]
        runs: list[ProviderRun] = []
        for offset in range(0, len(task_ids), _HISTORY_DETAIL_BATCH):
            batch = list(task_ids[offset : offset + _HISTORY_DETAIL_BATCH])
            reply = await connection._request(
                _CMD_HISTORY_DETAIL, {"Id": batch}, mainboard
            )
            details = _sdcp_data(reply).get("HistoryDetailList")
            for detail in details if isinstance(details, list) else []:
                if not isinstance(detail, Mapping):
                    continue
                run = _history_run(
                    run_id=detail.get("TaskId"),
                    name=detail.get("TaskName"),
                    status=detail.get("TaskStatus"),
                    begin=detail.get("BeginTime"),
                    end=detail.get("EndTime"),
                    outcomes=_CC1_OUTCOMES,
                )
                if run is not None:
                    runs.append(run)
        return runs

    async def _cc2_history(self, connection: Any) -> list[ProviderRun]:
        result = await connection._cc2_request(_CC2_METHOD_HISTORY, {})
        tasks = result.get("history_task_list") if isinstance(result, Mapping) else None
        runs: list[ProviderRun] = []
        for task in tasks if isinstance(tasks, list) else []:
            if not isinstance(task, Mapping):
                continue
            run = _history_run(
                run_id=task.get("task_id"),
                name=task.get("task_name"),
                status=task.get("task_status"),
                begin=task.get("begin_time"),
                end=task.get("end_time"),
                outcomes=_CC2_OUTCOMES,
            )
            if run is not None:
                runs.append(run)
        return runs

    async def upload(self, local_path: Path, remote_filename: str) -> dict[str, Any]:
        remote_name = await self._with_connection(
            True,
            lambda connection: connection.upload_file(
                local_path, remote_name=remote_filename
            ),
        )
        return {"result": remote_name}

    async def delete_file(self, remote_filename: str) -> dict[str, Any]:
        del remote_filename
        self._unsupported()

    async def start(self, remote_filename: str) -> dict[str, Any]:
        """Start an uploaded file, giving the printer time to find it.

        Only "file not found" is asked again, since it proves that nothing began.
        """
        for _ in range(_FILE_VISIBLE_RETRIES):
            try:
                return await self._start_once(remote_filename)
            except _FileNotVisible:
                await asyncio.sleep(_FILE_VISIBLE_WAIT_S)
                await self._require_still_free()
        return await self._start_once(remote_filename)

    async def _require_still_free(self) -> None:
        """Refuse a repeated start once somebody else has used the printer."""
        try:
            state = (await self.query_snapshot()).state
        except ElegooCentauriError as exc:
            raise ElegooCentauriError(
                StartRefusal.NO_ANSWER, code=StartRefusal.NO_ANSWER
            ) from exc
        if state in _BUSY_STATES:
            raise ElegooCentauriError(StartRefusal.BUSY, code=StartRefusal.BUSY)
        if state == "unknown":
            raise ElegooCentauriError(
                StartRefusal.NOT_READY, code=StartRefusal.NOT_READY
            )

    async def _start_once(self, remote_filename: str) -> dict[str, Any]:
        carbon_2 = self.model == "elegoo_centauri_carbon_2"

        async def start_print(connection: _CentauriConnection) -> None:
            if not carbon_2:
                await connection.wait_for_mainboard()
            action = cast(AsyncAction, connection.start_print)
            try:
                reply = await _call_supported_kwargs(
                    action,
                    remote_filename,
                    storage="local",
                    auto_leveling=True,
                    timelapse=False,
                )
            except Exception as exc:
                refusal = _cc2_refusal(exc) if carbon_2 else None
                if refusal == _CARBON_2_FILE_NOT_FOUND:
                    raise _FileNotVisible() from exc
                if refusal is not None:
                    raise
                raise _StartOutcomeUnknown() from exc
            ack = _ack(reply)
            if not carbon_2 and ack == _CARBON_FILE_NOT_FOUND:
                raise _FileNotVisible()
            if ack != 0:
                raise _StartOutcomeUnknown()

        await self._with_connection(True, start_print)
        return {"ok": True}

    async def pause(self) -> dict[str, Any]:
        return await self._control(lambda connection: connection.pause())

    async def resume(self) -> dict[str, Any]:
        return await self._control(lambda connection: connection.resume())

    async def cancel(self) -> dict[str, Any]:
        return await self._control(lambda connection: connection.stop())

    async def run_gcode(self, script: str) -> dict[str, Any]:
        del script
        self._unsupported()

    async def emergency_stop(self) -> dict[str, Any]:
        self._unsupported()

    @staticmethod
    def _unsupported() -> Never:
        raise ElegooCentauriError(
            "operation_not_supported_for_provider",
            code="operation_not_supported_for_provider",
        )

    async def subscribe_status(
        self,
        on_status: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        """Follow the printer over one connection, lent to the other clients of it."""
        connection = await self._live_connector(False)
        lending = (
            self._shared.lend(connection)
            if isinstance(connection, (CarbonPrinter, _Carbon2Printer))
            else nullcontext()
        )
        canvas = CanvasWatch(
            connection,
            asyncio.get_running_loop().time,
            carbon_2=isinstance(connection, _Carbon2Printer),
        )
        question: asyncio.Task[None] | None = None
        try:
            with _transport_errors(), lending:
                updates = aiter(connection.watch())
                while stop_event is None or not stop_event.is_set():
                    try:
                        async with asyncio.timeout(_STATUS_UPDATE_TIMEOUT):
                            status = await _validated_status(anext(updates))
                    except StopAsyncIteration:
                        return
                    except TimeoutError as exc:
                        # The CC2 watch can keep retrying internally after the broker drops.
                        raise ElegooCentauriError(
                            "Centauri status stream timed out"
                        ) from exc
                    await on_status(
                        self.normalize_status(status, connection=connection)
                        | canvas.status(status)
                    )
                    if question is None or question.done():
                        if question is not None:
                            question.result()
                        question = asyncio.create_task(canvas.ask())
        finally:
            if question is not None:
                question.cancel()
                await asyncio.gather(question, return_exceptions=True)
            await self._close_quietly(connection)

    async def subscribe_snapshots(
        self,
        on_snapshot: SnapshotCallback,
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        async def convert(status: dict[str, Any]) -> None:
            await on_snapshot(PrinterSnapshot.from_legacy_payload(status))

        await self.subscribe_status(convert, stop_event=stop_event)


class ElegooCentauriFactory:
    provider_id = ProviderId.ELEGOO_CENTAURI
    capabilities = ELEGOO_CENTAURI_CAPABILITIES

    def __init__(
        self,
        *,
        connector: Connector | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self._connector = connector
        self._logger = logger

    def build(self, config: PrinterConfig) -> PrinterClient:
        if not isinstance(config, ElegooCentauriConfig):
            raise ProviderError(
                "provider_config_mismatch", code="provider_config_mismatch"
            )
        return ElegooCentauriClient(
            config, connector=self._connector, logger=self._logger
        )
