"""Protocol fakes for Bambu LAN MQTT and implicit FTPS transports.

MQTT fake implements authentication, TLS configuration, subscription, command
acknowledgements, and pushall status reports. With a ``BambuRun`` it plays a
whole job as a real printer reports it. FTPS fake records login and private
data-channel setup. No fake REST status API: Bambu LAN status arrives on MQTT's
``device/{serial}/report`` topic.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable, Optional

from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode

from .bambu_run import NOT_SIGNED, BambuRun
from .print_sim import PrintSim

# -- Bambu print.gcode_state <-> PrintSim.state, mirrors
# BambuLanProvider._STATE_TO_MOONRAKER inverted. --------------------------
_SIM_TO_BAMBU_STATE = {
    "standby": "IDLE",
    "printing": "RUNNING",
    "paused": "PAUSE",
    "complete": "FINISH",
    "cancelled": "FAILED",
    "error": "FAILED",
}
_CANCELLED_AT_THE_PRINTER = 0x0300400C


@dataclass
class FakePanel:
    """What the printer keeps between connections besides its print.

    ``None`` is a value the firmware does not report. ``functions`` is the
    printer's ``fun`` field, which carries Developer Mode. ``feeds`` holds the
    connected AMS units. ``nozzles`` is the reading and target of each nozzle,
    from the right one, on a printer with several. ``health`` lists the active
    health messages by their two numbers. ``project`` names the last sliced
    project it was sent.
    """

    light: bool | None = None
    second_light: bool | None = None
    speed_level: int | None = None
    functions: str | None = None
    feeds: list[dict[str, Any]] = field(default_factory=list)
    nozzles: list[tuple[int, int]] = field(default_factory=list)
    active_nozzle: int = 0
    health: list[tuple[int, int]] = field(default_factory=list)
    project: dict[str, Any] = field(default_factory=dict)

    def report(self) -> dict[str, Any]:
        shown: dict[str, Any] = {"ams": {"ams": self.feeds}}
        lights = {"chamber_light": self.light, "chamber_light2": self.second_light}
        listed = [
            {"node": node, "mode": "on" if on else "off"}
            for node, on in lights.items()
            if on is not None
        ]
        if listed:
            shown["lights_report"] = listed
        if self.speed_level is not None:
            shown["spd_lvl"] = self.speed_level
        if self.functions is not None:
            shown["fun"] = self.functions
        if self.nozzles:
            shown |= self._nozzle_report()
        shown["hms"] = [{"attr": part, "code": code} for part, code in self.health]
        return shown

    def switch(self, node: str, on: bool) -> None:
        match node:
            case "chamber_light":
                self.light = on
            case "chamber_light2":
                self.second_light = on
            case _:
                raise ValueError(f"This printer has no light named {node}")

    def _nozzle_report(self) -> dict[str, Any]:
        reading, target = self.nozzles[self.active_nozzle]
        info = [
            {"id": index, "temp": wanted << 16 | degrees}
            for index, (degrees, wanted) in enumerate(self.nozzles)
        ]
        state = self.active_nozzle << 4 | len(self.nozzles)
        return {
            "nozzle_temper": reading,
            "nozzle_target_temper": target,
            "device": {"extruder": {"info": info, "state": state}},
        }


def _tray(index: int) -> dict[str, Any]:
    return {"id": str(index), "tray_type": "PLA", "tray_color": "445566FF"}


def normal_ams(unit: int) -> dict[str, Any]:
    """A four-tray AMS with the same filament everywhere."""
    return {"id": str(unit), "info": "1", "tray": [_tray(i) for i in range(4)]}


def ams_ht(unit: int) -> dict[str, Any]:
    """A single-tray AMS HT, which numbers itself from 128."""
    return {"id": str(unit), "info": "4", "tray": [_tray(0)]}


def _status_report(sim: PrintSim, panel: FakePanel) -> dict[str, Any]:
    sim.progress()
    return {
        "print": {
            "command": "push_status",
            "msg": 0,
            "gcode_state": _SIM_TO_BAMBU_STATE.get(sim.state, "IDLE"),
            "mc_percent": round(sim.progress() * 100),
            "subtask_name": sim.filename or None,
            **panel.project,
            "print_error": _CANCELLED_AT_THE_PRINTER
            if sim.state == "cancelled"
            else sim.message or "",
            **panel.report(),
        }
    }


# -- Fake MQTT client (paho v2 surface: username_pw_set/tls_set/connect/
# loop_start/publish/loop_stop/disconnect) ---------------------------------


class _FakePublishInfo:
    def __init__(self, published: bool) -> None:
        self._published = published
        self.rc = 0

    def wait_for_publish(self, timeout: float | None = None) -> None:
        return None

    def is_published(self) -> bool:
        return self._published


class FakeMqttClient:
    """Paho-shaped client that returns Bambu report-topic messages."""

    def __init__(
        self,
        sim: PrintSim,
        *,
        expected_access_code: Optional[str] = None,
        reject_commands: bool = False,
        pushall_report: dict[str, Any] | bytes | None = None,
        pushall_reports: Sequence[dict[str, Any]] = (),
        acknowledge_only: bool = False,
        firmware: str = "01.09.01.00",
        panel: FakePanel | None = None,
        run: BambuRun | None = None,
    ) -> None:
        self.sim = sim
        self.run = run
        self.panel = panel or FakePanel()
        self.version_report = {
            "info": {
                "command": "get_version",
                "module": [
                    {"name": "ota", "sw_ver": firmware, "sn": "01P00A000000001"},
                    {"name": "ams/0", "sw_ver": "00.00.06.49", "sn": "00600A000000001"},
                ],
            }
        }
        self.expected_access_code = expected_access_code
        self.reject_commands = reject_commands
        self.pushall_report = pushall_report
        self.pushall_reports = pushall_reports
        self.acknowledge_only = acknowledge_only
        self.published: list[dict[str, Any]] = []
        self.published_topics: list[str] = []
        self.username: Optional[str] = None
        self.password: Optional[str] = None
        self.tls_configured = False
        self.reconnect_on_failure = True
        self.subscriptions: list[tuple[str, int]] = []
        self.on_connect = None
        self.on_disconnect: Callable[..., None] | None = None
        self.on_message = None

    def username_pw_set(self, username: str, password: Optional[str] = None) -> None:
        self.username = username
        self.password = password

    def tls_set_context(self, _context: Any) -> None:
        self.tls_configured = True

    def tls_insecure_set(self, _value: bool) -> None:
        return None

    def connect(self, host: str, port: int = 8883, keepalive: int = 30) -> None:
        reason_code = ReasonCode(PacketTypes.CONNACK, identifier=0)
        if (
            self.expected_access_code is not None
            and self.password != self.expected_access_code
        ):
            reason_code = ReasonCode(PacketTypes.CONNACK, identifier=135)
        if self.on_connect is not None:
            self.on_connect(self, None, {}, reason_code, None)

    def subscribe(self, topic: str, qos: int = 0) -> tuple[int, int]:
        self.subscriptions.append((topic, qos))
        if self.run is not None:
            self.run.listeners.append(self._deliver)
        return 0, len(self.subscriptions)

    def loop_start(self) -> None:
        return None

    def loop_stop(self) -> None:
        return None

    @property
    def listening(self) -> bool:
        return self.run is not None and self._deliver in self.run.listeners

    def disconnect(self) -> None:
        if self.run is not None and self.listening:
            self.run.listeners.remove(self._deliver)

    def drop(self) -> None:
        """Lose the connection without a word, as these printers do."""
        self.disconnect()
        assert self.on_disconnect is not None
        self.on_disconnect(self, None, None, ReasonCode(PacketTypes.DISCONNECT), None)

    def _deliver(self, report: dict[str, Any] | bytes) -> None:
        payload = report if isinstance(report, bytes) else json.dumps(report).encode()
        topic = self.subscriptions[0][0] if self.subscriptions else ""
        if self.on_message is not None:
            self.on_message(self, None, SimpleNamespace(topic=topic, payload=payload))

    def _follow_run(self, run: BambuRun, body: dict[str, Any]) -> bool:
        """Let the printer of a whole job answer. False when it leaves it."""
        if "pushing" in body:
            run.full()
            return True
        if "print" in body:
            assert body["print"]["command"] == "project_file", "the test plays the rest"
            run.answer(body["print"])
            return True
        return False

    def _change(self, field: str) -> dict[str, Any]:
        """The report of one value, which a real printer sends when it changes."""
        shown = self.panel.report()
        return {"print": {"command": "push_status", "msg": 1, field: shown.get(field)}}

    def publish(
        self, topic: str, payload: str, qos: int = 1, retain: bool = False
    ) -> _FakePublishInfo:
        body = json.loads(payload)
        self.published_topics.append(topic)
        self.published.append(body)
        if self.run is not None and self._follow_run(self.run, body):
            return _FakePublishInfo(published=True)
        reports: list[dict[str, Any] | bytes]
        if "info" in body:
            reports = [self.version_report]
        elif "pushing" in body:
            reports = list(self.pushall_reports) or [
                self.pushall_report or _status_report(self.sim, self.panel)
            ]
        elif "system" in body:
            request = body["system"]
            echoed = {key: request[key] for key in ("command", "sequence_id")}
            if self.acknowledge_only:
                reports = [{"system": echoed}]
            else:
                self.panel.switch(request["led_node"], request["led_mode"] == "on")
                reports = [
                    {"system": {**echoed, "result": "success"}},
                    self._change("lights_report"),
                ]
        elif self.acknowledge_only:
            echoed = {key: body["print"].get(key) for key in ("command", "sequence_id")}
            reports = [{"print": {**echoed, "err_code": NOT_SIGNED}}]
        else:
            request = body.get("print", {})
            command = request.get("command")
            outcome = {"result": "success", "reason": "success"}
            if self.reject_commands:
                outcome = {"result": "FAIL", "reason": "ERROR STATE"}
            if not self.reject_commands:
                if command == "gcode_file":
                    param = request["param"]
                    self.panel.project = {}
                    self.sim.start(param.rsplit("/", 1)[-1])
                elif command == "project_file":
                    self.panel.project = {
                        name: request[name]
                        for name in ("subtask_id", "task_id", "project_id")
                    }
                    self.sim.start(request["subtask_name"])
                elif command == "pause":
                    self.sim.pause()
                elif command == "resume":
                    self.sim.resume()
                elif command == "stop":
                    self.sim.cancel()
                elif command == "print_speed":
                    self.panel.speed_level = int(request["param"])
            reports = [{"print": {**request, **outcome}}]
            if command == "print_speed" and not self.reject_commands:
                reports.append(self._change("spd_lvl"))
        for report in reports:
            self._deliver(report)
        return _FakePublishInfo(published=True)


def make_mqtt_factory(
    sim: PrintSim,
    *,
    expected_access_code: Optional[str] = None,
    reject_commands: bool = False,
    pushall_report: dict[str, Any] | bytes | None = None,
    pushall_reports: Sequence[dict[str, Any]] = (),
    acknowledge_only: bool = False,
    panel: FakePanel | None = None,
    run: BambuRun | None = None,
) -> tuple[Callable[..., FakeMqttClient], list[FakeMqttClient]]:
    """Raw-client factory injected below provider credential/TLS setup."""
    built: list[FakeMqttClient] = []
    shared = panel or FakePanel()

    def factory(*, reconnect: bool = True) -> FakeMqttClient:
        # Accepts the provider's ``_default_mqtt_client`` signature, so tests
        # can patch either seam; a one-shot start client asks for no reconnect.
        client = FakeMqttClient(
            sim,
            expected_access_code=expected_access_code,
            reject_commands=reject_commands,
            pushall_report=pushall_report,
            pushall_reports=pushall_reports,
            acknowledge_only=acknowledge_only,
            panel=shared,
            run=run,
        )
        client.reconnect_on_failure = reconnect
        built.append(client)
        return client

    return factory, built


# -- Fake implicit FTPS client (ftplib.FTP_TLS surface used by
# _upload_via_ftps: connect/login/prot_p/storbinary/size/rename/quit/close) -


@dataclass
class FakeFtpTls:
    files: dict[str, bytes] = field(default_factory=dict)
    expected_access_code: Optional[str] = None
    connected_host: Optional[str] = None
    username: Optional[str] = None
    private_data: bool = False

    def connect(self, host: str, port: int = 990) -> None:
        self.connected_host = host

    def login(self, user: str, passwd: str = "") -> None:
        self.username = user
        if (
            self.expected_access_code is not None
            and passwd != self.expected_access_code
        ):
            raise PermissionError("530 Login incorrect")

    def prot_p(self) -> None:
        self.private_data = True

    def storbinary(self, cmd: str, source) -> None:  # noqa: ANN001 - matches ftplib signature
        _, _, path = cmd.partition(" ")
        self.files[path] = source.read()

    def retrlines(self, command: str, callback: Callable[[str], None]) -> None:
        verb, folder = command.split(" ", 1)
        assert verb == "LIST" and self.private_data
        prefix = folder + "/"
        children = {}
        for path, data in self.files.items():
            if path.startswith(prefix):
                name, slash, _ = path[len(prefix) :].partition("/")
                children[name] = (
                    ("drwxr-xr-x", 0) if slash else ("-rw-r--r--", len(data))
                )
        for name, (mode, size) in children.items():
            callback(f"{mode} 1 bblp ftp {size} Nov 10 10:00 {name}")

    def size(self, path: str) -> Optional[int]:
        data = self.files.get(path)
        return len(data) if data is not None else None

    def rename(self, from_path: str, to_path: str) -> None:
        self.files[to_path] = self.files.pop(from_path)

    def quit(self) -> None:
        return None

    def close(self) -> None:
        return None
