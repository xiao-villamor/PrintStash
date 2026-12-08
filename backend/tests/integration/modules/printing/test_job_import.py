"""Tests for services.job_import.import_print_jobs_from_printer."""

from __future__ import annotations

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, patch

from sqlmodel import Session, select

from app.db.models import File, FileType, Printer, PrintJob, PrintJobState
from app.modules.printing import job_import
from tests.factories import build_file, build_model, build_print_job, build_printer

_seed_counter = 0


def _seed_model_and_file(db_session: Session, filename: str = "Benchy.gcode") -> File:
    global _seed_counter
    _seed_counter += 1
    m = build_model(
        db_session,
        name="Model",
        slug=f"model-{_seed_counter}",
        hash=f"{_seed_counter:064x}",
    )

    f = build_file(
        db_session,
        m,
        path="/data/benchy.gcode",
        filename=filename,
        file_type=FileType.GCODE,
        version=1,
        size_bytes=100,
        sha256="c" * 64,
    )
    return f


def _seed_printer(db_session: Session) -> Printer:
    p = build_printer(db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125")
    return p


def _run_import(
    session: Session, *, model_id: int, printer_id: int, history: list[dict]
):
    with patch(
        "app.modules.printing.job_import.MoonrakerClient.get_print_history",
        new=AsyncMock(return_value=history),
    ):
        return asyncio.run(
            job_import.import_print_jobs_from_printer(
                model_id=model_id,
                printer_id=printer_id,
                moonraker_url="http://10.0.0.1:7125",
                moonraker_api_key=None,
            )
        )


class TestImportPrinterJobs:
    def test_import_keeps_distinct_runs_of_one_file(self, db_session: Session):
        f = _seed_model_and_file(db_session)
        p = _seed_printer(db_session)
        history = [
            {
                "job_id": "000002",
                "filename": "Benchy.gcode",
                "status": "completed",
                "start_time": 1700000100.25,
                "end_time": 1700000190.25,
                "print_duration": 90.0,
            },
            {
                "job_id": "000001",
                "filename": "Benchy.gcode",
                "status": "cancelled",
                "start_time": 1700000000.25,
                "end_time": 1700000010.25,
                "print_duration": 10.0,
            },
        ]

        _run_import(db_session, model_id=f.model_id, printer_id=p.id, history=history)
        _run_import(db_session, model_id=f.model_id, printer_id=p.id, history=history)

        jobs = db_session.exec(
            select(PrintJob).where(PrintJob.model_id == f.model_id)
        ).all()
        assert {(job.file_id, job.state, job.actual_duration_s) for job in jobs} == {
            (f.id, PrintJobState.CANCELLED, 10),
            (f.id, PrintJobState.COMPLETED, 90),
        }
        assert len(jobs) == 2

    def test_import_recognizes_preexisting_history_row_by_start_time(
        self, db_session: Session
    ):
        f = _seed_model_and_file(db_session)
        p = _seed_printer(db_session)
        existing = build_print_job(
            db_session,
            f,
            printer=p,
            remote_filename="Benchy.gcode",
            state=PrintJobState.COMPLETED,
        )
        existing.source = "printer_history"
        existing.started_at = datetime(2023, 11, 14, 22, 13, 20, 250000)
        db_session.commit()

        report = _run_import(
            db_session,
            model_id=f.model_id,
            printer_id=p.id,
            history=[
                {
                    "job_id": "000001",
                    "filename": "benchy.gcode",
                    "status": "completed",
                    "start_time": 1700000000.25,
                }
            ],
        )
        assert [entry.imported for entry in report] == [False]

    def test_import_accepts_job_id_reused_after_history_reset(
        self, db_session: Session
    ):
        f = _seed_model_and_file(db_session)
        p = _seed_printer(db_session)
        for started_at in (1700000000.25, 1700000100.25):
            report = _run_import(
                db_session,
                model_id=f.model_id,
                printer_id=p.id,
                history=[
                    {
                        "job_id": "000001",
                        "filename": "Benchy.gcode",
                        "status": "completed",
                        "start_time": started_at,
                    }
                ],
            )
            assert [entry.imported for entry in report] == [True]

    def test_import_waits_for_a_terminal_result(self, db_session: Session):
        f = _seed_model_and_file(db_session)
        p = _seed_printer(db_session)
        row = {
            "job_id": "000001",
            "filename": "Benchy.gcode",
            "status": "in_progress",
            "start_time": 1700000000.25,
        }

        active = _run_import(
            db_session, model_id=f.model_id, printer_id=p.id, history=[row]
        )
        assert active == []

        cancelled = _run_import(
            db_session,
            model_id=f.model_id,
            printer_id=p.id,
            history=[{**row, "status": "cancelled", "end_time": 1700000010.25}],
        )
        assert [entry.imported for entry in cancelled] == [True]
        assert db_session.exec(select(PrintJob)).one().state == PrintJobState.CANCELLED

    def test_import_dedups_case_insensitively(self, db_session: Session):
        f = _seed_model_and_file(db_session, filename="Benchy.gcode")
        p = _seed_printer(db_session)
        build_print_job(
            db_session,
            f,
            printer=p,
            remote_filename="Benchy.gcode",
            state=PrintJobState.COMPLETED,
        )

        results = _run_import(
            db_session,
            model_id=f.model_id,
            printer_id=p.id,
            history=[{"filename": "benchy.gcode", "status": "completed"}],
        )

        assert results[0].imported is False
        jobs = db_session.exec(
            select(PrintJob).where(PrintJob.model_id == f.model_id)
        ).all()
        assert len(jobs) == 1

    def test_import_is_idempotent(self, db_session: Session):
        f = _seed_model_and_file(db_session)
        p = _seed_printer(db_session)
        history = [{"filename": "Benchy.gcode", "status": "completed"}]

        _run_import(db_session, model_id=f.model_id, printer_id=p.id, history=history)
        _run_import(db_session, model_id=f.model_id, printer_id=p.id, history=history)

        jobs = db_session.exec(
            select(PrintJob).where(PrintJob.model_id == f.model_id)
        ).all()
        assert len(jobs) == 1

    def test_import_maps_moonraker_status_to_job_state(self, db_session: Session):
        f = _seed_model_and_file(db_session)
        p = _seed_printer(db_session)
        history = [
            {"filename": "Benchy.gcode", "status": "completed"},
        ]
        _run_import(db_session, model_id=f.model_id, printer_id=p.id, history=history)
        job = db_session.exec(
            select(PrintJob).where(PrintJob.model_id == f.model_id)
        ).one()
        assert job.state == PrintJobState.COMPLETED

        f2 = _seed_model_and_file(db_session, filename="Other.gcode")
        history2 = [{"filename": "Other.gcode", "status": "cancelled"}]
        _run_import(db_session, model_id=f2.model_id, printer_id=p.id, history=history2)
        job2 = db_session.exec(
            select(PrintJob).where(PrintJob.model_id == f2.model_id)
        ).one()
        assert job2.state == PrintJobState.CANCELLED

    def test_import_skips_files_not_in_this_model(self, db_session: Session):
        f = _seed_model_and_file(db_session, filename="Benchy.gcode")
        p = _seed_printer(db_session)

        results = _run_import(
            db_session,
            model_id=f.model_id,
            printer_id=p.id,
            history=[{"filename": "unrelated.gcode", "status": "completed"}],
        )

        assert results == []
        jobs = db_session.exec(
            select(PrintJob).where(PrintJob.model_id == f.model_id)
        ).all()
        assert jobs == []
