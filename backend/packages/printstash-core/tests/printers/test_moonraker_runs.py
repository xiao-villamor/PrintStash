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

from printstash_core.printers.history import (
    MAX_RUN_SPOOLS,
    RunOutcome,
    RunSpools,
    SliceFacts,
)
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
    def test_reads_the_size_the_file_had(self) -> None:
        run = run_from_history_job(_job(metadata={"size": 48_213}))

        assert run is not None
        assert run.file_size == 48_213

    @pytest.mark.parametrize(
        "metadata",
        [None, {}, [], {"size": None}, {"size": -1}, {"size": 0}, {"size": "large"}],
        ids=str,
    )
    def test_a_run_without_a_usable_size_is_kept(self, metadata: object) -> None:
        run = run_from_history_job(_job(metadata=metadata))

        assert run is not None
        assert run.file_size is None

    def test_reads_what_the_slicer_wrote_in_the_file(self) -> None:
        run = run_from_history_job(
            _job(metadata={"estimated_time": 1439.6, "filament_total": 2110.54})
        )

        assert run is not None
        assert run.sliced == SliceFacts(seconds=1440, filament_mm=2110.54)

    @pytest.mark.parametrize("value", [None, 0, -1, "long", True, float("nan")])
    def test_keeps_a_run_without_usable_slicer_facts(self, value: object) -> None:
        run = run_from_history_job(
            _job(metadata={"estimated_time": value, "filament_total": value})
        )

        assert run is not None
        assert run.sliced == SliceFacts()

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

    def test_the_zeros_of_a_run_without_an_end_are_not_measured(self) -> None:
        """Moonraker stores zeros at the start and fills them in at the end."""
        run = run_from_history_job(
            _job(
                status="interrupted",
                end_time=None,
                print_duration=0.0,
                total_duration=0.0,
                filament_used=0.0,
            )
        )

        assert run is not None
        assert (
            run.finished_at,
            run.print_duration_s,
            run.total_duration_s,
            run.filament_used_mm,
        ) == (None, None, None, None)

    @pytest.mark.parametrize("end_time", [None, 0.0], ids=["current", "migrated"])
    def test_the_energy_a_run_starts_with_is_not_measured(self, end_time) -> None:
        """Moving its database to SQL, Moonraker writes a missing end as zero."""
        run = run_from_history_job(
            _job(
                status="interrupted",
                end_time=end_time,
                filament_used=0.0,
                auxiliary_data=[
                    {
                        "provider": "sensor plug",
                        "name": "energy",
                        "units": "kWh",
                        "value": 0,
                    }
                ],
            )
        )

        assert run is not None
        assert (run.energy_kwh, run.energy_fields, run.filament_used_mm) == (
            None,
            (),
            None,
        )

    def test_a_run_that_ended_before_it_extruded_used_nothing(self) -> None:
        run = run_from_history_job(
            _job(status="cancelled", print_duration=0.0, filament_used=0.0)
        )

        assert run is not None
        assert (run.print_duration_s, run.filament_used_mm) == (0.0, 0.0)

    @pytest.mark.parametrize("unmeasured", ["total_duration", "print_duration"])
    def test_an_end_before_the_start_of_an_unmeasured_run_is_dropped(
        self, unmeasured: str
    ) -> None:
        run = run_from_history_job(_job(end_time=1_600_000_000.0, **{unmeasured: 0.0}))

        assert run is not None
        assert (run.finished_at, run.corrected_start) == (None, None)

    @pytest.mark.parametrize(
        "end_time",
        [
            pytest.param(1_699_900_000.0, id="clock-set-back"),
            pytest.param(1_700_300_000.0, id="clock-set-forward"),
        ],
    )
    def test_a_clock_changed_during_a_run_is_corrected_from_its_length(
        self, end_time: float
    ) -> None:
        run = run_from_history_job(_job(end_time=end_time))

        assert run is not None
        assert run.finished_at is not None
        assert (run.finished_at - run.began_at).total_seconds() == 600.0
        assert run.started_at.timestamp() == 1_700_000_000.5

    @pytest.mark.parametrize(
        "end_time",
        [
            pytest.param(1_700_000_660.5, id="within-a-minute"),
            pytest.param(1_700_000_060.5, id="restored-time"),
        ],
    )
    def test_times_that_prove_no_clock_change_are_kept(self, end_time: float) -> None:
        run = run_from_history_job(_job(end_time=end_time))

        assert run is not None
        assert (run.corrected_start, run.began_at) == (None, run.started_at)

    @pytest.mark.parametrize(
        "overrides",
        [{"start_time": None}, {"start_time": "yesterday"}, {"filename": ""}],
    )
    def test_refuses_a_finished_run_missing_a_fact(
        self, overrides: dict[str, object]
    ) -> None:
        with pytest.raises(HistoryEntryError):
            run_from_history_job(_job(**overrides))

    def test_ambiguous_energy_requires_selection(
        self,
    ) -> None:
        fields = [
            {
                "provider": f"sensor outlet_{i}",
                "name": "energy",
                "units": "Wh",
                "value": 100 + i,
            }
            for i in range(2)
        ]
        run = run_from_history_job(_job(auxiliary_data=fields))
        assert run is not None
        assert run.energy_kwh is None
        assert len(run.energy_fields) == 2

    @pytest.mark.parametrize(
        "name,strategy",
        [
            ("lifetime_energy", "last"),
            ("energy", "maximum"),
            ("total", ""),
            ("meter", "average"),
        ],
    )
    def test_excludes_non_job_energy(self, name: str, strategy: str) -> None:
        run = run_from_history_job(
            _job(
                auxiliary_data=[
                    {
                        "provider": "sensor plug",
                        "name": name,
                        "units": "kWh",
                        "value": 300,
                        "strategy": strategy,
                    }
                ]
            )
        )
        assert run is not None
        assert run.energy_kwh is None

    @pytest.mark.parametrize(
        "field",
        [
            pytest.param({"name": " ", "units": "kWh", "value": 1}, id="blank-name"),
            pytest.param({"name": "energy", "units": 1, "value": 1}, id="unit-type"),
            pytest.param(
                {"name": "energy", "units": "kWh", "value": -1}, id="negative"
            ),
            pytest.param(
                {"name": "energy", "units": "kWh", "value": True}, id="boolean"
            ),
            pytest.param(
                {"name": "plate", "units": "kWh", "value": 1}, id="unnamed-total"
            ),
        ],
    )
    def test_skips_a_sensor_field_that_is_not_job_energy(
        self, field: dict[str, object]
    ) -> None:
        run = run_from_history_job(
            _job(auxiliary_data=[{"provider": "sensor plug", **field}])
        )

        assert run is not None
        assert run.energy_fields == ()

    def test_drops_an_unbounded_list_of_energy_fields(self) -> None:
        fields = [
            {
                "provider": f"sensor outlet_{i}",
                "name": "energy",
                "units": "Wh",
                "value": i,
            }
            for i in range(33)
        ]

        run = run_from_history_job(_job(auxiliary_data=fields))

        assert run is not None
        assert run.energy_fields == ()

    def test_preserves_delta_provenance(
        self,
    ) -> None:
        run = run_from_history_job(
            _job(
                auxiliary_data=[
                    {
                        "provider": "sensor plug",
                        "name": "plate",
                        "value": 325,
                        "units": "Wh",
                        "strategy": "delta",
                    }
                ]
            )
        )
        assert run is not None
        assert run.energy_kwh == pytest.approx(0.325)
        (field,) = run.energy_fields
        assert (field.provider, field.name, field.unit, field.per_job) == (
            "sensor plug",
            "plate",
            "Wh",
            True,
        )


def _spool_field(provider: object, value: object, name: str = "spool_ids") -> dict:
    return {"provider": provider, "name": name, "value": value, "units": None}


def _spools(auxiliary: object) -> tuple[RunSpools, ...]:
    run = run_from_history_job(_job(auxiliary_data=auxiliary))
    assert run is not None
    return run.spools


class TestReportedSpools:
    """The spools a run used, from Moonraker's ``spool_ids`` auxiliary field.

    Moonraker records one field per provider: a flat list of IDs in the order
    the active spool changed, with no tool. It is untrusted printer data that
    only enriches the run, so a malformed field yields nothing rather than
    failing the run.
    """

    def test_reads_each_providers_spools(self) -> None:
        auxiliary = [_spool_field("spoolman", [12, 15]), _spool_field("filaman", [3])]

        assert _spools(auxiliary) == (
            RunSpools("spoolman", (12, 15)),
            RunSpools("filaman", (3,)),
        )

    def test_says_a_run_without_auxiliary_data_reported_nothing(self) -> None:
        run = run_from_history_job(_job())

        assert run is not None
        assert run.spools == ()

    def test_ignores_other_auxiliary_fields(self) -> None:
        assert _spools([_spool_field("spoolman", 4.2, name="filament_used")]) == ()

    def test_keeps_the_reported_order_once_per_spool(self) -> None:
        assert _spools([_spool_field("spoolman", [15, 12, 15])]) == (
            RunSpools("spoolman", (15, 12)),
        )

    @pytest.mark.parametrize(
        "value",
        [
            pytest.param([0, -3], id="non-positive"),
            pytest.param([True, False], id="booleans"),
            pytest.param(["12", 12.0, None, {"id": 12}], id="not-integers"),
        ],
    )
    def test_drops_values_that_are_not_spool_ids(self, value: list) -> None:
        assert _spools([_spool_field("spoolman", [*value, 7])]) == (
            RunSpools("spoolman", (7,)),
        )

    @pytest.mark.parametrize(
        "auxiliary",
        [
            pytest.param({"spool_ids": [1]}, id="not-a-list"),
            pytest.param(["spool_ids"], id="field-not-an-object"),
            pytest.param([_spool_field(None, [1])], id="no-provider"),
            pytest.param([_spool_field("   ", [1])], id="blank-provider"),
            pytest.param([_spool_field("p" * 65, [1])], id="provider-too-long"),
            pytest.param([_spool_field("spoolman", 1)], id="value-not-a-list"),
            pytest.param([_spool_field("spoolman", [])], id="empty-list"),
        ],
    )
    def test_skips_a_malformed_field(self, auxiliary: object) -> None:
        assert _spools(auxiliary) == ()

    def test_trims_the_provider_name(self) -> None:
        assert _spools([_spool_field(" spoolman ", [1])]) == (
            RunSpools("spoolman", (1,)),
        )

    def test_bounds_one_providers_report(self) -> None:
        [report] = _spools([_spool_field("spoolman", list(range(1, 200)))])

        assert report.spool_ids == tuple(range(1, MAX_RUN_SPOOLS + 1))


NO_FACTS = {"file_seconds": None, "file_filament_mm": None}
NEXT_RUN = {"run_id": "00000B", "run_started_at": 1_700_001_000.0, **NO_FACTS}


def _next_job() -> dict:
    return _job(
        job_id="00000B",
        status="in_progress",
        start_time=1_700_001_000.0,
        end_time=None,
    )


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
            **NO_FACTS,
        }
        # Reported once; unchanged identity is not repeated.
        assert tracker.changed() is None

    def test_tells_what_the_printing_file_holds(self) -> None:
        tracker = self._tracker("printing")
        tracker.observe_history_job(
            _job(
                status="in_progress",
                end_time=None,
                metadata={"estimated_time": 90, "filament_total": 12.5},
            )
        )

        told = tracker.changed()

        assert told is not None
        assert (told["file_seconds"], told["file_filament_mm"]) == (90, 12.5)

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
            **NO_FACTS,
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

        assert tracker.changed() == {
            "run_id": None,
            "run_started_at": None,
            **NO_FACTS,
        }

        tracker.observe_history_job(
            _job(job_id="00000B", status="in_progress", start_time=1_700_001_000.0)
        )
        assert tracker.changed() == {
            "run_id": "00000B",
            "run_started_at": 1_700_001_000.0,
            **NO_FACTS,
        }

    def test_a_run_announced_before_its_status_waits_for_it(self) -> None:
        tracker = self._tracker("complete")
        tracker.observe_history_job(_job(status="completed"))
        tracker.changed()

        tracker.observe_history_job(_next_job())

        assert tracker.changed() is None
        tracker.observe_status({"print_stats": {"state": "printing"}})
        assert tracker.changed() == NEXT_RUN

    def test_a_late_end_still_names_the_run_that_ended(self) -> None:
        tracker = self._tracker("printing")
        tracker.observe_history_job(_job(status="in_progress", end_time=None))
        tracker.changed()
        tracker.observe_history_job(_job(status="completed"))
        tracker.changed()

        tracker.observe_history_job(_next_job())
        assert tracker.changed() is None
        tracker.observe_status({"print_stats": {"state": "complete"}})

        assert tracker.changed() == {
            "run_id": "00000A",
            "run_started_at": 1_700_000_000.5,
            **NO_FACTS,
        }

    def test_a_reprint_whose_start_no_report_showed_takes_its_run(self) -> None:
        tracker = self._tracker("printing")
        tracker.observe_status({"print_stats": {"total_duration": 90.0}})
        tracker.observe_history_job(_job(status="in_progress", end_time=None))
        tracker.changed()
        tracker.observe_history_job(_next_job())
        assert tracker.changed() is None

        tracker.observe_status({"print_stats": {"total_duration": 0.5}})

        assert tracker.changed() == NEXT_RUN

    def test_an_ended_run_keeps_its_name_until_history_closes_it(self) -> None:
        tracker = self._tracker("printing")
        tracker.observe_history_job(_job(status="in_progress", end_time=None))
        tracker.changed()

        tracker.observe_status({"print_stats": {"state": "cancelled"}})

        assert tracker.changed() is None

    def test_the_first_look_leaves_an_ended_print_unnamed_by_the_next(self) -> None:
        tracker = self._tracker("complete")

        tracker.observe_history_job(_next_job())

        assert tracker.changed() is None

    def test_an_older_job_does_not_hide_the_run_announced_after_it(self) -> None:
        tracker = self._tracker("printing")
        tracker.observe_history_job(_job(status="completed"))

        tracker.observe_history_job(_next_job())

        assert tracker.changed() == NEXT_RUN

    def test_a_status_that_goes_back_does_not_lose_the_ended_run(self) -> None:
        tracker = self._tracker("complete")
        tracker.observe_history_job(_job(status="completed"))
        named = tracker.changed()
        tracker.observe_status({"print_stats": {"state": "printing"}})
        tracker.changed()

        tracker.observe_status({"print_stats": {"state": "complete"}})

        assert tracker.changed() == named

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
