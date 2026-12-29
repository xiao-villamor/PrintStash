"""What a Bambu printer reports while a job goes from start to end.

The order, the fields and the values left over from the previous job follow
published recordings, listed in ``docs/provider-support.md``. Every value here
is invented. A test calls the events of one job in order and reads ``reports``,
or connects the emulated MQTT client, which then hears each one.

The two families differ in what a report carries. A P1 or A1 sends one full
report when asked and then only what changed. An X1, P2 or H2 repeats everything
in each report, with every old value that nothing has replaced yet.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

CANCELLED = 0x0300400C
START_FAILED = 0x05004008
UNREADABLE_FILE = 0x05004003
NOT_SIGNED = 0x05024007
UNRELATED = 0x0700400A


class Reporting(Enum):
    """How much of its state a family puts in each report."""

    CHANGES = "changes"
    EVERYTHING = "everything"


@dataclass(frozen=True)
class SentJob:
    """One job as its ``project_file`` names it. A LAN slicer sends IDs of 0."""

    name: str
    run_id: str = "0"
    layers: int = 40
    project: str | None = None
    """The ID its prints share, or None for one of its own."""
    plate: int = 1

    @property
    def file(self) -> str:
        return f"{self.name}.gcode.3mf"

    def names(self) -> dict[str, str]:
        return {
            "subtask_id": self.run_id,
            "task_id": self.run_id,
            "project_id": self.project or self.run_id,
            "profile_id": "0",
            "subtask_name": self.name,
        }


@dataclass
class BambuRun:
    """A printer that shows how ``previous`` ended and receives other jobs."""

    reporting: Reporting
    previous: SentJob
    ended: str = "FINISH"
    code: int = 0
    functions: str | None = None
    """The ``fun`` field, which carries Developer Mode, or None if not reported."""
    reports: list[dict[str, Any]] = field(default_factory=list)
    listeners: list[Callable[[dict[str, Any]], None]] = field(default_factory=list)

    def __post_init__(self) -> None:
        finished = self.ended == "FINISH"
        self._values: dict[str, Any] = {
            "gcode_state": self.ended,
            "print_error": self.code,
            "mc_percent": 100 if finished else 0,
            "layer_num": self.previous.layers if finished else 3,
            "total_layer_num": self.previous.layers,
            "gcode_file": self._file(self.previous, ended=True),
            "stg_cur": 255 if self._sends_changes else -1,
            "hms": [],
            **self.previous.names(),
        }
        if self.functions is not None:
            self._values["fun"] = self.functions
        self._job = self.previous
        self.full()

    @property
    def _sends_changes(self) -> bool:
        return self.reporting is Reporting.CHANGES

    def _file(self, job: SentJob, *, ended: bool = False) -> str:
        if self._sends_changes:
            return "" if ended else job.file
        return f"/data/Metadata/plate_{job.plate}.gcode"

    def _tell(self, **report: Any) -> None:
        self.reports.append({"print": report})
        for listener in tuple(self.listeners):
            listener(self.reports[-1])

    def full(self) -> None:
        """The answer to ``pushall``."""
        self._tell(command="push_status", msg=0, **self._values)

    def change(self, **changed: Any) -> None:
        self._values |= changed
        if self._sends_changes:
            self._tell(command="push_status", msg=1, **changed)
        else:
            self.full()

    @property
    def sent(self) -> SentJob:
        """The job the printer accepted last."""
        return self._job

    def accept(self, job: SentJob, *, url: str | None = None) -> None:
        """Answer ``project_file``. The previous job stays in every status."""
        self.answer(
            {
                "command": "project_file",
                "sequence_id": "1",
                "param": "Metadata/plate_1.gcode",
                "url": url or f"file:///sdcard/cache/{job.file}",
                **job.names(),
            }
        )

    def answer(self, request: Mapping[str, Any]) -> None:
        """Repeat a ``project_file`` with its result, as the printer does."""
        self._job = SentJob(request["subtask_name"], request["subtask_id"])
        self._tell(**request, result="success", reason="success")

    def name_next_job(self, job: SentJob) -> None:
        """An H2D shows the accepted job for minutes before it prepares it."""
        self._job = job
        self.change(**job.names())

    def prepare(self) -> None:
        fresh = {} if self._sends_changes else {"mc_percent": 0}
        self.change(
            gcode_state="PREPARE",
            gcode_file=self._file(self._job),
            **fresh,
            **self._job.names(),
        )

    def start_unannounced(self, job: SentJob) -> None:
        """A print chosen on the screen, which no ``project_file`` announces."""
        self._job = job
        self.prepare()

    def start_from_card(
        self, file: str, *, plate: int = 1, title: str | None = None
    ) -> None:
        """A file of the memory card, chosen on the screen.

        A P1 or A1 names only the file. An X2 or H2 first tells its address and
        then shows the project's title, or the file's name when it has none.
        """
        name = file.removesuffix(".3mf").removesuffix(".gcode")
        self._job = SentJob(name, plate=plate)
        shown = {
            **self._job.names(),
            "subtask_name": title or name,
            "gcode_file": self._file(self._job),
        }
        if self._sends_changes:
            shown |= {"subtask_name": file, "gcode_file": file}
        else:
            shown["task_id"] = "7"
            self._tell(
                command="project_file",
                sequence_id="0",
                param=f"Metadata/plate_{plate}.gcode",
                url=f"file:///media/usb0/cache/{file}",
                subtask_name="",
            )
        self.change(gcode_state="PREPARE", **shown)

    def start_naming_only_the_file(self, job: SentJob) -> None:
        """An A1 prepares a print with its file and leaves out the job name."""
        self._job = job
        self.change(gcode_state="PREPARE", gcode_file=self._file(job))

    def start_without_ids(self, job: SentJob) -> None:
        """A print chosen on the screen, whose IDs come some reports later."""
        self._job = job
        self.change(
            gcode_state="PREPARE",
            gcode_file=self._file(job),
            **{**job.names(), **SentJob(job.name).names()},
        )

    def name_ids(self) -> None:
        self.change(**self._job.names())

    def run(self) -> None:
        self.change(gcode_state="RUNNING", mc_percent=0, layer_num=0, stg_cur=0)
        self.change(total_layer_num=self._job.layers)

    def run_at_once(self) -> None:
        """An H2S skips PREPARE and still shows the old layer once."""
        self.change(gcode_state="RUNNING", mc_percent=0, **self._job.names())
        self.change(layer_num=0, total_layer_num=self._job.layers)

    def print_layers(self, percent: int) -> None:
        self.change(
            mc_percent=percent,
            layer_num=max(1, self._job.layers * percent // 100),
            mc_remaining_time=self._job.layers * (100 - percent) // 100,
        )

    def clear_code(self) -> None:
        self.change(print_error=0)

    def pause(self) -> None:
        self.change(gcode_state="PAUSE")

    def resume(self) -> None:
        self.change(gcode_state="RUNNING")

    def finish(self) -> None:
        self.change(
            gcode_state="FINISH",
            mc_percent=100,
            gcode_file=self._file(self._job, ended=True),
        )

    def fail(self, code: int = 0) -> None:
        self.change(
            gcode_state="FAILED",
            print_error=code or self._values["print_error"],
            gcode_file=self._file(self._job, ended=True),
        )

    def cancel(self) -> None:
        """Stopped by a person. Each family names the reason at another moment."""
        if self._sends_changes:
            self.change(print_error=CANCELLED)
            self.fail()
            self.change(print_error=0, mc_percent=0)
        else:
            self.fail()
            self.full()
            self.change(print_error=CANCELLED)

    def refuse_start(self) -> None:
        """Give up before printing: FINISH with the reason in a code."""
        self.change(gcode_state="FINISH", print_error=START_FAILED)

    def refuse_at_rest(self, code: int = START_FAILED) -> None:
        """Give up on an accepted job without leaving the last one's state."""
        self.change(print_error=code)

    def go_on_after_power_cut(
        self, layer: int, *, keeps_ids: bool = True, state: str = "RUNNING"
    ) -> None:
        """Take up the interrupted print where it was, under its file's name.

        A recording shows the new name. None shows whether the IDs survive.
        """
        job = SentJob(self._job.file, self._job.run_id if keeps_ids else "0")
        self.change(
            gcode_state=state,
            gcode_file=self._file(self._job),
            mc_percent=100 * layer // self._job.layers,
            layer_num=layer,
            total_layer_num=self._job.layers,
            mc_remaining_time=self._job.layers - layer,
            **job.names(),
        )

    def power_cycle(self) -> None:
        """Come back from a power cut with nothing left of the last job."""
        self._values |= {
            **SentJob("").names(),
            "gcode_state": "IDLE",
            "gcode_file": "",
            "print_error": 0,
            "mc_percent": 0,
            "layer_num": 0,
            "total_layer_num": 0,
        }
        self.full()
