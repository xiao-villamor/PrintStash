"""Moonraker's job history as provider-neutral runs, and live run identity.

Two rules carry the weight here. A history job becomes a run only once it has
an outcome, and the facts every run needs (file, start) are never guessed.
And the live status names a run only when Moonraker's history announced that
same run: Klipper's ``print_stats`` has no job ID, so a reprint of one file
must not inherit the previous run's ID in the gap before Moonraker announces
the new one. If it did, PrintStash would record the new print as the old one.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from printstash_core.printers.history import RunOutcome
from printstash_core.printers.moonraker_runs import (
    HistoryEntryError,
    RunTracker,
    run_from_history_job,
)


def _job(**overrides: object) -> dict[str, object]:
    job: dict[str, object] = {
        "job_id": "00000A",
        "filename": "cube.gcode",
        "status": "completed",
        "start_time": 1_700_000_000.5,
        "end_time": 1_700_000_600.5,
        "print_duration": 540.0,
        "total_duration": 600.0,
        "filament_used": 1500.0,
    }
    job.update(overrides)
    return job


class TestRunFromHistoryJob:
    @pytest.mark.parametrize(
        ("status", "outcome"),
        [
            ("completed", RunOutcome.COMPLETED),
            ("cancelled", RunOutcome.CANCELLED),
            ("error", RunOutcome.FAILED),
            ("klippy_shutdown", RunOutcome.FAILED),
            ("klippy_disconnect", RunOutcome.FAILED),
            ("server_exit", RunOutcome.FAILED),
            ("interrupted", RunOutcome.FAILED),
        ],
    )
    def test_maps_every_terminal_status(self, status: str, outcome: RunOutcome) -> None:
        run = run_from_history_job(_job(status=status))

        assert run is not None
        assert run.outcome is outcome
        # The provider's own word survives for diagnostics and failure causes.
        assert run.status == status

    @pytest.mark.parametrize("status", ["in_progress", "", "something_new"])
    def test_a_run_without_a_known_outcome_is_not_a_run(self, status: str) -> None:
        assert run_from_history_job(_job(status=status)) is None

    def test_keeps_the_measured_facts(self) -> None:
        run = run_from_history_job(_job())

        assert run is not None
        assert run.run_id == "00000A"
        assert run.started_at == datetime.fromtimestamp(1_700_000_000.5, tz=UTC)
        assert run.finished_at == datetime.fromtimestamp(1_700_000_600.5, tz=UTC)
        assert run.print_duration_s == 540.0
        assert run.total_duration_s == 600.0
        assert run.filament_used_mm == 1500.0
        assert run.energy_kwh is None

    @pytest.mark.parametrize(
        ("units", "value", "kwh"),
        [("kWh", 0.42, 0.42), ("kwh", 1.5, 1.5), ("Wh", 420.0, 0.42)],
    )
    def test_reads_energy_from_a_sensor_field(
        self, units: str, value: float, kwh: float
    ) -> None:
        run = run_from_history_job(
            _job(
                auxiliary_data=[
                    "not a field",
                    {"provider": "spoolman", "name": "spool_ids", "value": [3]},
                    {
                        "provider": "sensor printer_power",
                        "name": "energy",
                        "value": value,
                        "units": units,
                    },
                ]
            )
        )

        assert run is not None
        assert run.energy_kwh == pytest.approx(kwh)

    def test_an_unconvertible_sensor_unit_is_not_energy(self) -> None:
        run = run_from_history_job(
            _job(auxiliary_data=[{"name": "power", "value": 120, "units": "W"}])
        )

        assert run is not None
        assert run.energy_kwh is None

    def test_an_end_before_the_start_is_dropped(self) -> None:
        run = run_from_history_job(_job(end_time=1_600_000_000.0))

        assert run is not None
        assert run.finished_at is None

    @pytest.mark.parametrize(
        "overrides",
        [{"start_time": None}, {"start_time": "yesterday"}, {"filename": ""}],
    )
    def test_refuses_a_finished_run_missing_a_fact(
        self, overrides: dict[str, object]
    ) -> None:
        with pytest.raises(HistoryEntryError):
            run_from_history_job(_job(**overrides))


class TestRunTracker:
    @staticmethod
    def _tracker(state: str, filename: str = "cube.gcode") -> RunTracker:
        tracker = RunTracker()
        tracker.observe_status({"print_stats": {"state": state, "filename": filename}})
        return tracker

    def test_names_a_printing_run_history_announced(self) -> None:
        tracker = self._tracker("printing")
        tracker.observe_history_job(_job(status="in_progress", end_time=None))

        assert tracker.changed() == {
            "run_id": "00000A",
            "run_started_at": 1_700_000_000.5,
        }
        # Reported once; unchanged identity is not repeated.
        assert tracker.changed() is None

    def test_a_finished_job_never_names_a_reprint(self) -> None:
        tracker = self._tracker("printing")
        tracker.observe_history_job(_job(status="completed"))

        assert tracker.changed() is None

    def test_the_finished_run_names_its_terminal_state(self) -> None:
        tracker = self._tracker("complete")
        tracker.observe_history_job(_job(status="completed"))

        assert tracker.changed() == {
            "run_id": "00000A",
            "run_started_at": 1_700_000_000.5,
        }

    def test_another_file_is_not_named(self) -> None:
        tracker = self._tracker("printing", "other.gcode")
        tracker.observe_history_job(_job(status="in_progress"))

        assert tracker.changed() is None

    def test_a_new_print_clears_the_previous_identity(self) -> None:
        tracker = self._tracker("complete")
        tracker.observe_history_job(_job(status="completed"))
        tracker.changed()

        # The reprint starts before Moonraker announces its job.
        tracker.observe_status({"print_stats": {"state": "printing"}})

        assert tracker.changed() == {"run_id": None, "run_started_at": None}

        tracker.observe_history_job(
            _job(job_id="00000B", status="in_progress", start_time=1_700_001_000.0)
        )
        assert tracker.changed() == {
            "run_id": "00000B",
            "run_started_at": 1_700_001_000.0,
        }

    def test_standby_names_no_run(self) -> None:
        tracker = self._tracker("standby")
        tracker.observe_history_job(_job())

        assert tracker.changed() is None

    @pytest.mark.parametrize(
        "job", [None, "not a job", {"job_id": "", "filename": "cube.gcode"}]
    )
    def test_ignores_an_announcement_without_identity(self, job: object) -> None:
        tracker = self._tracker("printing")
        tracker.observe_history_job(job)

        assert tracker.changed() is None
