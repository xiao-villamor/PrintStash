"""The Printers page summary: live work per printer and fleet totals.

The summary answers from the live working set (queued, uploading, started,
printing and paused jobs, plus any job awaiting an operator release) and a
count of failed prints. Terminal history is the bulk of ``print_jobs`` and
otherwise plays no part, so the cost of a read must not grow with it, with or
without planner statistics. These tests pin the observable answers the
bounded read has to keep.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import func
from sqlmodel import Session, select

from app.core.time import utcnow
from app.db.models import (
    File,
    JobPriority,
    MaterialSource,
    Model,
    OperatorGateState,
    Printer,
    PrinterStatus,
    PrintJobState,
)
from app.modules.printing import fleet_summary
from app.modules.printing.materials import STATION_SOURCES
from tests.factories import (
    a_gcode_artifact,
    build_failure_alert,
    build_material_slot,
    build_print_job,
    build_printer,
)
from tests.factories.library_scale import build_library_at_scale
from tests.factories.print_history_scale import build_print_history_at_scale
from tests.factories.printers import (
    build_printer_maintenance_window,
    build_printer_tool,
)
from tests.fakes.sqlite_work import query_plans, sqlite_work

NOW = datetime(2026, 3, 1, 12)
TICK = timedelta(microseconds=1)


@pytest.fixture
def printer(db_session: Session) -> Printer:
    return build_printer(db_session, name="Fleet printer", status=PrinterStatus.READY)


@pytest.fixture
def artifact(db_session: Session) -> File:
    return a_gcode_artifact(db_session, "Queue cube")


def _row(summary: dict[str, object], printer: Printer) -> dict[str, object]:
    rows = summary["printers"]
    assert isinstance(rows, list)
    return next(row for row in rows if row["printer_id"] == printer.id)


def _reported_row(
    session: Session,
    printer: Printer,
    *,
    filename: str = "live.gcode",
    progress: object = None,
    remaining_minutes: object = None,
    stats: dict[str, object] | None = None,
) -> dict[str, object]:
    """The card of *printer* while it reports that it is printing *filename*."""
    assert printer.id is not None
    snapshot = {
        "print_stats": {
            "state": "printing",
            "filename": filename,
            "remaining_minutes": remaining_minutes,
            **(stats or {}),
        },
        "virtual_sdcard": {"progress": progress},
    }
    return _row(
        fleet_summary.fleet_summary(
            session, {printer.id}, snapshots={printer.id: snapshot}
        ),
        printer,
    )


class TestCurrentPrintName:
    """X1, P2 and H2 name the plate inside the project, not the print."""

    STATS: dict[str, object] = {
        "external_subtask_id": "1501",
        "external_task_id": "77",
        "external_display_name": "My vase",
    }

    def test_shows_the_job_with_the_ids_the_printer_reports(
        self, db_session: Session, printer: Printer, artifact: File
    ) -> None:
        printer.status = PrinterStatus.PRINTING
        job = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.PRINTING,
            remote_filename=f"queue__vault-f{artifact.id}-0123456789ab.gcode.3mf",
            external_subtask_id="1501",
        )

        row = _reported_row(
            db_session, printer, filename="plate_1.gcode", stats=self.STATS
        )

        assert row["current_job_id"] == job.id
        assert row["current_job_name"] == artifact.original_filename + ".3mf"

    def test_shows_the_print_name_without_a_job(
        self, db_session: Session, printer: Printer
    ) -> None:
        printer.status = PrinterStatus.PRINTING

        row = _reported_row(
            db_session, printer, filename="plate_1.gcode", stats=self.STATS
        )

        assert row["current_job_name"] == "My vase"

    def test_does_not_name_a_job_with_other_ids(
        self, db_session: Session, printer: Printer, artifact: File
    ) -> None:
        printer.status = PrinterStatus.PRINTING
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.PRINTING,
            remote_filename=f"queue__vault-f{artifact.id}-0123456789ab.gcode.3mf",
            external_subtask_id="1400",
        )

        row = _reported_row(
            db_session, printer, filename="plate_1.gcode", stats=self.STATS
        )

        assert row["current_job_name"] == "My vase"


class TestFleetSummaryScope:
    def test_answers_an_empty_fleet_with_zeros(self, db_session: Session) -> None:
        assert fleet_summary.fleet_summary(db_session) == {
            "total_printers": 0,
            "queued_jobs": 0,
            "active_jobs": 0,
            "draining_printers": 0,
            "maintenance_printers": 0,
            "attention_jobs": 0,
            "printers": [],
        }

    def test_omits_a_removed_printer(
        self, db_session: Session, printer: Printer
    ) -> None:
        removed = build_printer(db_session, trashed=True, drain_mode=True)

        summary = fleet_summary.fleet_summary(db_session, {printer.id, removed.id})

        assert (summary["total_printers"], summary["draining_printers"]) == (1, 0)

    def test_omits_live_work_that_was_trashed(
        self, db_session: Session, printer: Printer, artifact: File
    ) -> None:
        for state in (PrintJobState.QUEUED, PrintJobState.PRINTING):
            build_print_job(
                db_session, artifact, printer=printer, state=state, deleted_at=utcnow()
            )

        summary = fleet_summary.fleet_summary(db_session, {printer.id})

        assert (summary["queued_jobs"], summary["active_jobs"]) == (0, 0)
        assert _row(summary, printer)["next_job_id"] is None

    def test_marks_the_printer_whose_print_may_be_failing(
        self, db_session: Session, printer: Printer, artifact: File
    ) -> None:
        other = build_printer(db_session)
        build_failure_alert(
            db_session,
            build_print_job(
                db_session, artifact, printer=printer, state=PrintJobState.PRINTING
            ),
        )

        summary = fleet_summary.fleet_summary(db_session)

        marks = [_row(summary, row)["failure_suspected"] for row in (printer, other)]
        assert marks == [True, False]

    @pytest.mark.parametrize(
        ("include_unassigned", "queued"),
        [
            pytest.param(True, 1, id="administrator"),
            pytest.param(False, 0, id="printer-role"),
        ],
    )
    def test_counts_unassigned_work_only_when_the_caller_may_see_it(
        self,
        db_session: Session,
        artifact: File,
        include_unassigned: bool,
        queued: int,
    ) -> None:
        build_print_job(db_session, artifact)

        summary = fleet_summary.fleet_summary(
            db_session, set(), include_unassigned_queue=include_unassigned
        )

        assert summary["queued_jobs"] == queued

    @pytest.mark.parametrize(
        ("starts_in", "ends_in", "under_maintenance"),
        [
            pytest.param(timedelta(0), timedelta(hours=1), True, id="at-the-start"),
            pytest.param(TICK, timedelta(hours=1), False, id="just-before-the-start"),
            pytest.param(-timedelta(hours=1), TICK, True, id="just-before-the-end"),
            pytest.param(-timedelta(hours=1), timedelta(0), False, id="at-the-end"),
        ],
    )
    def test_applies_a_maintenance_window_from_its_start_until_its_end(
        self,
        db_session: Session,
        printer: Printer,
        monkeypatch: pytest.MonkeyPatch,
        starts_in: timedelta,
        ends_in: timedelta,
        under_maintenance: bool,
    ) -> None:
        monkeypatch.setattr(fleet_summary, "utcnow", lambda: NOW)
        build_printer_maintenance_window(
            db_session, printer, starts_at=NOW + starts_in, ends_at=NOW + ends_in
        )

        summary = fleet_summary.fleet_summary(db_session, {printer.id})

        assert summary["maintenance_printers"] == int(under_maintenance)
        assert _row(summary, printer)["maintenance"] is under_maintenance

    @pytest.mark.parametrize("scoped", [False, True])
    def test_counts_only_displayed_printers_under_maintenance(
        self,
        db_session: Session,
        printer: Printer,
        scoped: bool,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(fleet_summary, "utcnow", lambda: NOW)
        removed = build_printer(db_session, trashed=True)
        other = build_printer(db_session)
        for owner in (printer, printer, removed, other):
            build_printer_maintenance_window(db_session, owner, starts_at=NOW)

        ids = {printer.id, removed.id} if scoped else None
        summary = fleet_summary.fleet_summary(db_session, ids)

        expected = {printer.id} if scoped else {printer.id, other.id}
        assert summary["maintenance_printers"] == len(expected)
        assert {
            row["printer_id"] for row in summary["printers"] if row["maintenance"]
        } == expected

    def test_ignores_a_deleted_maintenance_window(
        self, db_session: Session, printer: Printer
    ) -> None:
        build_printer_maintenance_window(
            db_session,
            printer,
            starts_at=utcnow() - timedelta(hours=1),
            ends_at=utcnow() + timedelta(hours=1),
            deleted_at=utcnow(),
        )

        summary = fleet_summary.fleet_summary(db_session, {printer.id})

        assert summary["maintenance_printers"] == 0


class TestFleetSummaryAttention:
    def test_omits_moonraker_reference_from_loaded_slots(
        self, db_session: Session, printer: Printer
    ) -> None:
        build_material_slot(
            db_session,
            printer,
            source=MaterialSource.MOONRAKER_SPOOLMAN,
            spool_id=7,
            spool_filament_id=70,
            color_hex="#FF0000",
        )

        row = _row(fleet_summary.fleet_summary(db_session, {printer.id}), printer)

        assert row["loaded_slots"] == []
        assert row["loaded_material_slots"] == []

    @pytest.mark.parametrize("source", sorted(STATION_SOURCES))
    def test_shows_the_filament_a_station_reports_without_its_inventory_number(
        self, db_session: Session, source: MaterialSource
    ) -> None:
        printer = build_printer(
            db_session, status=PrinterStatus.READY, provider_material_sync_enabled=True
        )
        build_material_slot(
            db_session,
            printer,
            slot_key=f"{source.value}:0:1",
            label="Slot 1",
            source=source,
            spool_id=41,
        )
        build_material_slot(
            db_session,
            printer,
            slot_key=f"{source.value}:0:2",
            source=source,
            state="empty",
            material_type=None,
        )

        row = _row(fleet_summary.fleet_summary(db_session, {printer.id}), printer)

        assert [
            (slot["slot_key"], slot["material_type"], slot["spool_id"])
            for slot in row["loaded_material_slots"]
        ] == [(f"{source.value}:0:1", "PLA", None)]

    @pytest.mark.parametrize(
        ("status", "synced", "observed"),
        [
            pytest.param(PrinterStatus.OFFLINE, True, True, id="printer-is-offline"),
            pytest.param(PrinterStatus.READY, False, True, id="sync-is-off"),
            pytest.param(PrinterStatus.READY, True, False, id="never-observed"),
        ],
    )
    def test_omits_a_station_report_that_is_no_longer_current(
        self, db_session: Session, status: PrinterStatus, synced: bool, observed: bool
    ) -> None:
        printer = build_printer(
            db_session, status=status, provider_material_sync_enabled=synced
        )
        slot = build_material_slot(
            db_session,
            printer,
            slot_key="creality_cfs:1:1",
            source=MaterialSource.CREALITY_CFS,
        )
        if not observed:
            slot.observed_at = None
            db_session.add(slot)
            db_session.commit()

        row = _row(fleet_summary.fleet_summary(db_session, {printer.id}), printer)

        assert row["loaded_material_slots"] == []

    def test_counts_a_failed_print_from_history_as_needing_attention(
        self, db_session: Session, printer: Printer, artifact: File
    ) -> None:
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.FAILED,
            finished_at=utcnow() - timedelta(days=300),
        )
        build_print_job(
            db_session, artifact, printer=printer, state=PrintJobState.COMPLETED
        )

        summary = fleet_summary.fleet_summary(db_session, {printer.id})

        assert summary["attention_jobs"] == 1

    def test_omits_failed_prints_on_printers_the_caller_cannot_see(
        self, db_session: Session, printer: Printer, artifact: File
    ) -> None:
        hidden = build_printer(db_session, name="Hidden")
        build_print_job(
            db_session, artifact, printer=hidden, state=PrintJobState.FAILED
        )
        build_print_job(db_session, artifact, state=PrintJobState.FAILED)

        scoped = fleet_summary.fleet_summary(
            db_session, {printer.id}, include_unassigned_queue=True
        )

        assert scoped["attention_jobs"] == 0

    def test_shows_nothing_to_a_caller_with_no_printer_roles(
        self, db_session: Session, printer: Printer, artifact: File
    ) -> None:
        build_print_job(
            db_session, artifact, printer=printer, state=PrintJobState.FAILED
        )
        build_print_job(db_session, artifact, printer=printer)

        summary = fleet_summary.fleet_summary(db_session, set())

        assert (
            summary["printers"],
            summary["queued_jobs"],
            summary["attention_jobs"],
        ) == ([], 0, 0)

    def test_omits_a_trashed_failed_print_from_attention(
        self, db_session: Session, printer: Printer, artifact: File
    ) -> None:
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.FAILED,
            deleted_at=utcnow(),
        )

        assert (
            fleet_summary.fleet_summary(db_session, {printer.id})["attention_jobs"] == 0
        )

    def test_counts_blocked_queued_work_with_failed_prints(
        self, db_session: Session, printer: Printer, artifact: File
    ) -> None:
        build_print_job(
            db_session, artifact, printer=printer, state=PrintJobState.FAILED
        )
        build_print_job(
            db_session, artifact, printer=printer, blocked_reason="material_mismatch"
        )
        build_print_job(db_session, artifact, printer=printer)

        summary = fleet_summary.fleet_summary(db_session, {printer.id})

        assert (summary["queued_jobs"], summary["attention_jobs"]) == (2, 2)

    def test_counts_an_active_print_awaiting_release_once(
        self, db_session: Session, printer: Printer, artifact: File
    ) -> None:
        for owner in (printer, build_printer(db_session)):
            build_print_job(
                db_session,
                artifact,
                printer=owner,
                state=PrintJobState.PAUSED,
                operator_gate_state=OperatorGateState.PENDING,
            )

        summary = fleet_summary.fleet_summary(db_session, {printer.id})

        assert summary["active_jobs"] == 1
        assert _row(summary, printer)["pending_operator_release"] is True

    def test_counts_a_failed_print_awaiting_release_once(
        self, db_session: Session, printer: Printer, artifact: File
    ) -> None:
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.FAILED,
            operator_gate_state=OperatorGateState.PENDING,
        )

        summary = fleet_summary.fleet_summary(db_session, {printer.id})

        assert summary["attention_jobs"] == 1
        assert _row(summary, printer)["pending_operator_release"] is True


class TestFleetSummaryPrinterRow:
    def test_flags_a_finished_print_awaiting_operator_release(
        self, db_session: Session, printer: Printer, artifact: File
    ) -> None:
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.COMPLETED,
            operator_gate_state=OperatorGateState.PENDING,
        )

        summary = fleet_summary.fleet_summary(db_session, {printer.id})

        assert _row(summary, printer)["pending_operator_release"] is True
        assert summary["active_jobs"] == 0

    def test_names_the_running_print_rather_than_its_history(
        self, db_session: Session, printer: Printer, artifact: File
    ) -> None:
        for _ in range(3):
            build_print_job(
                db_session, artifact, printer=printer, state=PrintJobState.COMPLETED
            )
        running = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.PRINTING,
            remote_filename="running.gcode",
            progress=0.3,
        )

        row = _row(fleet_summary.fleet_summary(db_session, {printer.id}), printer)

        assert (row["current_job_id"], row["current_job_name"], row["progress"]) == (
            running.id,
            "running.gcode",
            0.3,
        )

    def test_offers_the_most_urgent_queued_print_next(
        self, db_session: Session, printer: Printer, artifact: File
    ) -> None:
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            priority=JobPriority.LOW,
            queue_position=0,
        )
        rush = build_print_job(
            db_session,
            artifact,
            printer=printer,
            priority=JobPriority.RUSH,
            queue_position=2,
        )
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            priority=JobPriority.NORMAL,
            queue_position=1,
        )

        row = _row(fleet_summary.fleet_summary(db_session, {printer.id}), printer)

        assert (row["next_job_id"], row["next_priority"]) == (rush.id, JobPriority.RUSH)

    @pytest.mark.parametrize(
        ("earlier", "later"),
        [
            pytest.param(
                {"queue_position": 1, "created_at": NOW},
                {"queue_position": 2, "created_at": NOW - TICK},
                id="queue-position",
            ),
            pytest.param(
                {"queue_position": 1, "created_at": NOW},
                {"queue_position": 1, "created_at": NOW + TICK},
                id="queued-time",
            ),
        ],
    )
    def test_breaks_a_priority_tie_by_the_queue_order(
        self,
        db_session: Session,
        printer: Printer,
        artifact: File,
        earlier: dict[str, object],
        later: dict[str, object],
    ) -> None:
        build_print_job(db_session, artifact, printer=printer, **later)
        first = build_print_job(db_session, artifact, printer=printer, **earlier)

        row = _row(fleet_summary.fleet_summary(db_session, {printer.id}), printer)

        assert row["next_job_id"] == first.id

    def test_names_the_job_whose_file_the_printer_reports(
        self, db_session: Session, artifact: File
    ) -> None:
        printer = build_printer(db_session, status=PrinterStatus.PRINTING)
        reported = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.PRINTING,
            remote_filename="reported.gcode",
            updated_at=NOW,
            progress=0.2,
        )
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.PRINTING,
            remote_filename="newer.gcode",
            updated_at=NOW + TICK,
        )

        row = _reported_row(db_session, printer, filename="reported.gcode")

        assert (row["current_job_id"], row["progress"]) == (reported.id, 0.2)

    def test_withholds_another_jobs_progress_from_an_unknown_file(
        self, db_session: Session, artifact: File
    ) -> None:
        printer = build_printer(db_session, status=PrinterStatus.PRINTING)
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.PRINTING,
            remote_filename="ours.gcode",
            progress=0.7,
        )

        row = _reported_row(db_session, printer, filename="theirs.gcode")

        assert (row["current_job_name"], row["progress"]) == ("theirs.gcode", None)

    @pytest.mark.parametrize(
        ("progress", "minutes", "expected"),
        [
            pytest.param(0, 0, (0.0, 0), id="lower-limit"),
            pytest.param(1, 90.0, (1.0, 90), id="upper-limit"),
            pytest.param(1.01, -1, (None, None), id="out-of-range"),
            pytest.param(True, 1.5, (None, None), id="not-a-whole-reading"),
            pytest.param(None, None, (None, None), id="missing"),
        ],
    )
    def test_reports_only_plausible_live_readings(
        self,
        db_session: Session,
        progress: object,
        minutes: object,
        expected: tuple[float | None, int | None],
    ) -> None:
        printer = build_printer(db_session, status=PrinterStatus.PAUSED)

        row = _reported_row(
            db_session, printer, progress=progress, remaining_minutes=minutes
        )

        assert (row["progress"], row["remaining_minutes"]) == expected

    def test_ignores_the_reported_file_of_an_idle_printer(
        self, db_session: Session, printer: Printer
    ) -> None:
        row = _reported_row(db_session, printer, progress=0.5, remaining_minutes=4)

        assert (
            row["current_job_name"],
            row["progress"],
            row["remaining_minutes"],
        ) == (None, None, None)

    @pytest.mark.parametrize(
        ("status", "synced", "nozzle"),
        [
            pytest.param(PrinterStatus.READY, True, 0.6, id="provider-is-current"),
            pytest.param(PrinterStatus.READY, False, 0.4, id="sync-is-off"),
            pytest.param(PrinterStatus.OFFLINE, True, 0.4, id="printer-is-offline"),
        ],
    )
    def test_prefers_the_nozzle_the_provider_currently_reports(
        self,
        db_session: Session,
        status: PrinterStatus,
        synced: bool,
        nozzle: float,
    ) -> None:
        printer = build_printer(
            db_session, status=status, provider_material_sync_enabled=synced
        )
        build_printer_tool(db_session, printer, nozzle_diameter_mm=0.4)
        build_printer_tool(
            db_session,
            printer,
            nozzle_diameter_mm=0.6,
            source=MaterialSource.BAMBU_AMS,
        )

        row = _row(fleet_summary.fleet_summary(db_session, {printer.id}), printer)

        assert row["nozzle_diameter_mm"] == nozzle

    def test_keeps_each_printers_materials_on_its_own_card(
        self, db_session: Session, printer: Printer
    ) -> None:
        other = build_printer(db_session, name="Other")
        build_material_slot(db_session, other, slot_key="right", color_hex="#112233")
        build_printer_tool(db_session, other, nozzle_diameter_mm=0.8)
        build_material_slot(db_session, printer, slot_key="left", material_type=None)

        summary = fleet_summary.fleet_summary(db_session, {printer.id, other.id})

        assert [
            (row["loaded_slots"], row["nozzle_diameter_mm"])
            for row in (_row(summary, printer), _row(summary, other))
        ] == [(["left"], None), (["right · PLA · #112233"], 0.8)]


@pytest.mark.usefixtures("no_planner_statistics")
class TestFleetSummaryWork:
    """PrintStash never gathers statistics, but an operator may ANALYZE a vault."""

    @pytest.mark.parametrize(
        "statistics", ["without-statistics", "after-analyze", "stale", "active-only"]
    )
    def test_work_stays_flat_as_print_history_grows(
        self, db_session: Session, statistics: str
    ) -> None:
        """One added print in 20 fails and needs attention; the rest is history.

        Reading a history row costs SQLite about 85 instructions; counting a
        failure from its covering index costs a few. The budget is one per added
        row. The history builder gives each Model one G-code Artifact, so each
        batch takes fresh Models of its own.
        """
        printers = [
            build_printer(db_session, name=f"Farm {index}", status=PrinterStatus.READY)
            for index in range(4)
        ]
        ids = {printer.id for printer in printers}
        assert None not in ids
        artifact = a_gcode_artifact(db_session, "Live work")
        build_print_job(
            db_session, artifact, printer=printers[0], state=PrintJobState.PRINTING
        )
        build_print_job(db_session, artifact, printer=printers[1])
        seeded_after = db_session.exec(select(func.max(Model.id))).one() or 0
        build_library_at_scale(db_session, collections=1, models=40)
        model_ids = list(
            db_session.exec(
                select(Model.id).where(Model.id > seeded_after).order_by(Model.id)
            ).all()
        )

        reads = []

        def summary_work(
            prints: int, models: list[int]
        ) -> tuple[dict[str, object], int]:
            build_print_history_at_scale(
                db_session,
                model_ids=models,
                printer_ids=sorted(ids),  # type: ignore[arg-type]
                prints=prints,
                start=utcnow() - timedelta(days=30),
                spacing=timedelta(seconds=1),
            )
            if statistics == "after-analyze" or (
                statistics == "stale" and prints == 20
            ):
                db_session.connection().exec_driver_sql("ANALYZE")
                db_session.commit()
            db_session.expire_all()
            with query_plans(db_session) as plans, sqlite_work(db_session) as work:
                summary = fleet_summary.fleet_summary(db_session, ids)  # type: ignore[arg-type]
            reads.extend(plan for plan in plans if "print_jobs" in plan)
            return summary, work.instructions

        if statistics == "active-only":
            db_session.connection().exec_driver_sql("ANALYZE print_jobs")
            db_session.commit()
        added = 2000
        small, small_work = summary_work(20, model_ids[:20])
        large, large_work = summary_work(added, model_ids[20:])

        assert (small["attention_jobs"], large["attention_jobs"]) == (1, 101)
        assert small["printers"] == large["printers"]
        assert large_work - small_work <= added, (large_work, small_work, reads)
