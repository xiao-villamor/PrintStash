# pyright: basic
"""A mock Moonraker + Spoolman service for printer contract tests.

Speaks the subset of Moonraker (HTTP + ``/websocket``) that ``MoonrakerClient``
drives, plus a minimal Spoolman (mounted at ``/spoolman``) so the consumption
write-back chain runs end to end — all without physical hardware.

The print is *simulated*: state is a pure function of elapsed wall-time scaled by
a speed factor (no background task, no lifespan hooks — so it runs unchanged under
the ``lifespan="off"`` ``start_server`` helper). Starting a print makes the WS push
a stream of ``printing`` ticks followed by one ``complete`` tick carrying
``filament_used``, which is exactly what ``PrinterHub`` needs to finish the job and
write usage back to Spoolman.

Run standalone::

    python -m printstash_core_testkit.mock_printer --port 7125 --print-seconds 5

``--profile`` gives each tool and fan fixed readings. With ``--controls``, POST
``/emulator/tool?index=3`` to select T3 on the U1. POST ``/emulator/chamber``
with the Klipper object name as ``source`` and a ``temperature`` in Celsius
to add a reading. Omit the temperature to remove that source. POST a JSON list
of names to ``/emulator/objects`` to have the prints that follow announce them, as
a slicer that labels its objects does. ``?ignore_skips=true`` answers each skip and
carries out none.

Register the printer with ``moonraker_url=http://HOST:PORT`` and (if testing
Spoolman) the Spoolman base URL ``http://HOST:PORT/spoolman``.

Every fault is off unless asked for. ``--start-reply`` decides what one start command
does and answers, repeated for the following ones, and later starts answer normally.
``--macro-seconds`` holds the answer to a pause, resume or cancel until its macro ends.
``--report-fault`` delivers the WebSocket's status reports late, repeated or out of
order, and HTTP queries keep telling the truth. ``--no-history`` leaves out the
optional history component, so nothing says how an earlier print ended.
``MockState.stop_klipper`` and ``start_klipper`` restart Klipper behind a Moonraker that
stays up: it keeps each WebSocket open, forgets its subscription and announces both.
``MockState.shut_down`` halts Klipper as M112 or a heater fault does: ``webhooks`` says so,
and ``print_stats`` goes on showing the interrupted print as paused, with its file.
``MockState.restart_moonraker`` closes each WebSocket and the history job while Klipper goes
on printing. ``MockState.cut_power`` takes both away in the middle of a print and boots them
idle, and ``recover`` prints on from there as Creality's and Snapmaker's Klipper do, with the
elapsed time restored under a new history job. ``legacy_history`` leaves the job of a crash
``in_progress`` for good, as Moonraker did before 0.9. ``clock_error`` is how many seconds the
printer's clock is off, and may change during a print. ``cancel_clears_file`` ends a cancel
with ``SDCARD_RESET_FILE``, as some macros do, so ``print_stats`` never says that the print was cancelled.

The WebSocket reports what changed since the last report, and nothing when nothing did.
A Klipper object that the printer lacks is answered with null in each field asked for.

``--controls`` adds what somebody at the machine can do, under ``/emulator/``: move
the clock of a print, end it, or use the printer's own screen. It also lists what the
printer received, with the bytes of each file at that moment, refuses a change of the file
that it prints, and leaves the first tenth of a print out of ``print_duration``, as Moonraker
does until the first filament flows. ``--benches`` serves more printers of the same kind from
this process, the second one under ``/bench-2`` and so on.

``--camera`` points a webcam at the bed: it draws the G-code that this printer received, as
far as it has printed it. Moonraker advertises it, so PrintStash can import it. Open ``/`` for
the picture and its controls, see ``mock_camera``. ``--gcode`` starts printing a file at once.
PrintStash refuses a camera on its own host, so run this one in a container.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import shlex
import time
from collections.abc import Collection, Mapping, Sequence
from copy import deepcopy
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import (
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import JSONResponse
from starlette.datastructures import UploadFile

from .mock_material_stations import StationScene
from .mock_moonraker_profiles import MoonrakerProfile, tool_reading
from .print_sim import PrintSim
from .printer_faults import ReportFault, ReportFeed, StartReply

PUSH_INTERVAL_S = 0.25
FLOWING = 0.9

type ChamberSource = Literal[
    "temperature_sensor chamber",
    "heater_generic chamber",
    "temperature_sensor cavity",
    "heater_generic chamber_temp",
    "heater_generic chamber_heater",
    "temperature_sensor chamber_temp",
]


_KLIPPER_AWAY = "Klippy Host not connected"
_READY_MESSAGE = "Printer is ready"


class KlipperState(StrEnum):
    """What ``webhooks.state`` says of a Klipper that answers."""

    STARTUP = "startup"
    READY = "ready"
    SHUTDOWN = "shutdown"
    ERROR = "error"


def _file_metadata(content: bytes) -> dict[str, float]:
    """The size and the slicer's own figures, as Moonraker reads them."""
    text = content.decode(errors="replace")
    metadata: dict[str, float] = {"size": len(content)}
    if time_line := re.search(r"; estimated printing time.*", text):
        metadata["estimated_time"] = sum(
            int(amount) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[unit]
            for amount, unit in re.findall(r"(\d+)([dhms])", time_line.group())
        )
    if filament := re.search(r"filament used \[mm\] = (.*)", text):
        metadata["filament_total"] = sum(
            float(length) for length in re.findall(r"[\d.]+", filament.group(1))
        )
    return metadata


def _changes(
    status: Mapping[str, Mapping[str, Any]], known: Mapping[str, Mapping[str, Any]]
) -> dict[str, dict[str, Any]]:
    """The fields that differ from what this subscriber was told last."""
    changed = {
        name: {
            field: value
            for field, value in fields.items()
            if field not in known.get(name, {}) or known[name][field] != value
        }
        for name, fields in status.items()
    }
    return {name: fields for name, fields in changed.items() if fields}


class MockState:
    """In-memory printer + spool state with a wall-clock print simulation."""

    def __init__(
        self,
        *,
        total_mm: float,
        total_seconds: float,
        print_seconds: float,
        api_key: Optional[str] = None,
        native_spoolman: bool = True,
        keeps_history: bool = True,
        moonraker_instance_id: str | None = None,
        uncertain_spoolman_use: bool = False,
        start_replies: Sequence[StartReply] = (),
        late_start_s: float = 0.0,
        macro_seconds: float = 0.0,
        cancel_clears_file: bool = False,
        report_faults: Collection[ReportFault] = (),
        spool_grams: Sequence[float] = (1000.0,),
        controls: bool = False,
        profile: MoonrakerProfile | None = None,
        objects: Sequence[str] | None = None,
        station: StationScene | None = None,
    ) -> None:
        self._skipped = 0.0
        self.objects = None if objects is None else list(objects)
        self.excluded: list[str] = []
        self.ignore_skips = False
        self.sim = PrintSim(
            total_mm=total_mm,
            total_seconds=total_seconds,
            print_seconds=print_seconds,
            monotonic=lambda: time.monotonic() + self._skipped,
        )
        self.controls = controls
        self.received: list[dict[str, str]] = []
        self.api_key = api_key
        self.native_spoolman = native_spoolman and (
            profile is None or profile.has_spoolman
        )
        self.keeps_history = keeps_history
        self.moonraker_instance_id = moonraker_instance_id
        self.uncertain_spoolman_use = uncertain_spoolman_use
        self.spoolman_use_count = 0
        self.start_replies = list(start_replies)
        self.late_start_s = late_start_s
        self.macro_seconds = macro_seconds
        self.cancel_clears_file = cancel_clears_file
        self.legacy_history = False
        self.clock_error = 0.0
        self.report_faults = set(report_faults)

        self.files: list[dict] = [
            {"path": "existing.gcode", "size": 42, "modified": time.time()}
        ]
        self.file_contents: dict[str, bytes] = {}
        self.on_bed = b""
        self.webcams: list[dict[str, Any]] = []
        self.without_key: set[str] = set()
        self.config_files: dict[str, bytes] = {
            "printer.cfg": b"[printer]\nkinematics: cartesian\n",
            "includes/disposable.cfg": b"# Disposable emulator configuration\r\n\r\n",
            "includes/read-only.conf": b"# Read-only emulator configuration\n",
        }
        self.station: dict[str, dict[str, Any]] = {}
        self.lane_data: dict[str, dict[str, Any]] | None = None
        self.lane_reads = 0
        if station is not None:
            self.station = station.objects()
            self.lane_data = station.lane_data()
            self.config_files |= station.config_files()
        self.config_read_only = False
        self.config_read_only_files = {"includes/read-only.conf"}
        self.config_save_unconfirmed = False
        self.history: list[dict] = []
        self.history_events: list[dict[str, Any]] = []
        self._job_id = 0
        self._job_open = False
        self._job_started_at: float | None = None
        # Moonraker's ``spoolman`` component: the active spool, and every spool
        # made active while the current job ran (reported as ``spool_ids``).
        self.active_spool_id: int | None = None
        self._job_spool_ids: list[int] = []
        self.position = [0.0, 0.0, 0.0, 0.0]
        self.origin = [0.0, 0.0, 0.0, 0.0]
        self.axis_minimum = [0.0, 0.0, 0.0, 0.0]
        self.axis_maximum = [250.0, 250.0, 250.0, 0.0]
        self.homed_axes: set[str] = set()
        self.absolute_coordinates = True
        self.absolute_extrude = True
        self.speed_factor = 1.0
        self.extrude_factor = 1.0
        self.fan_speed: float | None = None
        self.has_fan = True
        self.chamber_temperatures: dict[ChamberSource, float] = {}
        self.heater_targets: dict[str, float] = {}
        self.active_extruder = "extruder"
        self.profile = profile
        if profile is MoonrakerProfile.SNAPMAKER_U1:
            self.active_extruder = "extruder2"
            self.chamber_temperatures["temperature_sensor cavity"] = 34.0
        elif profile is MoonrakerProfile.CREALITY_K2:
            self.chamber_temperatures["temperature_sensor chamber_temp"] = 33.0
        self.idle_state = "Idle"
        self.klipper_state = KlipperState.READY
        self.klipper_message = _READY_MESSAGE
        self.klipper_connected = True
        self.klipper_losses = 0
        self.moonraker_restarts = 0
        self.max_extrude_only_distance = 50.0

        filament = {
            "id": 1,
            "name": "Mock PLA Black",
            "material": "PLA",
            "density": 1.24,
            "diameter": 1.75,
            "price": 25.0,
            "spool_weight": 250,
            "vendor": {"id": 1, "name": "MockVendor"},
        }
        self.spools: dict[int, dict] = {
            number: {
                "id": number,
                "registered": "2024-01-01T00:00:00Z",
                "initial_weight": grams,
                "remaining_weight": grams,
                "used_weight": 0.0,
                "remaining_length": 330000.0,
                "archived": False,
                "filament": filament,
            }
            for number, grams in enumerate(spool_grams, start=1)
        }

    # -- simulation ---------------------------------------------------------

    def _clock(self) -> float:
        """The time as the printer has it."""
        return time.time() + self.clock_error

    def _file_position(self, progress: float) -> tuple[int, int]:
        """The start of the line that is running, and the size of the file."""
        content = self.file_contents.get(self.sim.filename)
        if not content:
            return int(progress * 1000), 1000
        reached = int(progress * len(content))
        if reached >= len(content):
            return len(content), len(content)
        return content.rfind(b"\n", 0, reached) + 1, len(content)

    def advance(self, print_seconds: float) -> None:
        """Move the clock of the print, in seconds of the print itself."""
        self._skipped += print_seconds / self.sim.speed
        self.status()

    def fail(self) -> None:
        self.sim.fail()
        self._record_history("error")

    def store(self, name: str, content: bytes) -> None:
        """Keep a file on the printer, in place of one with the same name."""
        self.file_contents[name] = content
        self.files = [entry for entry in self.files if entry["path"] != name]
        self.files.append({"path": name, "size": len(content), "modified": time.time()})

    def receive(self, command: str, filename: str = "") -> None:
        content = self.file_contents.get(filename, b"")
        self.received.append(
            {
                "command": command,
                "file": filename,
                "sha256": sha256(content).hexdigest() if filename else "",
            }
        )

    def refuses_start(self) -> bool:
        """Klipper answers "SD busy" while it prints, but not while it is paused."""
        return self.status()["print_stats"]["state"] == "printing"

    def refuses_change(self, filename: str) -> bool:
        """Moonraker keeps the file that is on the table, paused or not."""
        self.status()
        return self.controls and self.sim.is_active() and self.sim.filename == filename

    def _printed(self) -> float:
        """The seconds of the print in which filament flowed, with controls a part of all."""
        return self.sim.elapsed() * (FLOWING if self.controls else 1.0)

    def start(self, filename: str) -> None:
        self.status()
        if self.sim.is_active():
            self._record_history("cancelled")
        self.sim.start(filename)
        self.excluded = []
        self.on_bed = self.file_contents.get(filename, b"")
        self._job_started_at = self._clock()
        self._job_spool_ids = []
        self._track_spool()
        self._job_open = True
        self._announce("added", self.active_history_job())

    def set_active_spool(self, spool_id: int | None) -> None:
        self.active_spool_id = spool_id
        if self.sim.is_active():
            self._track_spool()

    def _track_spool(self) -> None:
        spool_id = self.active_spool_id
        if spool_id is not None and spool_id not in self._job_spool_ids:
            self._job_spool_ids.append(spool_id)

    def pause(self) -> None:
        self.sim.pause()

    def resume(self) -> None:
        self.sim.resume()

    def cancel(self) -> None:
        active = self.sim.is_active()
        self.sim.cancel()
        if active:
            self._record_history("cancelled")
            if self.cancel_clears_file:
                self.sim.reset_file()

    def emergency_stop(self) -> None:
        self.shut_down("Shutdown due to webhooks request")

    def shut_down(self, message: str) -> None:
        """Halt Klipper as a fault does: its print keeps its file and stays paused."""
        self.status()
        self.sim.pause()
        if self.sim.is_active():
            self._record_history("klippy_shutdown")
        self.klipper_state = KlipperState.SHUTDOWN
        self.klipper_message = message

    def restart_moonraker(self, *, crashed: bool = False) -> None:
        """Start Moonraker again while Klipper goes on with its print.

        The history job ends there for good: ``server_exit`` after an orderly stop,
        and after a crash ``interrupted``, with the numbers that it began with.
        """
        self.status()
        if self.sim.is_active():
            self._record_history("interrupted" if crashed else "server_exit")
        self.moonraker_restarts += 1

    def cut_power(self) -> None:
        """Lose the host in the middle of a print, and boot it with nothing to print."""
        self.restart_moonraker(crashed=True)
        self.stop_klipper()
        self.start_klipper()

    def recover(self, filename: str, elapsed: float) -> None:
        """Print the rest of a file whose first ``elapsed`` seconds are done."""
        self.start(filename)
        self.sim.seek(elapsed / self.sim.total_seconds)

    def stop_klipper(self) -> None:
        """Take Klipper away while Moonraker keeps its own connections open."""
        if self.sim.is_active():
            self._record_history("klippy_disconnect")
        self.sim.emergency_stop()
        self.klipper_connected = False
        self.klipper_losses += 1

    def start_klipper(self) -> None:
        self.sim.reset_file()
        self.klipper_state = KlipperState.READY
        self.klipper_message = _READY_MESSAGE
        self.klipper_connected = True

    def run_gcode(self, script: str) -> None:
        """Apply the emulator's supported operators using Klipper units."""
        if self.klipper_state is not KlipperState.READY:
            raise ValueError(self.klipper_message)
        match script.split():
            case ["EXCLUDE_OBJECT", *_] if self.objects is not None:
                self._exclude(script)
            case ["G28", *axes] if set(axes) <= set("XYZ"):
                for axis in axes or "XYZ":
                    index = "XYZ".index(axis)
                    self.homed_axes.add(axis.lower())
                    self.position[index] = self.axis_minimum[index]
                    self.origin[index] = 0.0
            case ["G1", target]:
                self._move(target)
            case ["SDCARD_RESET_FILE"]:
                # Latch a finished run into history before its state is cleared.
                self.status()
                self.sim.reset_file()
            case ["M104", target]:
                self.heater_targets["extruder"] = self._gcode_value(target, "S")
            case ["M140", target]:
                self.heater_targets["heater_bed"] = self._gcode_value(target, "S")
            case ["M106", target] if self.has_fan:
                self.fan_speed = self._gcode_value(target, "S") / 255
            case ["M220", target]:
                self.speed_factor = self._gcode_value(target, "S") / 100
            case ["M221", target]:
                flow = self._gcode_value(target, "S") / 100
                e = (self.position[3] - self.origin[3]) / self.extrude_factor
                self.origin[3] = self.position[3] - e * flow
                self.extrude_factor = flow
            case _:
                raise ValueError("Unsupported G-code")

    def _exclude(self, script: str) -> None:
        """Skip a name in capitals and without asking whether it exists, as Klipper does."""
        parameters = dict(part.split("=", 1) for part in shlex.split(script)[1:])
        name = parameters["NAME"].upper()
        if not self.ignore_skips and name not in self.excluded:
            self.excluded = [*self.excluded, name]

    def _object_reading(self, names: Sequence[str]) -> dict[str, Any]:
        """What Klipper's ``exclude_object`` shows, laid out ten to a row."""
        announced = [name.upper() for name in names] if self.sim.filename else []
        left = [name for name in announced if name not in self.excluded]
        return {
            "objects": [
                {
                    "name": name,
                    "center": [20.0 + 20 * (index % 10), 20.0 + 20 * (index // 10)],
                    "polygon": [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0]],
                }
                for index, name in enumerate(announced)
            ],
            "excluded_objects": self.excluded.copy(),
            "current_object": left[0] if left and self.sim.is_active() else None,
        }

    @staticmethod
    def _gcode_value(parameter: str, name: str) -> float:
        if not parameter.startswith(name):
            raise ValueError("Unexpected G-code parameter")
        value = float(parameter[1:])
        if not math.isfinite(value):
            raise ValueError("Non-finite G-code parameter")
        return value

    def _move(self, target: str) -> None:
        axis = target[0]
        index = "XYZE".index(axis)
        value = self._gcode_value(target, axis)
        absolute = self.absolute_coordinates
        if axis == "E":
            absolute = absolute and self.absolute_extrude
            value *= self.extrude_factor
        new_position = value + (
            self.origin[index] if absolute else self.position[index]
        )
        if axis == "E":
            if not self.status()["extruder"]["can_extrude"]:
                raise ValueError("Extrude below minimum temp")
            if (
                abs(new_position - self.position[index])
                > self.max_extrude_only_distance
            ):
                raise ValueError("Extrude only move too long")
        else:
            if axis.lower() not in self.homed_axes:
                raise ValueError("Must home axis first")
            if not self.axis_minimum[index] <= new_position <= self.axis_maximum[index]:
                raise ValueError("Move out of range")
        self.position[index] = new_position

    def _announce(self, action: str, job: dict[str, Any] | None) -> None:
        if self.keeps_history and job is not None:
            self.history_events.append({"action": action, "job": job})

    def _record_history(self, status: str) -> None:
        """End the open history job. Moonraker ends each one only once."""
        if not self._job_open:
            return
        crashed = status == "interrupted"
        if crashed and self.legacy_history:
            status = "in_progress"
        job = self._history_job(status)
        if not crashed:
            job |= {
                "filament_used": self.sim.filament_used(),
                "print_duration": self._printed(),
                "total_duration": self.sim.elapsed(),
                "end_time": self._clock(),
            }
        self._job_open = False
        self._job_id += 1
        self.history.insert(0, job)
        self._announce("finished", job)

    def _history_job(self, status: str) -> dict[str, Any]:
        """A history job with the numbers it is stored with when a print starts."""
        spools = {
            "provider": "spoolman",
            "name": "spool_ids",
            "value": list(self._job_spool_ids),
            "description": "Spool IDs used",
            "units": None,
        }
        content = self.file_contents.get(self.sim.filename)
        return {
            "job_id": f"{self._job_id + 1:06X}",
            "exists": True,
            "user": "No User",
            "filename": self.sim.filename,
            "status": status,
            "filament_used": 0.0,
            "print_duration": 0.0,
            "total_duration": 0.0,
            "start_time": self._job_started_at,
            "end_time": None,
            "metadata": _file_metadata(content) if content else {},
            "auxiliary_data": [spools] if self._job_spool_ids else [],
        }

    def active_history_job(self) -> dict[str, Any] | None:
        if not self.keeps_history or not self._job_open:
            return None
        return self._history_job("in_progress")

    def _tool_readings(self, active: bool) -> dict[str, dict[str, float | bool]]:
        if self.profile is not None:
            return self.profile.readings(self.active_extruder)
        target = self.heater_targets.get("extruder", 210.0 if active else 0.0)
        readings = {"extruder": tool_reading(max(target, 25.0), target)}
        if self.has_fan:
            speed = (
                self.fan_speed
                if self.fan_speed is not None
                else (0.6 if active else 0.0)
            )
            readings["fan"] = {"speed": speed}
        return readings

    def status(
        self, objects: Mapping[str, list[str] | None] | None = None
    ) -> dict[str, Any]:
        """Current Moonraker ``printer.objects`` snapshot.

        Latches ``printing`` -> ``complete`` once progress reaches 1.0; this is
        the only place the terminal transition happens, so it fires from both the
        HTTP query and the WS push path.
        """
        was_printing = self.sim.state == "printing"
        progress = self.sim.progress()
        if was_printing and self.sim.state == "complete":
            self._record_history("completed")
        elapsed = self.sim.elapsed()
        file_position, file_size = self._file_position(progress)

        filament_used = self.sim.filament_used()
        active = self.sim.is_active()
        cancelled = self.sim.state == "cancelled"
        bed_target = self.heater_targets.get("heater_bed", 60.0 if active else 0.0)
        gcode_position = [
            position - origin
            for position, origin in zip(self.position, self.origin, strict=True)
        ]
        gcode_position[3] /= self.extrude_factor
        status = {
            "print_stats": {
                "state": self.sim.state,
                "filename": self.sim.filename,
                "print_duration": round(self._printed(), 2),
                "total_duration": round(elapsed, 2),
                "filament_used": filament_used,
                "message": self.sim.message,
            },
            "virtual_sdcard": {
                "progress": 0.0 if cancelled else progress,
                "file_position": 0 if cancelled else file_position,
                "file_size": 0 if cancelled else file_size,
            },
            "heater_bed": {
                "temperature": max(bed_target, 25.0),
                "target": bed_target,
            },
            **self._tool_readings(active),
            **{
                name: {"temperature": value}
                for name, value in self.chamber_temperatures.items()
            },
            "toolhead": {
                "position": self.position.copy(),
                "homed_axes": "xyz" if active else "".join(sorted(self.homed_axes)),
                "axis_minimum": self.axis_minimum.copy(),
                "axis_maximum": self.axis_maximum.copy(),
                "extruder": self.active_extruder,
            },
            "gcode_move": {
                "gcode_position": gcode_position,
                "absolute_coordinates": self.absolute_coordinates,
                "absolute_extrude": self.absolute_extrude,
                "speed_factor": self.speed_factor,
                "extrude_factor": self.extrude_factor,
            },
            "idle_timeout": {"state": self.idle_state},
            **(
                {"exclude_object": self._object_reading(self.objects)}
                if self.objects is not None
                else {}
            ),
            "webhooks": {
                "state": self.klipper_state.value,
                "state_message": self.klipper_message,
            },
            **self.station,
        }
        if objects is None:
            return status
        return {
            name: status.get(name, {})
            if fields is None
            else {field: status.get(name, {}).get(field) for field in fields}
            for name, fields in objects.items()
        }


def _add_controls(app: FastAPI, state: MockState) -> None:
    """What somebody at the machine does and sees, apart from Moonraker's own API."""

    def seen() -> dict[str, Any]:
        stats = state.status()["print_stats"]
        return {
            "received": state.received,
            "files": {
                name: sha256(content).hexdigest()
                for name, content in state.file_contents.items()
            },
            "state": stats["state"],
            "filename": stats["filename"],
        }

    @app.get("/emulator/seen")
    async def look() -> dict[str, Any]:
        return seen()

    @app.post("/emulator/tool")
    async def tool(index: int) -> dict[str, Any]:
        name = "extruder" if index == 0 else f"extruder{index}"
        if name not in state.status():
            raise HTTPException(422, "Tool not installed")
        state.active_extruder = name
        return seen()

    @app.post("/emulator/chamber")
    async def chamber(
        source: ChamberSource,
        temperature: float | None = Query(None, allow_inf_nan=False),
    ) -> dict[str, Any]:
        if temperature is None:
            state.chamber_temperatures.pop(source, None)
        else:
            state.chamber_temperatures[source] = temperature
        return seen()

    @app.post("/emulator/objects")
    async def objects(names: list[str], ignore_skips: bool = False) -> dict[str, Any]:
        state.objects = names
        state.ignore_skips = ignore_skips
        return seen()

    @app.post("/emulator/advance")
    async def advance(seconds: float) -> dict[str, Any]:
        state.advance(seconds)
        return seen()

    @app.post("/emulator/finish")
    async def finish() -> dict[str, Any]:
        state.advance(state.sim.total_seconds)
        return seen()

    @app.post("/emulator/fail")
    async def fail() -> dict[str, Any]:
        state.fail()
        return seen()

    @app.post("/emulator/pause")
    async def pause() -> dict[str, Any]:
        state.pause()
        return seen()

    @app.post("/emulator/resume")
    async def resume() -> dict[str, Any]:
        state.resume()
        return seen()

    @app.post("/emulator/cancel")
    async def cancel() -> dict[str, Any]:
        state.cancel()
        return seen()

    @app.post("/emulator/clear")
    async def clear() -> dict[str, Any]:
        state.sim.reset_file()
        return seen()

    @app.post("/emulator/start")
    async def start(filename: str) -> dict[str, Any]:
        state.start(filename)
        return seen()


def create_app(
    *,
    total_mm: float = 1200.0,
    total_seconds: float = 600.0,
    print_seconds: float = 5.0,
    api_key: Optional[str] = None,
    native_spoolman: bool = True,
    keeps_history: bool = True,
    history_total_jobs: int | float | None = None,
    moonraker_instance_id: str | None = None,
    uncertain_spoolman_use: bool = False,
    start_replies: Sequence[StartReply] = (),
    late_start_s: float = 0.0,
    macro_seconds: float = 0.0,
    cancel_clears_file: bool = False,
    report_faults: Collection[ReportFault] = (),
    spool_grams: Sequence[float] = (1000.0,),
    controls: bool = False,
    profile: str | None = None,
    objects: Sequence[str] | None = None,
    station: str | None = None,
) -> tuple[FastAPI, MockState]:
    """Build the mock app and return it with its mutable state (for assertions)."""
    state = MockState(
        total_mm=total_mm,
        total_seconds=total_seconds,
        print_seconds=print_seconds,
        api_key=api_key,
        native_spoolman=native_spoolman,
        keeps_history=keeps_history,
        moonraker_instance_id=moonraker_instance_id,
        uncertain_spoolman_use=uncertain_spoolman_use,
        start_replies=start_replies,
        late_start_s=late_start_s,
        macro_seconds=macro_seconds,
        cancel_clears_file=cancel_clears_file,
        report_faults=report_faults,
        spool_grams=spool_grams,
        controls=controls,
        profile=MoonrakerProfile(profile) if profile is not None else None,
        objects=objects,
        station=StationScene(station) if station is not None else None,
    )
    app = FastAPI()

    def refused(code: int, message: str) -> JSONResponse:
        """An answer that Moonraker gives for an error, whatever the endpoint."""
        return JSONResponse(
            {"error": {"code": code, "message": message}}, status_code=code
        )

    @app.middleware("http")
    async def moonraker_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        if (
            state.api_key
            and not request.url.path.startswith("/spoolman")
            and request.url.path not in state.without_key
            and request.headers.get("X-Api-Key") != state.api_key
        ):
            return refused(401, "Unauthorized")
        if not state.klipper_connected and request.url.path.startswith("/printer/"):
            return refused(503, _KLIPPER_AWAY)
        return await call_next(request)

    def ok(result: Any) -> JSONResponse:
        return JSONResponse({"result": result})

    def lost() -> Response:
        """End the connection inside the reply, so its sender learns nothing."""
        return Response(b"{", headers={"Content-Length": "64"})

    def not_found() -> JSONResponse:
        return refused(404, "Not Found")

    def in_use() -> JSONResponse:
        return refused(403, "File is loaded, the change is not permitted")

    if controls:
        _add_controls(app, state)

    # -- Moonraker HTTP -----------------------------------------------------

    @app.get("/printer/info")
    async def printer_info() -> JSONResponse:
        return ok(
            {
                "hostname": "mock-moonraker",
                "state": state.klipper_state.value,
                "state_message": state.klipper_message,
                "klipper_path": "/",
            }
        )

    @app.get("/server/info")
    async def server_info() -> JSONResponse:
        return ok(
            {
                "klippy_connected": state.klipper_connected,
                "klippy_state": state.klipper_state.value
                if state.klipper_connected
                else "disconnected",
                "components": [
                    "database",
                    *(["history"] if state.keeps_history else []),
                    *(["spoolman"] if state.native_spoolman else []),
                ],
                "failed_components": [],
            }
        )

    @app.get("/server/database/item")
    async def database_item(namespace: str, key: str | None = None) -> JSONResponse:
        """One item, or the whole namespace without a key; 404 for an unwritten one."""
        written: dict[str, dict[str, Any] | None] = {
            "moonraker": {"instance_id": state.moonraker_instance_id}
            if state.moonraker_instance_id is not None
            else None,
            "lane_data": state.lane_data,
        }
        if namespace == "lane_data":
            state.lane_reads += 1
        items = written.get(namespace)
        if items is None or (key is not None and key not in items):
            return not_found()
        value = items if key is None else items[key]
        return ok({"namespace": namespace, "key": key, "value": value})

    @app.get("/server/config")
    async def server_config() -> JSONResponse:
        return ok({"config": {}})

    @app.get("/printer/objects/list")
    async def objects_list() -> JSONResponse:
        return ok({"objects": sorted(state.status())})

    @app.get("/printer/objects/query")
    async def query(request: Request) -> JSONResponse:
        params = request.query_params
        if "configfile" in params:
            return ok({"status": {"configfile": {"config": {}, "settings": {}}}})
        objects = {
            name: fields.split(",") if fields else None
            for name, fields in params.items()
        }
        return ok({"status": state.status(objects if params else None)})

    @app.get("/server/files/list")
    async def files_list(root: str = "gcodes") -> JSONResponse:
        if root == "config":
            return ok(
                [{"path": path, **config_entry(path)} for path in state.config_files]
            )
        return ok(state.files)

    def config_entry(path: str) -> dict:
        return {
            "size": len(state.config_files[path]),
            "modified": 1700000000.0,
            "permissions": "r"
            if (state.config_read_only or path in state.config_read_only_files)
            else "rw",
        }

    @app.get("/server/files/roots")
    async def file_roots() -> JSONResponse:
        return ok(
            [
                {"name": "gcodes", "permissions": "rw"},
                {
                    "name": "config",
                    "permissions": "r" if state.config_read_only else "rw",
                },
            ]
        )

    @app.get("/server/files/directory")
    async def directory(path: str) -> JSONResponse:
        parent = path.removeprefix("config").lstrip("/")
        return ok(
            {
                "files": [
                    {"filename": name.rsplit("/", 1)[-1], **config_entry(name)}
                    for name in state.config_files
                    if name.rpartition("/")[0] == parent
                ]
            }
        )

    @app.get("/server/files/config/{path:path}")
    async def config_download(path: str) -> Response:
        if path not in state.config_files:
            return Response(status_code=404)
        return Response(state.config_files[path], media_type="application/octet-stream")

    @app.get("/server/files/gcodes/{remote:path}")
    async def download_file(
        remote: str, requested: str | None = Header(None, alias="Range")
    ) -> Response:
        content = state.file_contents.get(remote)
        if content is None:
            return not_found()
        if requested is not None:
            first, _, last = requested.removeprefix("bytes=").partition("-")
            start, end = int(first), min(int(last) + 1, len(content))
            if start >= len(content):
                return Response(status_code=416)
            return Response(
                content[start:end],
                status_code=206,
                media_type="application/octet-stream",
                headers={"Content-Range": f"bytes {start}-{end - 1}/{len(content)}"},
            )
        return Response(content, media_type="application/octet-stream")

    @app.delete("/server/files/gcodes/{remote:path}")
    async def delete_file(remote: str) -> JSONResponse:
        if state.refuses_change(remote):
            state.receive("refused delete", remote)
            return in_use()
        state.receive("delete", remote)
        state.file_contents.pop(remote, None)
        state.files = [f for f in state.files if f["path"] != remote]
        return ok({"item": {"path": remote, "root": "gcodes"}, "action": "delete_file"})

    @app.post("/server/files/upload")
    async def upload(request: Request) -> JSONResponse:
        form = await request.form()
        upload_file = form["file"]
        if form.get("root") == "config":
            if not isinstance(upload_file, UploadFile) or not upload_file.filename:
                return JSONResponse({"error": "invalid upload"}, status_code=400)
            path = "/".join(
                filter(None, (str(form.get("path", "")), upload_file.filename))
            )
            if path not in state.config_files:
                return JSONResponse(
                    {"error": "missing config fixture"}, status_code=404
                )
            if config_entry(path)["permissions"] != "rw":
                return JSONResponse({"error": "read-only file"}, status_code=403)
            content = await upload_file.read()
            if form.get("checksum") != sha256(content).hexdigest() or "print" in form:
                return JSONResponse({"error": "invalid config fields"}, status_code=422)
            state.config_files[path] = content
            if state.config_save_unconfirmed:
                return JSONResponse(
                    {"error": "simulated lost acknowledgement"}, status_code=500
                )
            return JSONResponse(
                {"result": {"item": {"root": "config", "path": path}}}, status_code=201
            )
        if isinstance(upload_file, UploadFile):
            name = upload_file.filename or "upload.gcode"
            if state.refuses_change(name):
                state.receive("refused upload", name)
                return in_use()
            state.store(name, await upload_file.read())
        else:
            name = "upload.gcode"
            state.store(name, b"")
        state.receive("upload", name)
        asked = str(form.get("print", "")).lower() in ("true", "1", "yes")
        started = (
            asked
            and state.klipper_state is KlipperState.READY
            and not state.refuses_start()
        )
        if started:
            state.receive("start", name)
            state.start(name)
        return JSONResponse(
            {
                "item": {"path": name, "root": "gcodes"},
                "print_started": started,
                "print_queued": False,
                "action": "create_file",
            },
            status_code=201,
        )

    @app.post("/printer/print/start")
    async def print_start(filename: str = "") -> Response:
        if state.klipper_state is not KlipperState.READY:
            state.receive("refused start", filename)
            return refused(400, state.klipper_message)
        if state.refuses_start():
            state.receive("refused start", filename)
            return refused(400, "SD busy")
        state.receive("start", filename)
        reply = state.start_replies.pop(0) if state.start_replies else StartReply.OK
        if reply is StartReply.LOST_BEFORE_START:
            return lost()
        state.start(filename)
        if reply is StartReply.LOST_AFTER_START:
            return lost()
        if reply is StartReply.REFUSED_AFTER_START:
            return refused(400, "No answer from the firmware")
        if reply is StartReply.LATE:
            await asyncio.sleep(state.late_start_s)
        return ok("ok")

    @app.post("/printer/print/pause")
    async def print_pause() -> JSONResponse:
        """Klipper pauses first, and answers when the head is parked."""
        state.receive("pause")
        if state.klipper_state is not KlipperState.READY:
            return refused(400, state.klipper_message)
        state.pause()
        await asyncio.sleep(state.macro_seconds)
        return ok("ok")

    @app.post("/printer/print/resume")
    async def print_resume() -> JSONResponse:
        state.receive("resume")
        if state.klipper_state is not KlipperState.READY:
            return refused(400, state.klipper_message)
        await asyncio.sleep(state.macro_seconds)
        state.resume()
        return ok("ok")

    @app.post("/printer/print/cancel")
    async def print_cancel() -> JSONResponse:
        state.receive("cancel")
        if state.klipper_state is not KlipperState.READY:
            return refused(400, state.klipper_message)
        await asyncio.sleep(state.macro_seconds)
        state.cancel()
        return ok("ok")

    @app.post("/printer/emergency_stop")
    async def emergency_stop() -> JSONResponse:
        state.receive("emergency_stop")
        state.emergency_stop()
        return ok("ok")

    @app.post("/printer/gcode/script")
    async def gcode_script(script: str) -> JSONResponse:
        state.receive(f"script {script}")
        try:
            state.run_gcode(script)
        except ValueError as exc:
            return refused(400, str(exc))
        return ok("ok")

    @app.get("/server/spoolman/spool_id")
    async def spoolman_spool_id() -> JSONResponse:
        if not state.native_spoolman:
            return not_found()
        return ok({"spool_id": state.active_spool_id})

    @app.post("/server/spoolman/spool_id")
    async def set_spoolman_spool_id(request: Request) -> JSONResponse:
        if not state.native_spoolman:
            return not_found()
        body = await request.json()
        spool_id = body.get("spool_id") if isinstance(body, dict) else None
        if spool_id is not None and (
            type(spool_id) is not int or spool_id not in state.spools
        ):
            return refused(400, "Unknown spool")
        state.set_active_spool(spool_id)
        return ok({"spool_id": state.active_spool_id})

    @app.get("/server/spoolman/status")
    async def spoolman_status() -> JSONResponse:
        if not state.native_spoolman:
            return not_found()
        return ok(
            {
                "spoolman_connected": True,
                "spool_id": state.active_spool_id,
                "pending_reports": [],
            }
        )

    @app.get("/server/webcams/list")
    async def webcams_list() -> JSONResponse:
        return ok({"webcams": state.webcams})

    @app.get("/server/gcode_store")
    async def gcode_store() -> JSONResponse:
        """The lines of the console, which this printer does not keep."""
        return ok({"gcode_store": []})

    @app.get("/server/temperature_store")
    async def temperature_store() -> JSONResponse:
        """The heater samples kept so far. This printer keeps only its last one."""
        heaters = state.status({"extruder": None, "heater_bed": None})
        return ok(
            {
                name: {
                    "temperatures": [heater["temperature"]],
                    "targets": [heater["target"]],
                }
                for name, heater in heaters.items()
            }
        )

    @app.get("/server/history/list")
    async def history_list(
        limit: int = 50, order: str = "desc", since: float | None = None
    ) -> JSONResponse:
        if not state.keeps_history:
            return not_found()
        # Moonraker lists newest first unless asked otherwise, and ``since``
        # keeps only runs that started after it.
        active = state.active_history_job()
        history = state.history if active is None else [active, *state.history]
        jobs = [job for job in history if since is None or job["start_time"] > since]
        if order == "asc":
            jobs.reverse()
        return ok({"count": len(jobs), "jobs": jobs[:limit]})

    @app.get("/server/history/totals")
    async def history_totals() -> JSONResponse:
        if not state.keeps_history:
            return not_found()
        total = len(state.history) if history_total_jobs is None else history_total_jobs
        return ok({"job_totals": {"total_jobs": total}})

    # -- Moonraker WebSocket ------------------------------------------------

    @app.websocket("/websocket")
    async def websocket(ws: WebSocket) -> None:
        await ws.accept()
        authenticated = state.api_key is None

        subscribed: dict[str, list[str] | None] | None = None
        known: dict[str, dict[str, Any]] = {}

        async def pusher(losses: int, klipper_announced: bool) -> None:
            nonlocal subscribed, known
            restarts = state.moonraker_restarts
            shutdown_announced = state.klipper_state is KlipperState.SHUTDOWN
            heard = len(state.history_events)
            feed = ReportFeed(state.report_faults)
            last: tuple[Any, dict[str, Any]] | None = None

            async def notify(method: str, *params: Any) -> None:
                await ws.send_json(
                    {"jsonrpc": "2.0", "method": method, "params": list(params)}
                )

            while True:
                await asyncio.sleep(PUSH_INTERVAL_S)
                try:
                    if state.moonraker_restarts != restarts:
                        await ws.close(1001)
                        return
                    if state.klipper_losses != losses:
                        losses = state.klipper_losses
                        subscribed, klipper_announced = None, False
                        shutdown_announced = False
                        await notify("notify_klippy_disconnected")
                    if state.klipper_connected and not klipper_announced:
                        klipper_announced = True
                        await notify("notify_klippy_ready")
                    reports = []
                    if subscribed is not None:
                        reports = feed.deliver(
                            (state.status(subscribed), time.monotonic())
                        )
                    events = state.history_events[heard:]
                    heard += len(events)
                    for report in reports:
                        status, made_at = report
                        if last is None or last[0] is not report:
                            last = (report, _changes(status, known))
                            known = deepcopy(status)
                        if last[1]:
                            await notify("notify_status_update", last[1], made_at)
                    if (
                        state.klipper_state is KlipperState.SHUTDOWN
                        and not shutdown_announced
                    ):
                        shutdown_announced = True
                        await notify("notify_klippy_shutdown")
                    for event in events:
                        await notify("notify_history_changed", event)
                except Exception:
                    return

        push_task: Optional[asyncio.Task] = None
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if msg.get("method") == "server.connection.identify":
                    supplied_key = (msg.get("params") or {}).get("api_key")
                    if state.api_key and supplied_key != state.api_key:
                        await ws.send_text(
                            json.dumps(
                                {
                                    "jsonrpc": "2.0",
                                    "id": msg.get("id"),
                                    "error": {"code": 401, "message": "Unauthorized"},
                                }
                            )
                        )
                        continue
                    authenticated = True
                    await ws.send_text(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "id": msg.get("id"),
                                "result": {"connection_id": 1},
                            }
                        )
                    )
                    continue
                if msg.get("method") == "printer.objects.subscribe":
                    if not authenticated:
                        await ws.send_text(
                            json.dumps(
                                {
                                    "jsonrpc": "2.0",
                                    "id": msg.get("id"),
                                    "error": {"code": 401, "message": "Unauthorized"},
                                }
                            )
                        )
                        continue
                    if push_task is None:
                        push_task = asyncio.create_task(
                            pusher(state.klipper_losses, state.klipper_connected)
                        )
                    if not state.klipper_connected:
                        await ws.send_json(
                            {
                                "jsonrpc": "2.0",
                                "id": msg.get("id"),
                                "error": {"code": 503, "message": _KLIPPER_AWAY},
                            }
                        )
                        continue
                    subscribed = msg["params"]["objects"]
                    initial = state.status(subscribed)
                    known = deepcopy(initial)
                    await ws.send_json(
                        {
                            "jsonrpc": "2.0",
                            "id": msg.get("id"),
                            "result": {
                                "status": initial,
                                "eventtime": time.monotonic(),
                            },
                        }
                    )
        except WebSocketDisconnect:
            pass
        finally:
            if push_task is not None:
                push_task.cancel()

    # -- Spoolman (mounted at /spoolman -> client appends /api/v1) -----------

    spool_app = FastAPI()

    @spool_app.get("/api/v1/info")
    async def spool_info() -> dict:
        return {"version": "mock-spoolman-1.0"}

    @spool_app.get("/api/v1/vendor")
    async def spool_vendors() -> list:
        return [{"id": 1, "name": "MockVendor"}]

    @spool_app.get("/api/v1/filament")
    async def spool_filaments() -> list:
        return [s["filament"] for s in state.spools.values()]

    @spool_app.get("/api/v1/spool")
    async def spool_list(allow_archived: bool = False) -> list:
        return [
            s for s in state.spools.values() if allow_archived or not s.get("archived")
        ]

    @spool_app.get("/api/v1/spool/{spool_id}")
    async def spool_get(spool_id: int) -> Any:
        spool = state.spools.get(spool_id)
        if spool is None:
            return JSONResponse({"message": "not found"}, status_code=404)
        return spool

    @spool_app.put("/api/v1/spool/{spool_id}/use")
    async def spool_use(spool_id: int, body: dict) -> Any:
        spool = state.spools.get(spool_id)
        if spool is None:
            return JSONResponse({"message": "not found"}, status_code=404)
        used = float(body.get("use_weight", 0.0))
        spool["remaining_weight"] = round(spool["remaining_weight"] - used, 4)
        spool["used_weight"] = round(spool.get("used_weight", 0.0) + used, 4)
        state.spoolman_use_count += 1
        if state.uncertain_spoolman_use:
            state.uncertain_spoolman_use = False
            return JSONResponse({"message": "use receipt unavailable"}, status_code=503)
        return spool

    @spool_app.get("/api/v1/setting/active_spool")
    async def active_spool() -> dict:
        # Preserve the legacy fake response. Ownership comes from Moonraker.
        return {"value": None}

    app.mount("/spoolman", spool_app)
    return app, state


def main() -> None:
    parser = argparse.ArgumentParser(description="Mock Moonraker + Spoolman service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7125)
    parser.add_argument("--total-mm", type=float, default=1200.0)
    parser.add_argument("--total-seconds", type=float, default=600.0)
    parser.add_argument("--print-seconds", type=float, default=5.0)
    parser.add_argument("--api-key", default=None)
    parser.add_argument("--profile", choices=list(MoonrakerProfile))
    parser.add_argument(
        "--station",
        choices=list(StationScene),
        help="The material station the printer has, with what its slots hold.",
    )
    parser.add_argument("--no-native-spoolman", action="store_true")
    parser.add_argument(
        "--no-history",
        action="store_true",
        help="Serve no print history, as a Moonraker without that component does.",
    )
    parser.add_argument("--moonraker-instance-id", default=None)
    parser.add_argument("--uncertain-spoolman-use", action="store_true")
    parser.add_argument(
        "--start-reply",
        action="append",
        default=[],
        type=StartReply,
        choices=list(StartReply),
        help="What the next start does and answers. Repeat for the ones after it.",
    )
    parser.add_argument(
        "--late-start-seconds",
        type=float,
        default=0.0,
        help="How long a late start waits before it answers.",
    )
    parser.add_argument(
        "--macro-seconds",
        type=float,
        default=0.0,
        help="How long pause, resume and cancel take to answer, as slow macros do.",
    )
    parser.add_argument(
        "--report-fault",
        action="append",
        default=[],
        type=ReportFault,
        choices=list(ReportFault),
        help="How status reports reach a subscriber. Repeat to combine.",
    )
    parser.add_argument(
        "--spool-grams",
        action="append",
        default=[],
        type=float,
        help="Filament left on the next spool. Repeat for more; one full spool if absent.",
    )
    parser.add_argument(
        "--controls",
        action="store_true",
        help="Serve what somebody at the machine does and sees under /emulator/.",
    )
    parser.add_argument(
        "--benches",
        type=int,
        default=1,
        help="How many printers to serve. The second one is under /bench-2.",
    )
    parser.add_argument(
        "--log-requests",
        action="store_true",
        help="Print every request received, so a caller can prove what never arrived.",
    )
    parser.add_argument(
        "--camera",
        action="store_true",
        help="Serve a webcam that draws the print. Needs the testkit-camera extra.",
    )
    parser.add_argument(
        "--gcode", type=Path, help="Store this file and start printing it."
    )
    args = parser.parse_args()

    import uvicorn

    def bench(number: int) -> FastAPI:
        instance = args.moonraker_instance_id
        if instance is not None and number > 1:
            instance = sha256(f"{instance} {number}".encode()).hexdigest()[:32]
        printer, state = create_app(
            total_mm=args.total_mm,
            total_seconds=args.total_seconds,
            print_seconds=args.print_seconds,
            api_key=args.api_key,
            native_spoolman=not args.no_native_spoolman,
            keeps_history=not args.no_history,
            moonraker_instance_id=instance,
            uncertain_spoolman_use=args.uncertain_spoolman_use,
            start_replies=args.start_reply,
            late_start_s=args.late_start_seconds,
            macro_seconds=args.macro_seconds,
            report_faults=args.report_fault,
            spool_grams=args.spool_grams or (1000.0,),
            controls=args.controls,
            profile=args.profile,
            station=args.station,
        )
        if args.camera:
            from .mock_camera import add_camera

            add_camera(printer, state)
        if args.gcode is not None:
            state.store(args.gcode.name, args.gcode.read_bytes())
            state.start(args.gcode.name)
        return printer

    app = bench(1)
    for number in range(2, args.benches + 1):
        app.mount(f"/bench-{number}", bench(number))
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        # Report the OS-assigned port to test callers without an access log.
        log_level="info" if args.port == 0 or args.log_requests else "warning",
        access_log=args.port != 0,
    )


if __name__ == "__main__":
    main()
