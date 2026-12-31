"""Ways a printer's replies and reports can mislead whoever listens to it."""

from __future__ import annotations

from collections import deque
from collections.abc import Collection
from enum import StrEnum
from typing import Any

LATE_REPORTS = 6

Report = tuple[dict[str, Any], float]


class StartReply(StrEnum):
    """What one start command does, and what its sender learns about it."""

    OK = "ok"
    LOST_AFTER_START = "lost-after-start"
    LOST_BEFORE_START = "lost-before-start"
    LATE = "late"
    REFUSED_AFTER_START = "refused-after-start"


class ReportFault(StrEnum):
    """How status reports reach a subscriber. Several can apply at once.

    A late report waits behind ``LATE_REPORTS`` newer ones, which is a few seconds
    at the emulator's interval.
    """

    LATE = "late"
    REPEATED = "repeated"
    OUT_OF_ORDER = "out-of-order"


class ReportFeed:
    """Turns each new report of one subscription into the ones delivered for it.

    Late reports arrive :data:`LATE_REPORTS` pushes after they were made. Reports
    out of order arrive in pairs, the newer one first. A repeated report arrives
    twice in a row. The last state is never lost, because pushes go on after it.
    """

    def __init__(self, faults: Collection[ReportFault] = ()) -> None:
        self._faults = frozenset(faults)
        self._waiting: deque[Report] = deque()
        self._older: Report | None = None

    def deliver(self, report: Report) -> list[Report]:
        if ReportFault.LATE in self._faults:
            self._waiting.append(report)
            if len(self._waiting) <= LATE_REPORTS:
                return []
            report = self._waiting.popleft()
        reports = [report]
        if ReportFault.OUT_OF_ORDER in self._faults:
            if self._older is None:
                self._older = report
                return []
            reports.append(self._older)
            self._older = None
        if ReportFault.REPEATED in self._faults:
            return [copy for each in reports for copy in (each, each)]
        return reports
