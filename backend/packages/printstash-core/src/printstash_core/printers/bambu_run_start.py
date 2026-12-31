"""Tell the run a Bambu printer shows from one it has only accepted.

The printer names the next run before it begins it, in the ``project_file``
answer and on some models in its status. The state, the progress and the error
code still belong to the previous run then.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlparse

from .bambu_answers import ACTIVE_STATES, IDLE_STATES
from .models import telemetry_counter, telemetry_number

_IDS = ("subtask_id", "task_id")
_TITLE = "subtask_name"
_NAMES = (*_IDS, _TITLE, "project_id", "profile_id", "gcode_file")
_UNASSIGNED = frozenset({"", "0"})
_PRINTING = frozenset({"running", "pause"})
_RESULTS = frozenset({"finish", "failed"})
_START_FAILED = 0x05004008
_UNREADABLE_FILE = 0x05004003
_NEVER_BEGAN = frozenset({str(_START_FAILED), str(_UNREADABLE_FILE)})
_POSITION = ("mc_percent", "layer_num", "total_layer_num", "mc_remaining_time")
_PROJECT = ".3mf"
_EXTRACTED_PLATE = re.compile(r"(?:^|/)Metadata/plate_(\d+)\.gcode$")


@dataclass(frozen=True)
class ShownRun:
    """A report about the run the printer shows, and where that run's file is.

    ``seen_to_begin`` is false while this connection has only seen the run over.
    The state can then belong to the run before it.

    ``first_layer`` is the first layer of a run this connection saw begin: 0
    until it prints one, and None for a run that was already under way. A new
    print starts at the first, and one resumed after a power cut further on.
    ``over_at_once`` marks a run that ended without the printer leaving its rest.
    """

    report: dict[str, Any]
    artifact_path: str | None = None
    seen_to_begin: bool = True
    first_layer: int | None = None
    over_at_once: bool = False


def extracted_plate(path: object) -> int | None:
    """The plate a printer took out of a project, from where it keeps its G-code."""
    found = _EXTRACTED_PLATE.search(path) if isinstance(path, str) else None
    return telemetry_counter(found[1]) if found is not None else None


def run_facts(report: Mapping[str, Any]) -> dict[str, int]:
    """When the current run began and the plate it prints, as far as it says.

    ``run_started_at`` is the printer's own start in epoch seconds. Unlike
    ``task_id``, which is 0 for plain G-code started on the LAN, it differs
    between two runs of the same file.
    """
    facts: dict[str, int] = {}
    started = telemetry_number(report.get("gcode_start_time"))
    if started is not None and started > 0 and started.is_integer():
        facts["run_started_at"] = int(started)
    plate = extracted_plate(report.get("gcode_file"))
    if plate is not None:
        facts["external_plate_index"] = plate
    return facts


def _names(report: Mapping[str, Any]) -> dict[str, str]:
    return {
        name: str(value) for name in _NAMES if (value := report.get(name)) is not None
    }


def _unnamed(report: Mapping[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in report.items() if name not in _NAMES}


def _contradict(one: Mapping[str, str], other: Mapping[str, str]) -> bool:
    """Whether both name a run and they are not the same one."""
    return any(
        one.get(name, "") not in _UNASSIGNED
        and other.get(name, "") not in _UNASSIGNED
        and one[name] != other[name]
        for name in (*_IDS, _TITLE)
    )


def _same_ids(one: Mapping[str, str], other: Mapping[str, str]) -> bool:
    return not _contradict(one, other) and any(
        one.get(name, "") not in _UNASSIGNED and one.get(name) == other.get(name)
        for name in _IDS
    )


def _file_title(name: str) -> str:
    return PurePosixPath(name).name.removesuffix(_PROJECT).removesuffix(".gcode")


def _prints_another_file(
    names: Mapping[str, str], accepted: Mapping[str, str], path: str | None
) -> bool:
    """Whether a run named only by its project file is not the accepted one."""
    file, title = names.get("gcode_file", ""), accepted.get(_TITLE)
    if (
        not file.endswith(_PROJECT)
        or not title
        or any(names.get(name, "") not in _UNASSIGNED for name in (*_IDS, _TITLE))
    ):
        return False
    return _file_title(file) not in {_file_title(name) for name in (title, path or "")}


def _failed_to_start(report: Mapping[str, Any]) -> bool:
    return str(report.get("print_error")) == str(_START_FAILED)


def _state(report: Mapping[str, Any]) -> str | None:
    reported = report.get("gcode_state")
    return None if reported in (None, "") else str(reported).lower()


def _path_on_card(address: object) -> str | None:
    """Where FTPS finds the file a request names, or None when it cannot."""
    if not address:
        return None
    parsed = urlparse(str(address))
    match parsed.scheme:
        case "" | "ftp" | "ftps":
            return str(address) if parsed.path else None
        case "file":
            path = PurePosixPath(parsed.path)
            return f"/cache/{path.name}" if path.parent.name == "cache" else None
        case _:
            return None


def _requested_path(request: Mapping[str, Any]) -> str | None:
    places = (
        _path_on_card(request.get(name)) for name in ("url", "file", "gcode_file")
    )
    return next((place for place in places if place is not None), None)


def _refused(answer: Mapping[str, Any]) -> bool:
    result, code = answer.get("result"), answer.get("err_code")
    return (code is not None and str(code) not in _UNASSIGNED) or (
        result is not None and str(result).lower() != "success"
    )


class RunStart:
    """Follow one connection's reports and hold back the run that has not begun.

    A run begins when the printer leaves a resting state. One that ends without
    ever printing is reported as failed, also when the printer says ``FINISH``.
    So is one first seen over with the code of a start that failed, and an
    accepted one when such a code appears while the printer still rests.
    Reports can come from two threads.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: str | None = None
        self._shown: dict[str, str] = {}
        self._next: dict[str, str] | None = None
        self._next_path: str | None = None
        self._printed = True
        self._followed = False
        self._error: str | None = None
        self._rest_layer: int | None = None
        self._first_layer: int | None = None

    def follow(self, report: dict[str, Any]) -> ShownRun:
        with self._lock:
            state = _state(report)
            requested = report.get("command") == "project_file"
            if requested and state is None:
                return self._request(report)
            path = _requested_path(report) if requested else None
            if state is None:
                state = self._state
            error, self._error = (
                self._error,
                str(report.get("print_error", self._error)),
            )
            if state in ACTIVE_STATES:
                return self._active(report, state, path)
            gave_up = self._error != error and self._error in _NEVER_BEGAN
            return self._resting(report, state, path, gave_up=gave_up)

    def _request(self, request: Mapping[str, Any]) -> ShownRun:
        names, path = _names(request), _requested_path(request)
        rest = _unnamed(request)
        if _refused(request):
            return ShownRun(rest)
        if self._state in ACTIVE_STATES:
            return ShownRun(rest, path if _same_ids(self._shown, names) else None)
        self._next, self._next_path = names, path
        return ShownRun(rest)

    def _active(self, report: dict[str, Any], state: str, path: str | None) -> ShownRun:
        self._followed = True
        if self._state not in ACTIVE_STATES:
            self._first_layer = 0 if self._state in IDLE_STATES else None
            report, path = self._begin(report, path)
        if state in _PRINTING:
            self._reach(telemetry_counter(report.get("layer_num")))
        self._printed = self._printed or state in _PRINTING
        self._state = state
        self._shown |= _names(report)
        return ShownRun(report, path, first_layer=self._first_layer)

    def _reach(self, layer: int | None) -> None:
        """Take the first layer that is not left over from before the run."""
        if layer is None or self._first_layer != 0:
            return
        if layer != self._rest_layer:
            self._first_layer = layer
            self._rest_layer = 0

    def _begin(
        self, report: dict[str, Any], path: str | None
    ) -> tuple[dict[str, Any], str | None]:
        """Give a run that begins the names it was accepted with."""
        accepted, accepted_path = self._next, self._next_path
        self._next = self._next_path = None
        self._shown = {}
        self._printed = False
        self._followed = True
        names = _names(report)
        if (
            accepted is None
            or _contradict(accepted, names)
            or _prints_another_file(names, accepted, accepted_path)
        ):
            return report, path
        missing = {
            name: value
            for name, value in accepted.items()
            if names.get(name, "") in _UNASSIGNED
        }
        return {**report, **missing}, path or accepted_path

    def _resting(
        self,
        report: dict[str, Any],
        state: str | None,
        path: str | None,
        *,
        gave_up: bool,
    ) -> ShownRun:
        rested = self._state in IDLE_STATES
        ended = state in _RESULTS and self._state != state
        self._rest_layer = telemetry_counter(report.get("layer_num", self._rest_layer))
        names_next = rested and self._names_next(report)
        if names_next:
            self._name_next(_names(report))
        if rested and not ended and gave_up and self._next is not None:
            self._state = state
            return self._give_up(report, self._next)
        if names_next and not ended:
            self._state = state
            return self._over(_unnamed(report))
        over_at_once = False
        if (
            rested
            and ended
            and self._next is not None
            and not _contradict(self._next, _names(report))
        ):
            report, path = self._begin(report, path)
            over_at_once = True
        self._state = state
        self._shown |= _names(report)
        return self._over(report, path, over_at_once=over_at_once)

    def _give_up(self, report: dict[str, Any], names: dict[str, str]) -> ShownRun:
        """Tell the end of the accepted run while the printer shows the last one."""
        path = self._next_path
        self._next = self._next_path = None
        rest = {
            name: value
            for name, value in _unnamed(report).items()
            if name not in _POSITION
        }
        return ShownRun(
            {**rest, **names, "gcode_state": "FAILED"}, path, over_at_once=True
        )

    def _name_next(self, names: dict[str, str]) -> None:
        if self._next is None or _contradict(self._next, names):
            self._next, self._next_path = names, None
        else:
            self._next |= names

    def _names_next(self, report: Mapping[str, Any]) -> bool:
        """Whether a resting printer names a run other than the one it shows."""
        names = _names(report)
        identity = {name: names[name] for name in (*_IDS, _TITLE) if name in names}
        if not identity:
            return self._next is not None and bool(names)
        return any(
            value not in _UNASSIGNED and self._shown.get(name, value) != value
            for name, value in identity.items()
        )

    def _over(
        self,
        report: dict[str, Any],
        path: str | None = None,
        *,
        over_at_once: bool = False,
    ) -> ShownRun:
        if not self._followed and _failed_to_start(report):
            self._printed = False
        if not self._printed and _state(report) == "finish":
            report = {**report, "gcode_state": "FAILED"}
        return ShownRun(
            report,
            path,
            self._followed or self._state not in _RESULTS,
            over_at_once=over_at_once,
        )
