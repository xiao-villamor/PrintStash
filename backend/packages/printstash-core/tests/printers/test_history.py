"""The provider-neutral record of a finished run.

Every provider translates its own history into these values, so the checks
here are what keep one malformed entry from reaching the importer as a run
with no file, a naive clock, or a negative duration.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from printstash_core.printers import (
    HistoryPage,
    LastRun,
    ProviderRun,
    RunOutcome,
    RunSpools,
)
from printstash_core.printers.history import MAX_RUN_SPOOLS

START = datetime(2026, 1, 1, 12, tzinfo=UTC)


def _run(**overrides: Any) -> ProviderRun:
    fields: dict[str, Any] = {
        "filename": "cube.gcode",
        "started_at": START,
        "outcome": RunOutcome.COMPLETED,
        "status": "completed",
    }
    fields.update(overrides)
    return ProviderRun(**fields)


class TestProviderRun:
    def test_accepts_a_complete_run(self) -> None:
        run = _run(
            run_id="00001A",
            finished_at=START + timedelta(hours=1),
            print_duration_s=3500.0,
            total_duration_s=3600.0,
            filament_used_mm=1234.5,
            energy_kwh=0.12,
        )

        assert run.energy_kwh == 0.12

    @pytest.mark.parametrize(
        ("overrides", "message"),
        [
            ({"filename": "  "}, "filename"),
            ({"started_at": datetime(2026, 1, 1, 12)}, "start must be timezone"),
            ({"finished_at": datetime(2026, 1, 1, 13)}, "end must be timezone"),
            ({"finished_at": START - timedelta(seconds=1)}, "end before it starts"),
            ({"run_id": ""}, "id must not be blank"),
            ({"print_duration_s": -1.0}, "print duration"),
            ({"total_duration_s": float("inf")}, "total duration"),
            ({"filament_used_mm": float("nan")}, "filament use"),
            ({"energy_kwh": -0.5}, "energy"),
            (
                {
                    "spools": (
                        RunSpools("spoolman", (1,)),
                        RunSpools("spoolman", (2,)),
                    )
                },
                "each spool provider once",
            ),
        ],
    )
    def test_rejects_an_impossible_run(
        self, overrides: dict[str, Any], message: str
    ) -> None:
        with pytest.raises(ValueError, match=message):
            _run(**overrides)


class TestRunSpools:
    def test_keeps_the_reported_order(self) -> None:
        assert RunSpools("spoolman", [15, 12]).spool_ids == (15, 12)

    @pytest.mark.parametrize(
        ("provider", "spool_ids", "message"),
        [
            ("", (1,), "provider"),
            (" spoolman", (1,), "provider"),
            ("p" * 65, (1,), "provider"),
            ("spoolman", (), "1-64 spools"),
            ("spoolman", tuple(range(1, MAX_RUN_SPOOLS + 2)), "1-64 spools"),
            ("spoolman", (0,), "positive integers"),
            ("spoolman", (True,), "positive integers"),
            ("spoolman", (3, 3), "once per provider"),
        ],
    )
    def test_rejects_an_impossible_report(
        self, provider: str, spool_ids: tuple[int, ...], message: str
    ) -> None:
        with pytest.raises(ValueError, match=message):
            RunSpools(provider, spool_ids)


class TestHistoryPage:
    def test_keeps_runs_oldest_first_as_a_tuple(self) -> None:
        later = _run(started_at=START + timedelta(hours=1))
        page = HistoryPage(runs=[_run(), later], complete=True, total_runs=2)  # type: ignore[arg-type]

        assert page.runs == (_run(), later)

    def test_rejects_runs_out_of_order(self) -> None:
        later = _run(started_at=START + timedelta(hours=1))

        with pytest.raises(ValueError, match="oldest first"):
            HistoryPage(runs=(later, _run()), complete=True)

    def test_rejects_a_negative_total(self) -> None:
        with pytest.raises(ValueError, match="negative"):
            HistoryPage(runs=(), complete=True, total_runs=-1)


class TestLastRun:
    def test_an_empty_history_names_no_run(self) -> None:
        with pytest.raises(ValueError, match="names no run"):
            LastRun("standby", None, run_id="00000A", history_empty=True)

    def test_a_start_must_be_a_real_instant(self) -> None:
        with pytest.raises(ValueError, match="start must be"):
            LastRun("complete", "cube.gcode", started_at=float("nan"))
