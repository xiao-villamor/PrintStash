"""Centauri protocol fakes.

CC1 uses real SDCP v3 frames over loopback WebSocket, exercising pycentauri's
transport, parsing, command envelopes, and status normalization. CC2 runs
pycentauri's registration, request, reply and timeout code over
``SimulatedCC2Broker``, a stand-in for the paho client and the broker behind it.
``FakeCentauriConnection`` replaces the whole connection. The recordings the
frames follow are listed in ``docs/provider-support.md``.

A printer given a ``MockCanvas`` has one: the Carbon 1 says so in its status and
answers command 324, and the Carbon 2 answers method 2005 and pushes every change.

``start_faults`` decides what happens to the first start commands, one fault each,
so a test can retry against a printer that answers normally afterwards.
``control_faults`` does the same for a pause, resume and cancel together.

Both models accept a limited number of clients and count the ones they serve in
``clients``. ``history`` is what each of them lists as its finished tasks.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum, auto
from http import HTTPStatus
from math import inf
from types import SimpleNamespace
from typing import Any, Callable

import pytest
from paho.mqtt import client as paho
from pycentauri import cc2 as cc2_transport
from pycentauri import sdcp
from pycentauri.models import PrintStatus, Status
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
TASK_ID = "00000000-0000-4000-8000-000000000001"

CC1_MAX_CLIENTS = 5
"""A sixth connection is refused until one of the five closes."""

CC1_LEVELLING = {
    "Status": int(PrintStatus.PREHEATING_COMPLETED),
    "Filename": "",
    "TaskId": "",
    "Progress": 0,
    "CurrentTicks": 0,
}
"""What a Carbon says of a print it is levelling the bed for: nothing names it yet."""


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


@dataclass
class ClientCount:
    """The clients the printer serves now, the most at once, and all it ever served."""

    now: int = 0
    most: int = 0
    ever: int = 0

    def enter(self) -> None:
        self.now += 1
        self.ever += 1
        self.most = max(self.most, self.now)

    def leave(self) -> None:
        self.now -= 1


CC1_HISTORY: tuple[dict[str, Any], ...] = (
    {
        "TaskId": TASK_ID,
        "TaskName": "/local/earlier.gcode",
        "TaskStatus": 1,
        "BeginTime": 1_700_000_000,
        "EndTime": 1_700_003_600,
    },
)
CC2_HISTORY: tuple[dict[str, Any], ...] = (
    {
        "task_id": TASK_ID,
        "task_name": "earlier.gcode",
        "task_status": 1,
        "begin_time": 1_700_000_000,
        "end_time": 1_700_003_600,
    },
)
"""The same finished task as each model lists it."""


class FirstPush(Enum):
    """When a Carbon sends status by itself after a subscription."""

    AT_ONCE = auto()
    AFTER_A_FULL_PERIOD = auto()
    NEVER = auto()


_FULL_PUSH_PERIOD_S = 5.0

_CC1_CONTROLS = {
    int(sdcp.Cmd.PAUSE_PRINT): "pause",
    int(sdcp.Cmd.RESUME_PRINT): "resume",
    int(sdcp.Cmd.STOP_PRINT): "cancel",
}
_CC2_CONTROLS = {1021: "pause", 1022: "cancel", 1023: "resume"}
_CC2_HISTORY_METHOD = 1036

CC1_CANVAS_STATUS = 324
CC2_CANVAS_STATUS = 2005


def _tray(number: int, status: int, *told: str) -> dict[str, Any]:
    material, brand, color = told
    return {
        "tray_id": number,
        "brand": brand,
        "filament_type": material,
        "filament_name": f"{material} Sample",
        "filament_code": "0x0000",
        "filament_color": color,
        "min_nozzle_temp": 200,
        "max_nozzle_temp": 240,
        "status": status,
    }


@dataclass
class MockCanvas:
    """One unit: a spool, an empty tray with an old record, one in use, a new tray.

    The new tray was never set up, so its names are leftovers of memory.
    """

    connected: bool = True
    answers: bool = True
    questions: int = 0
    trays: list[dict[str, Any]] = field(
        default_factory=lambda: [
            _tray(0, 1, "PLA", "ELEGOO", "#1F6FEB"),
            _tray(1, 0, "ABS", "ELEGOO", "#2B8A3E"),
            _tray(2, 2, "PETG-CF", "Sample Maker", "#E8590C"),
            _tray(3, 1, "\ufffd\x01q", "\x7f", "#000000")
            | {"min_nozzle_temp": 0, "max_nozzle_temp": 0},
        ]
    )

    def described(self) -> dict[str, Any]:
        return {
            "auto_refill": False,
            "active_canvas_id": 0,
            "active_tray_id": 2,
            "canvas_list": [
                {
                    "canvas_id": 0,
                    "connected": int(self.connected),
                    "tray_list": [dict(tray) for tray in self.trays],
                }
            ],
        }

    def answer(self) -> dict[str, Any] | None:
        """What it says when asked, or None when no reply is sent."""
        self.questions += 1
        return self.described() if self.answers else None


def _status_payload(sim: PrintSim) -> dict[str, Any]:
    """One SDCP status. A printer at rest keeps the last code, but not the job."""
    sim.progress()
    active = sim.is_active()
    return {
        "CurrentStatus": [1 if active else 0],
        "TempOfNozzle": 210.0 if active else 25.0,
        "TempTargetNozzle": 210.0 if active else 0.0,
        "TempOfHotbed": 60.0 if active else 25.0,
        "TempTargetHotbed": 60.0 if active else 0.0,
        "TempOfBox": 32.0 if active else 22.0,
        "CurrentFanSpeed": {"ModelFan": 58 if active else 0, "BoxFan": 68},
        "PrintInfo": {
            "Status": _STATE_CODES[sim.state],
            "Filename": sim.filename if active else "",
            "TaskId": TASK_ID if active else "",
            "Progress": round(sim.progress() * 100) if active else 0,
            "CurrentTicks": sim.elapsed() if active else 0,
            "TotalTicks": sim.total_seconds,
        },
    }


@dataclass
class RunningCentauriServer:
    port: int
    starts: list[str]
    controls: list[str]
    clients: ClientCount
    drop_clients: Callable[[], None]
    """Hang up on every client, as a printer that restarts its network does."""
    _stop: threading.Event
    _thread: threading.Thread

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)


def _cc1_push(kind: str, content: dict[str, Any]) -> str:
    """A message the Carbon sends by itself: the content is not under ``Data``."""
    return json.dumps(
        {
            kind: content,
            "MainboardID": MAINBOARD_ID,
            "TimeStamp": 89654,
            "Topic": f"sdcp/{kind.lower()}/{MAINBOARD_ID}",
        }
    )


def start_cc1_server(
    sim: PrintSim,
    *,
    start_faults: Sequence[StartFault] = (),
    control_faults: Sequence[StartFault] = (),
    history: Sequence[Mapping[str, Any]] = (),
    after_answer: list[Callable[[], None]] | None = None,
    first_push: FirstPush = FirstPush.AT_ONCE,
    print_info: Mapping[str, object] | None = None,
    max_clients: int = CC1_MAX_CLIENTS,
    canvas: MockCanvas | None = None,
) -> RunningCentauriServer:
    """Run SDCP v3 over a real loopback WebSocket for CC1 tests.

    Status goes out as the firmware sends it: on request (Cmd 0), and pushed
    after a subscription (Cmd 512). ``first_push`` is how a real Carbon can be
    late or, as pycentauri saw on V0.3.0-o, never push at all.
    Each ``after_answer`` step runs once, just before the next status is sent.
    ``print_info`` replaces fields of the job in every status, ``CC1_LEVELLING``
    for one.
    """
    steps = [] if after_answer is None else after_answer
    starts: list[str] = []
    controls: list[str] = []
    clients = ClientCount()
    serving: list[Any] = []
    loops: list[asyncio.AbstractEventLoop] = []
    ready = threading.Event()
    stop = threading.Event()
    bound_port: list[int] = []
    startup_error: list[BaseException] = []

    async def send_status(ws) -> None:  # noqa: ANN001
        while steps:
            steps.pop()()
        status = _status_payload(sim)
        status["PrintInfo"].update(print_info or {})
        if canvas is not None:
            status["AmsConnectStatus"] = int(canvas.connected)
        await ws.send(_cc1_push("Status", status))

    async def push(ws, period: float) -> None:  # noqa: ANN001
        if first_push is FirstPush.AFTER_A_FULL_PERIOD:
            await asyncio.sleep(_FULL_PUSH_PERIOD_S)
        while True:
            await send_status(ws)
            await asyncio.sleep(period)

    async def handler(ws) -> None:  # noqa: ANN001
        pushing: list[asyncio.Task[None]] = []
        clients.enter()
        serving.append(ws)
        try:
            await answer(ws, pushing)
        finally:
            serving.remove(ws)
            clients.leave()
            for task in pushing:
                task.cancel()
            await asyncio.gather(*pushing, return_exceptions=True)

    async def answer(ws, pushing) -> None:  # noqa: ANN001
        await ws.send(_cc1_push("Attributes", {"MainboardID": MAINBOARD_ID}))
        async for raw in ws:
            message = json.loads(raw)
            data = message.get("Data", {})
            cmd = int(data.get("Cmd", -1))
            command_data = data.get("Data", {})
            content: dict[str, Any] = {"Ack": 0}
            if cmd == int(sdcp.Cmd.START_PRINT):
                fault = _fault_of_next(start_faults, starts)
                sim.progress()
                starts.append(sim.state)
                if fault is StartFault.REFUSE:
                    content["Ack"] = 1
                elif fault is StartFault.FILE_NOT_FOUND:
                    content["Ack"] = 2
                else:
                    sim.start(command_data["Filename"])
                if fault is StartFault.CLOSE:
                    await ws.close()
                    return
                if fault is StartFault.SILENCE:
                    continue
            elif cmd in _CC1_CONTROLS:
                name = _CC1_CONTROLS[cmd]
                fault = _fault_of_next(control_faults, controls)
                controls.append(name)
                if fault is StartFault.REFUSE:
                    content["Ack"] = 1
                else:
                    getattr(sim, name)()
                if fault is StartFault.CLOSE:
                    await ws.close()
                    return
                if fault is StartFault.SILENCE:
                    continue
            elif cmd == int(sdcp.Cmd.GET_PRINT_HISTORY):
                content["HistoryData"] = [task["TaskId"] for task in history]
            elif cmd == int(sdcp.Cmd.GET_PRINT_HISTORY_DETAIL):
                content["HistoryDetailList"] = [
                    dict(task)
                    for task in history
                    if task["TaskId"] in command_data["Id"]
                ]
            elif cmd == CC1_CANVAS_STATUS:
                described = None if canvas is None else canvas.answer()
                if described is None:
                    continue
                content = described
            await ws.send(
                json.dumps(
                    {
                        "Id": MAINBOARD_ID,
                        "Topic": f"sdcp/response/{MAINBOARD_ID}",
                        "Data": {
                            "Cmd": cmd,
                            "RequestID": data.get("RequestID"),
                            "MainboardID": MAINBOARD_ID,
                            "Data": content,
                        },
                    }
                )
            )
            if cmd == int(sdcp.Cmd.GET_PRINTER_STATUS):
                await send_status(ws)
            if cmd == int(sdcp.Cmd.SUBSCRIBE) and first_push is not FirstPush.NEVER:
                period = command_data["TimePeriod"] / 1000
                pushing.append(asyncio.create_task(push(ws, period)))

    def admit(connection, _request):  # noqa: ANN001, ANN202
        if len(connection.server.connections) < max_clients:
            return None
        return connection.respond(HTTPStatus.INTERNAL_SERVER_ERROR, "too many client\n")

    def drop_clients() -> None:
        async def hang_up() -> None:
            for ws in list(serving):
                await ws.close()

        asyncio.run_coroutine_threadsafe(hang_up(), loops[0]).result(10)

    async def run() -> None:
        loops.append(asyncio.get_running_loop())
        try:
            async with serve(
                handler, "127.0.0.1", 0, compression=None, process_request=admit
            ) as server:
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
        port=bound_port[0],
        starts=starts,
        controls=controls,
        clients=clients,
        drop_clients=drop_clients,
        _stop=stop,
        _thread=thread,
    )


_CC2_STATUS = {
    "standby": (1, 0, ""),
    "printing": (2, 2075, "printing"),
    "paused": (2, 2502, "paused"),
    "complete": (1, 2077, ""),
    "cancelled": (1, 2504, ""),
    "error": (1, 2504, ""),
}
"""Machine status, step and the job's own state for each ``PrintSim.state``.

The Carbon 2 is idle again within a second of any end, so a question only sees that.
"""

CC2_COMPLETES: tuple[dict[str, Any], ...] = (
    {"machine_status": {"sub_status": 2077}},
    {"print_status": {"print_duration": 0, "remaining_time_sec": 0}},
    {"machine_status": {"status": 1}},
    {"print_status": {"state": "complete", "print_duration": 600}},
    {"print_status": {"state": ""}},
)
CC2_FAILS: tuple[dict[str, Any], ...] = (
    {"machine_status": {"sub_status": 2504}, "print_status": {"state": "error"}},
    {"machine_status": {"status": 1}},
    {"print_status": {"state": ""}},
)
"""The pushes of that second, in order. A cancelled print ends at step 2504 too."""
CC2_FAILS_STEP_FIRST: tuple[dict[str, Any], ...] = (
    {"machine_status": {"sub_status": 2504}},
    {"print_status": {"print_duration": 0, "remaining_time_sec": 0}},
    {"machine_status": {"status": 1}},
    {"print_status": {"state": "error", "print_duration": 600}},
    {"print_status": {"state": ""}},
)
"""A failure told in the order that the recorded completion has."""
CC2_STOPS_UNEXPLAINED: tuple[dict[str, Any], ...] = (
    {"machine_status": {"sub_status": 2504}},
    {"machine_status": {"status": 1}},
)
"""A stop that the printer never gives a reason for."""
CC2_CANCELS: tuple[dict[str, Any], ...] = (
    {"machine_status": {"sub_status": 2504}},
    {"machine_status": {"status": 1}},
    {"print_status": {"state": "cancelled"}},
    {"print_status": {"state": ""}},
)


class SimulatedCC2Broker:
    """The printer behind the broker: takes each publish and answers its topic.

    ``full`` is a printer that already serves all the clients it accepts, and
    ``max_clients`` one that fills up. It lets another one connect and refuses its
    registration. ``step`` replaces the
    usual sub-status, and ``exceptions`` lists the codes of the problems it reports.
    ``reply_after`` is how many seconds the answer to a method takes, ``inf`` for one
    that never comes, and ``methods`` is every request that arrived.
    """

    def __init__(
        self,
        sim: PrintSim,
        *,
        start_faults: Sequence[StartFault] = (),
        access_code: str = "mock",
        full: bool = False,
        max_clients: int | None = None,
        control_faults: Sequence[StartFault] = (),
        history: Sequence[Mapping[str, Any]] = (),
        canvas: MockCanvas | None = None,
    ) -> None:
        self.sim = sim
        self.canvas = canvas
        self.start_faults = start_faults
        self.access_code = access_code
        self.full = full
        self.max_clients = max_clients
        self.control_faults = control_faults
        self.history = history
        self.controls: list[str] = []
        self.clients = ClientCount()
        self.starts: list[str] = []
        self.sessions: list[_CC2Session] = []
        self.step: int | None = None
        self.exceptions: list[int] = []
        self.reply_after: dict[int, float] = {}
        self.methods: list[int] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Let pycentauri's own connect reach this broker."""

        def client(**_options: object) -> _CC2Session:
            return _CC2Session(self)

        async def serial(*_args: object) -> str:
            return MAINBOARD_ID

        library = SimpleNamespace(
            Client=client,
            CallbackAPIVersion=paho.CallbackAPIVersion,
            MQTTv311=paho.MQTTv311,
        )
        monkeypatch.setattr(cc2_transport, "mqtt", library)
        monkeypatch.setattr(cc2_transport, "_fetch_serial", serial)

    def drop_clients(self) -> None:
        """Lose every client. Each keeps its own idea of being connected."""
        for session in list(self.sessions):
            session.disconnect()
            session.on_disconnect(session)

    def forget_clients(self) -> None:
        """Answer none of them any more, though they stay on the broker and hear it."""
        for session in self.sessions:
            session.forget()

    def push(self, *deltas: dict[str, Any]) -> None:
        """Send each partial status to every client, as the firmware does."""
        for session in self.sessions:
            for delta in deltas:
                session.deliver(
                    f"elegoo/{MAINBOARD_ID}/api_status",
                    {"method": 6000, "result": delta},
                )

    def push_canvas(self) -> None:
        """Every change of the Canvas is pushed with its whole description."""
        if self.canvas is not None:
            self.push({"canvas_info": self.canvas.described()})

    def handle(self, method: int, params: dict[str, Any]) -> dict[str, Any] | None:
        """The result of one request, or None when no reply is sent."""
        self.sim.progress()
        if method == 1002:
            status, sub_status, job = _CC2_STATUS[self.sim.state]
            active = self.sim.is_active()
            return {
                "error_code": 0,
                "machine_status": {
                    "status": status,
                    "sub_status": self.step or sub_status,
                    "exception_status": self.exceptions,
                    "progress": round(self.sim.progress() * 100) if active else 0,
                },
                "print_status": {
                    "state": job,
                    "filename": self.sim.filename if active else "",
                    "uuid": TASK_ID if active else "",
                    "print_duration": round(self.sim.elapsed()),
                },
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
        if method in _CC2_CONTROLS:
            name = _CC2_CONTROLS[method]
            fault = _fault_of_next(self.control_faults, self.controls)
            self.controls.append(name)
            if fault is StartFault.REFUSE:
                return {"error_code": 1010}
            getattr(self.sim, name)()
            if fault is StartFault.CLOSE:
                self.drop_clients()
            if fault is not None:
                return None
        if method == _CC2_HISTORY_METHOD:
            return {
                "error_code": 0,
                "history_task_list": [dict(task) for task in self.history],
            }
        if method == CC2_CANVAS_STATUS and self.canvas is not None:
            described = self.canvas.answer()
            if described is None:
                return None
            return {"error_code": 0, "canvas_info": described}
        return {"error_code": 0}


class _CC2Session:
    """The part of ``paho.mqtt.client.Client`` a CC2Printer uses."""

    on_connect: Callable[..., None]
    on_message: Callable[..., None]
    on_disconnect: Callable[..., None]

    def __init__(self, broker: SimulatedCC2Broker) -> None:
        self._broker = broker
        self._code = ""
        self._admitted = False

    def username_pw_set(self, _username: str, password: str) -> None:
        self._code = password

    def connect_async(self, _host: str, _port: int, *, keepalive: int) -> None:
        return None

    def loop_start(self) -> None:
        accepted = self._code == self._broker.access_code
        self.on_connect(self, None, None, 0 if accepted else "Not authorized", None)

    def subscribe(self, _topic: str, *, qos: int) -> None:
        self._broker.sessions.append(self)

    def publish(self, topic: str, body: str, qos: int = 0) -> None:
        request = json.loads(body)
        if topic.endswith("/api_register"):
            self._register()
            refusal = "ok" if self._admitted else "too many clients"
            reply = {"client_id": request["client_id"], "error": refusal}
            serial = topic.removesuffix("/api_register")
            self.deliver(f"{serial}/{request['request_id']}/register_response", reply)
            return
        if not self._admitted or "method" not in request:
            return
        method = request["method"]
        self._broker.methods.append(method)
        result = self._broker.handle(method, request["params"])
        delay = self._broker.reply_after.get(method, 0)
        if result is None or delay == inf:
            return
        answer = {"id": request["id"], "method": method, "result": result}
        response = topic.replace("api_request", "api_response")
        if delay:
            asyncio.get_running_loop().call_later(delay, self.deliver, response, answer)
        else:
            self.deliver(response, answer)

    def _register(self) -> None:
        limit = self._broker.max_clients
        room = limit is None or self._broker.clients.now < limit
        if room and not self._broker.full and not self._admitted:
            self._admitted = True
            self._broker.clients.enter()

    def deliver(self, topic: str, message: dict[str, Any]) -> None:
        sent = SimpleNamespace(topic=topic, payload=json.dumps(message))
        self.on_message(self, None, sent)

    def disconnect(self) -> None:
        if self in self._broker.sessions:
            self._broker.sessions.remove(self)
        self.forget()

    def forget(self) -> None:
        if self._admitted:
            self._admitted = False
            self._broker.clients.leave()

    def loop_stop(self) -> None:
        return None


_CC1_ACCEPTED = sdcp.parse_message(
    {"Topic": f"sdcp/response/{MAINBOARD_ID}", "Data": {"Data": {"Ack": 0}}}
)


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
        return _CC1_ACCEPTED

    async def pause(self) -> Any:
        self.calls.append(("pause", None))
        self.sim.pause()
        return _CC1_ACCEPTED

    async def resume(self) -> Any:
        self.calls.append(("resume", None))
        self.sim.resume()
        return _CC1_ACCEPTED

    async def stop(self) -> Any:
        self.calls.append(("stop", None))
        self.sim.cancel()
        return _CC1_ACCEPTED

    async def close(self) -> None:
        self.closed = True


def make_connector(
    sim: PrintSim, *, fail_after_connects: int | None = None
) -> tuple[Callable[[bool], Any], FakeCentauriConnection]:
    """Build a ``Connector`` closure plus the connection it will hand back.

    ``fail_after_connects`` drops the network after that many connections.
    """
    connection = FakeCentauriConnection(sim)
    connect_count = 0

    async def connector(enable_control: bool) -> FakeCentauriConnection:
        nonlocal connect_count
        # Mirrors ElegooCentauriClient._connect's own contract: the connector
        # is responsible for translating transport/auth failures into
        # ElegooCentauriError itself — `_with_connection`'s try/except only
        # wraps `action(connection)`, not the connect call.
        if fail_after_connects is not None and connect_count >= fail_after_connects:
            raise ElegooCentauriError("simulated connection refused")
        connect_count += 1
        return connection

    return connector, connection
