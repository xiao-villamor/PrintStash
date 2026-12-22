"""A window authorizes a spool charge only while its evidence is unbroken.

One connection must see the run start, keep one identity and never see a
counter go back. When this file goes red, a spool can be charged for filament
another run used, or charged twice.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.db.session import get_session_factory
from app.modules.printing.spool_usage_windows import SpoolUsageWatch, SpoolUsageWindow

PRINTER = 1
FILE = "cube.gcode"
IDENTITY = {"run_id": "00000A", "run_started_at": 1_700_000_000}


@pytest.fixture
def connection() -> object:
    return object()


@pytest.fixture
def watch(connection: object) -> SpoolUsageWatch:
    return SpoolUsageWatch(
        get_session_factory(), lambda _printer, source: source is connection
    )


def _started(
    watch: SpoolUsageWatch, connection: object, *frames: dict[str, Any]
) -> tuple[SpoolUsageWindow, bool]:
    watch.observe(PRINTER, connection, "standby", None, {"state": "standby"})
    result = None
    for fields in frames:
        result = watch.observe(PRINTER, connection, "printing", FILE, fields)
    assert result is not None
    return result


class TestObserve:
    def test_an_announced_run_proves_a_watched_start(
        self, watch: SpoolUsageWatch, connection: object
    ) -> None:
        window, new_start = _started(watch, connection, IDENTITY)

        assert new_start
        assert watch.is_current(PRINTER, window)

    def test_a_second_run_id_before_the_start_time_withdraws_the_window(
        self, watch: SpoolUsageWatch, connection: object
    ) -> None:
        window, new_start = _started(
            watch, connection, {"run_id": "00000A"}, {**IDENTITY, "run_id": "00000B"}
        )

        assert not new_start
        assert not watch.is_current(PRINTER, window)


class TestIsCurrent:
    @pytest.mark.parametrize(
        "contradiction",
        [
            {"run_id": "00000B"},
            {"run_started_at": 1_700_000_100},
            {"filament_used": 1},
            {"total_duration": 1},
        ],
        ids=["run-id", "start-time", "filament", "duration"],
    )
    def test_contradicted_evidence_retires_the_window(
        self,
        watch: SpoolUsageWatch,
        connection: object,
        contradiction: dict[str, object],
    ) -> None:
        window, _ = _started(
            watch,
            connection,
            {**IDENTITY, "filament_used": 10, "total_duration": 10},
            contradiction,
        )

        assert not watch.is_current(PRINTER, window)

    def test_a_retired_connection_retires_its_window(
        self, watch: SpoolUsageWatch
    ) -> None:
        window, _ = _started(watch, object(), IDENTITY)

        assert not watch.is_current(PRINTER, window)


class TestCompletionEvidence:
    def test_contradicted_samples_measure_nothing(
        self, watch: SpoolUsageWatch, connection: object
    ) -> None:
        window, _ = _started(
            watch,
            connection,
            {**IDENTITY, "filament_used": 10},
            {"filament_used": 1},
        )

        evidence = window.completion_evidence({"filament_used": 20})

        assert (evidence.measured, evidence.observed) == (None, None)
