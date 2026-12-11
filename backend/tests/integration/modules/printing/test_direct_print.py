"""Moonraker history is attributed only to the acknowledged Orca upload."""

from datetime import datetime, timezone

import pytest
from printstash_core.printers.moonraker_runs import run_from_history_job
from sqlmodel import select

from app.db.models import FileType, PrintJob
from app.modules.printing import direct_print, job_import
from app.modules.printing.direct_print import DirectPrint, store_receipt
from tests.factories import build_file, build_model, build_printer


@pytest.mark.parametrize("generic_first", [False, True])
def test_history_preserves_each_attempt_for_the_acknowledged_revision(
    db_session, generic_first
):
    printer = build_printer(db_session, moonraker_url="http://printer.example:7125")
    model = build_model(db_session)
    source = build_file(db_session, model, file_type=FileType.THREE_MF)
    revision = build_file(db_session, model, file_type=FileType.GCODE, version=2)
    path = "folder/project.gcode.3mf"
    receipt = DirectPrint(
        source_id=source.id,
        plate_index=2,
        printer_origin=printer.moonraker_url,
        remote_filename=path,
        remote_modified=1700000000.25,
        remote_size=1024,
    )
    store_receipt(db_session, receipt, printer.id, revision.id)
    db_session.commit()
    history = [
        {
            "job_id": "000001",
            "filename": path,
            "start_time": 1700000010.25,
            "end_time": 1700000015.25,
            "status": "cancelled",
            "print_duration": 5,
            "metadata": {"size": 1024, "modified": 1700000000.25},
        },
        {
            "job_id": "000002",
            "filename": path,
            "start_time": 1700000100.25,
            "end_time": 1700000160.25,
            "status": "completed",
            "print_duration": 60,
            "metadata": {"size": 1024, "modified": 1700000000.25},
        },
        {
            "job_id": "000003",
            "filename": path,
            "start_time": 1700000200.25,
            "end_time": 1700000210.25,
            "status": "completed",
            "print_duration": 10,
            "metadata": {"size": 1024, "modified": 1700000190.25},
        },
    ]
    runs = tuple(
        run for row in history if (run := run_from_history_job(row)) is not None
    )
    if generic_first:
        job_import.import_runs(
            db_session, printer_id=printer.id, runs=runs, spoolman={}
        )
    for _ in range(2):
        direct_print.apply_history(db_session, printer.id, history)
    job_import.import_runs(db_session, printer_id=printer.id, runs=runs, spoolman={})
    all_rows = db_session.exec(
        select(PrintJob).where(PrintJob.printer_id == printer.id)
    ).all()
    assert sorted(row.provider_job_id for row in all_rows) == [
        "000001",
        "000002",
        "000003",
    ]
    rows = db_session.exec(select(PrintJob).where(PrintJob.model_id == model.id)).all()
    assert {
        (row.provider_job_id, row.state.value, row.file_id, row.plate_index)
        for row in rows
    } == {
        ("000001", "cancelled", revision.id, 2),
        ("000002", "completed", revision.id, 2),
    }
    assert len(rows) == 2
    assert {row.actual_duration_s for row in rows} == {5, 60}
    assert {row.started_at.replace(tzinfo=timezone.utc) for row in rows} == {
        datetime.fromtimestamp(1700000010.25, timezone.utc),
        datetime.fromtimestamp(1700000100.25, timezone.utc),
    }
