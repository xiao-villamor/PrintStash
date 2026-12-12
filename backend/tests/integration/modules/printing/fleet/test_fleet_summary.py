"""The Printers page summary: live work per printer and fleet totals.

The summary answers from the live working set (queued, uploading, started,
printing and paused jobs, plus any job awaiting an operator release) and a
count of failed prints. Terminal history is the bulk of ``print_jobs`` and
otherwise plays no part, so the cost of a read must not grow with it, with or
without planner statistics. These tests pin the observable answers the
bounded read has to keep.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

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
from app.modules.printing import fleet
from tests.factories import (
    a_gcode_artifact,
    build_material_slot,
    build_print_job,
    build_printer,
)
from tests.factories.library_scale import build_library_at_scale
from tests.factories.print_history_scale import build_print_history_at_scale
from tests.fakes.sqlite_work import sqlite_work


def _row(summary: dict[str, object], printer: Printer) -> dict[str, object]:
    rows = summary["printers"]
    assert isinstance(rows, list)
    return next(row for row in rows if row["printer_id"] == printer.id)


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

        row = _row(fleet.fleet_summary(db_session, {printer.id}), printer)

        assert row["loaded_slots"] == []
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

        summary = fleet.fleet_summary(db_session, {printer.id})

        assert summary["attention_jobs"] == 1

    def test_omits_failed_prints_on_printers_the_caller_cannot_see(
        self, db_session: Session, printer: Printer, artifact: File
    ) -> None:
        hidden = build_printer(db_session, name="Hidden")
        build_print_job(
            db_session, artifact, printer=hidden, state=PrintJobState.FAILED
        )
        build_print_job(db_session, artifact, state=PrintJobState.FAILED)

        scoped = fleet.fleet_summary(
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

        summary = fleet.fleet_summary(db_session, set())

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

        assert fleet.fleet_summary(db_session, {printer.id})["attention_jobs"] == 0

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

        summary = fleet.fleet_summary(db_session, {printer.id})

        assert (summary["queued_jobs"], summary["attention_jobs"]) == (2, 2)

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

        summary = fleet.fleet_summary(db_session, {printer.id})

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

        summary = fleet.fleet_summary(db_session, {printer.id})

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

        row = _row(fleet.fleet_summary(db_session, {printer.id}), printer)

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

        row = _row(fleet.fleet_summary(db_session, {printer.id}), printer)

        assert (row["next_job_id"], row["next_priority"]) == (rush.id, JobPriority.RUSH)


def _drop_planner_statistics(session: Session) -> None:
    connection = session.connection()
    if connection.exec_driver_sql(
        "SELECT 1 FROM sqlite_schema WHERE name = 'sqlite_stat1'"
    ).first():
        connection.exec_driver_sql("DELETE FROM sqlite_stat1")
        # The planner keeps the statistics it loaded until told to reload them.
        connection.exec_driver_sql("ANALYZE sqlite_schema")
    session.commit()


@pytest.fixture
def no_planner_statistics(db_session: Session) -> Iterator[None]:
    """Start from an installed vault's planner, which has no statistics.

    Other tests ANALYZE the shared database and the per-test wipe keeps
    ``sqlite_stat1``, so their estimates for empty tables would pick this plan.
    """
    _drop_planner_statistics(db_session)
    yield
    _drop_planner_statistics(db_session)


@pytest.mark.usefixtures("no_planner_statistics")
class TestFleetSummaryWork:
    # PrintStash never gathers statistics, but an operator may ANALYZE a vault.
    @pytest.mark.parametrize(
        "analyzed", [False, True], ids=["without-statistics", "after-analyze"]
    )
    def test_work_stays_flat_as_print_history_grows(
        self, db_session: Session, analyzed: bool
    ) -> None:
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
        # The history builder gives each Model one G-code Artifact, so each
        # history batch takes fresh Models of its own.
        seeded_after = db_session.exec(select(func.max(Model.id))).one() or 0
        build_library_at_scale(db_session, collections=1, models=40)
        model_ids = list(
            db_session.exec(
                select(Model.id).where(Model.id > seeded_after).order_by(Model.id)
            ).all()
        )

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
            if analyzed:
                db_session.connection().exec_driver_sql("ANALYZE")
                db_session.commit()
            db_session.expire_all()
            with sqlite_work(db_session) as work:
                summary = fleet.fleet_summary(db_session, ids)  # type: ignore[arg-type]
            return summary, work.instructions

        added = 2000
        small, small_work = summary_work(20, model_ids[:20])
        large, large_work = summary_work(added, model_ids[20:])

        # 1 in 20 history rows fails; failures need attention, the rest is history.
        assert (small["attention_jobs"], large["attention_jobs"]) == (1, 101)
        assert small["printers"] == large["printers"]
        # Reading a history row costs SQLite about 85 instructions; counting a
        # failure from its covering index costs a few. Budget one per added row.
        assert large_work - small_work <= added
