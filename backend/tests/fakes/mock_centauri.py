"""Centauri protocol fakes.

CC1 uses real SDCP v3 frames over loopback WebSocket, exercising pycentauri's
transport, parsing, command envelopes, and status normalization. CC2 runs
pycentauri's request, reply and timeout code over ``SimulatedCC2Broker``, a
stand-in for the paho client: its connect needs an MQTT registration plus an HTTP
serial-number bootstrap. ``FakeCentauriConnection`` replaces the whole connection.

``start_faults`` decides what happens to the first start commands, one fault each,
so a test can retry against a printer that answers normally afterwards.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from enum import Enum, auto
from types import SimpleNamespace
from typing import Any, Callable

from pycentauri import sdcp
from pycentauri.cc2 import CC2Printer
from pycentauri.client import Printer
from pycentauri.models import PrintStatus, Status
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

from app.modules.printing.elegoo_centauri import ElegooCentauriError

from .print_sim import PrintSim

# PrintSim.state -> SDCP PrintInfo.Status code (see pycentauri.models.PrintStatus).
_STATE_CODES = {
    "standby": int(PrintStatus.IDLE),
    "printing": int(PrintStatus.PRINTING),
    "paused": int(PrintStatus.PAUSED),
    "complete": int(PrintStatus.COMPLETED),
    "cancelled": int(PrintStatus.STOPPED),
    "error": int(PrintStatus.ERROR),
}

# How often watch() pushes a status tick.
PUSH_INTERVAL_S = 0.2
MAINBOARD_ID = "MOCK-CENTAURI-MAINBOARD"


class StartFault(Enum):
    """What the printer does with one start command."""

    CLOSE = auto()
    SILENCE = auto()
    REFUSE = auto()
    FILE_NOT_FOUND = auto()


def _fault_of_next(
    faults: Sequence[StartFault], starts: Sequence[str]
) -> StartFault | None:
    return faults[len(starts)] if len(starts) < len(faults) else None


class FirstPush(Enum):
    """When a Carbon sends status by itself after a subscription."""

    AT_ONCE = auto()
    AFTER_A_FULL_PERIOD = auto()
    NEVER = auto()


_FULL_PUSH_PERIOD_S = 5.0


def _status_payload(sim: PrintSim) -> dict[str, Any]:
    sim.progress()
    active = sim.is_active()
    return {
        "TempOfNozzle": 210.0 if active else 25.0,
        "TempTargetNozzle": 210.0 if active else 0.0,
        "TempOfHotbed": 60.0 if active else 25.0,
        "TempTargetHotbed": 60.0 if active else 0.0,
        "TempOfBox": 32.0 if active else 22.0,
        "CurrentFanSpeed": {"ModelFan": 58 if active else 0, "BoxFan": 68},
        "PrintInfo": {
            "Status": _STATE_CODES.get(sim.state, int(PrintStatus.ERROR)),
            "Filename": sim.filename,
            "Progress": round(sim.progress() * 100),
            "CurrentTicks": sim.elapsed(),
        },
        "Message": sim.message,
    }


@dataclass
class RunningCentauriServer:
    port: int
    starts: list[str]
    _stop: threading.Event
    _thread: threading.Thread

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)


def start_cc1_server(
    sim: PrintSim,
    *,
    start_faults: Sequence[StartFault] = (),
    after_answer: list[Callable[[], None]] | None = None,
    first_push: FirstPush = FirstPush.AT_ONCE,
    print_counters: dict[str, int] | None = None,
) -> RunningCentauriServer:
    """Run SDCP v3 over a real loopback WebSocket for CC1 tests.

    Status goes out as the firmware sends it: on request (Cmd 0), and pushed
    after a subscription (Cmd 512). ``first_push`` is how a real Carbon can be
    late or, as pycentauri saw on V0.3.0-o, never push at all.
    Each ``after_answer`` step runs once, just before the next status is sent.
    """
    steps = [] if after_answer is None else after_answer
    starts: list[str] = []
    ready = threading.Event()
    stop = threading.Event()
    bound_port: list[int] = []
    startup_error: list[BaseException] = []

    async def send_status(ws) -> None:  # noqa: ANN001
        while steps:
            steps.pop()()
        status = {"MainboardID": MAINBOARD_ID, **_status_payload(sim)}
        if print_counters is not None:
            status["PrintInfo"].update(print_counters)
        topic = f"sdcp/status/{MAINBOARD_ID}"
        await ws.send(json.dumps({"Id": MAINBOARD_ID, "Topic": topic, "Data": status}))

    async def push(ws, period: float) -> None:  # noqa: ANN001
        if first_push is FirstPush.AFTER_A_FULL_PERIOD:
            await asyncio.sleep(_FULL_PUSH_PERIOD_S)
        while True:
            await send_status(ws)
            await asyncio.sleep(period)

    async def handler(ws) -> None:  # noqa: ANN001
        pushing: list[asyncio.Task[None]] = []
        try:
            await answer(ws, pushing)
        finally:
            for task in pushing:
                task.cancel()
            await asyncio.gather(*pushing, return_exceptions=True)

    async def answer(ws, pushing) -> None:  # noqa: ANN001
        await ws.send(
            json.dumps(
                {
                    "Id": MAINBOARD_ID,
                    "Topic": f"sdcp/attributes/{MAINBOARD_ID}",
                    "Data": {
                        "MainboardID": MAINBOARD_ID,
                        "Attributes": {"MainboardID": MAINBOARD_ID},
                    },
                }
            )
        )
        async for raw in ws:
            message = json.loads(raw)
            data = message.get("Data", {})
            cmd = int(data.get("Cmd", -1))
            command_data = data.get("Data", {})
            ack = 0
            if cmd == int(sdcp.Cmd.START_PRINT):
                fault = _fault_of_next(start_faults, starts)
                sim.progress()
                starts.append(sim.state)
                if fault is StartFault.REFUSE:
                    ack = 1
                elif fault is StartFault.FILE_NOT_FOUND:
                    ack = 2
                else:
                    sim.start(command_data["Filename"])
                if fault is StartFault.CLOSE:
                    await ws.close()
                    return
                if fault is StartFault.SILENCE:
                    continue
            elif cmd == int(sdcp.Cmd.PAUSE_PRINT):
                sim.pause()
            elif cmd == int(sdcp.Cmd.RESUME_PRINT):
                sim.resume()
            elif cmd == int(sdcp.Cmd.STOP_PRINT):
                sim.cancel()
            await ws.send(
                json.dumps(
                    {
                        "Id": MAINBOARD_ID,
                        "Topic": f"sdcp/response/{MAINBOARD_ID}",
                        "Data": {
                            "Cmd": cmd,
                            "RequestID": data.get("RequestID"),
                            "MainboardID": MAINBOARD_ID,
                            "Data": {"Ack": ack},
                        },
                    }
                )
            )
            if cmd == int(sdcp.Cmd.GET_PRINTER_STATUS):
                await send_status(ws)
            if cmd == int(sdcp.Cmd.SUBSCRIBE) and first_push is not FirstPush.NEVER:
                period = command_data["TimePeriod"] / 1000
                pushing.append(asyncio.create_task(push(ws, period)))

    async def run() -> None:
        try:
            async with serve(handler, "127.0.0.1", 0, compression=None) as server:
                sockets = server.sockets
                if not sockets:
                    raise RuntimeError("mock Centauri WebSocket has no bound socket")
                bound_port.append(int(sockets[0].getsockname()[1]))
                ready.set()
                while not stop.is_set():
                    await asyncio.sleep(0.05)
        except BaseException as exc:
            startup_error.append(exc)
            ready.set()

    thread = threading.Thread(target=lambda: asyncio.run(run()), daemon=True)
    thread.start()
    if not ready.wait(10):
        stop.set()
        raise RuntimeError("mock Centauri WebSocket failed to start")
    if startup_error:
        raise RuntimeError(
            "mock Centauri WebSocket failed to start"
        ) from startup_error[0]
    return RunningCentauriServer(
        port=bound_port[0], starts=starts, _stop=stop, _thread=thread
    )


def cc1_connector(port: int) -> Callable[[bool], Any]:
    """Connect the real pycentauri client to a dynamically allocated fake port."""

    async def connector(enable_control: bool) -> Printer:
        printer = Printer("127.0.0.1", enable_control=enable_control)
        printer._ws = await connect(  # type: ignore[attr-defined]
            f"ws://127.0.0.1:{port}/websocket", max_size=None
        )
        printer._reader = asyncio.create_task(  # type: ignore[attr-defined]
            printer._read_loop(),  # type: ignore[attr-defined]
            name=f"pycentauri-reader-127.0.0.1:{port}",
        )
        return printer

    return connector


_CC2_STATUS = {
    "standby": (1, 0),
    "printing": (2, 0),
    "paused": (2, 2502),
    "complete": (2, 2077),
    "cancelled": (2, 2504),
    "error": (6, 0),
}


class SimulatedCC2Broker:
    """The printer behind the broker: takes each publish and answers its topic."""

    def __init__(
        self,
        sim: PrintSim,
        *,
        start_faults: Sequence[StartFault] = (),
    ) -> None:
        self.sim = sim
        self.start_faults = start_faults
        self.starts: list[str] = []

    async def connect(self, host: str, *, enable_control: bool = False) -> CC2Printer:
        """A registered pycentauri client whose MQTT transport is this broker."""
        printer = CC2Printer(
            host,
            enable_control=enable_control,
            access_code="mock",
            serial_number=MAINBOARD_ID,
            mainboard_id=MAINBOARD_ID,
        )
        printer._loop = asyncio.get_running_loop()
        printer._mqtt = _CC2Session(self, printer)
        return printer

    def handle(self, method: int, params: dict[str, Any]) -> dict[str, Any] | None:
        """The result of one request, or None when no reply is sent."""
        self.sim.progress()
        if method == 1002:
            status, sub_status = _CC2_STATUS[self.sim.state]
            return {
                "error_code": 0,
                "machine_status": {
                    "status": status,
                    "sub_status": sub_status,
                    "progress": round(self.sim.progress() * 100),
                },
                "print_status": {"filename": self.sim.filename},
            }
        if method == 1020:
            fault = _fault_of_next(self.start_faults, self.starts)
            self.starts.append(self.sim.state)
            if fault is StartFault.REFUSE:
                return {"error_code": 1010}
            if fault is StartFault.FILE_NOT_FOUND:
                return {"error_code": 1021}
            self.sim.start(params["filename"])
            if fault is not None:
                return None
        return {"error_code": 0}


class _CC2Session:
    """The part of ``paho.mqtt.client.Client`` a registered CC2Printer uses."""

    def __init__(self, broker: SimulatedCC2Broker, printer: CC2Printer) -> None:
        self._broker = broker
        self._printer = printer

    def publish(self, topic: str, body: str, qos: int = 0) -> None:
        request = json.loads(body)
        result = self._broker.handle(request["method"], request["params"])
        if result is None:
            return
        reply = {"id": request["id"], "method": request["method"], "result": result}
        self._printer._on_message(
            self,
            None,
            SimpleNamespace(
                topic=topic.replace("api_request", "api_response"),
                payload=json.dumps(reply),
            ),
        )

    def disconnect(self) -> None:
        return None

    def loop_stop(self) -> None:
        return None


class FakeCentauriConnection:
    """Scriptable ``_CentauriConnection`` driven by a ``PrintSim``."""

    def __init__(self, sim: PrintSim) -> None:
        self.sim = sim
        self.closed = False
        self.calls: list[tuple[str, Any]] = []

    def _status(self) -> Status:
        return Status.from_payload(_status_payload(self.sim))

    async def wait_for_mainboard(self) -> str:
        return MAINBOARD_ID

    async def status(self) -> Status:
        return self._status()

    async def watch(self) -> AsyncIterator[Status]:
        while True:
            yield self._status()
            await asyncio.sleep(PUSH_INTERVAL_S)

    async def start_print(self, filename: str, **kwargs: Any) -> Any:
        self.calls.append(("start_print", (filename, kwargs)))
        self.sim.start(filename)
        return sdcp.parse_message(
            {"Topic": f"sdcp/response/{MAINBOARD_ID}", "Data": {"Data": {"Ack": 0}}}
        )

    async def pause(self) -> Any:
        self.calls.append(("pause", None))
        self.sim.pause()
        return {}

    async def resume(self) -> Any:
        self.calls.append(("resume", None))
        self.sim.resume()
        return {}

    async def stop(self) -> Any:
        self.calls.append(("stop", None))
        self.sim.cancel()
        return {}

    async def close(self) -> None:
        self.closed = True


def make_connector(
    sim: PrintSim,
    *,
    expected_access_code: str | None = None,
    given_access_code: str | None = None,
    fail_transport: bool = False,
    fail_after_connects: int | None = None,
) -> tuple[Callable[[bool], Any], FakeCentauriConnection]:
    """Build a ``Connector`` closure plus the connection it will hand back.

    Pass ``expected_access_code``/``given_access_code`` to simulate a Carbon 2
    access-code check (real firmware rejects the handshake with an
    "access code" error); ``fail_transport`` simulates a network-layer drop.
    """
    connection = FakeCentauriConnection(sim)
    connect_count = 0

    async def connector(enable_control: bool) -> FakeCentauriConnection:
        nonlocal connect_count
        # Mirrors ElegooCentauriClient._connect's own contract: the connector
        # is responsible for translating transport/auth failures into
        # ElegooCentauriError itself — `_with_connection`'s try/except only
        # wraps `action(connection)`, not the connect call.
        if fail_transport or (
            fail_after_connects is not None and connect_count >= fail_after_connects
        ):
            raise ElegooCentauriError("simulated connection refused")
        if (
            expected_access_code is not None
            and given_access_code != expected_access_code
        ):
            raise ElegooCentauriError(
                "access code rejected by printer", code="provider_authentication_failed"
            )
        connect_count += 1
        return connection

    return connector, connection
