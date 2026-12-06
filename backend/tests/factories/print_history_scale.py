"""A print history at the size Statistics supports: 100,000 terminal jobs.

``build_print_job`` commits one validated row at a time, which is right for a
test's handful of jobs and far too slow for the supported volume. This builder
writes one G-code Artifact per Model and spreads terminal jobs over them in
bulk, copying the defaults of one template row the way
``library_scale.build_library_at_scale`` does.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy import func, insert
from sqlmodel import Session, select

from app.db.models import File, FileType, PrintJob, PrintJobState

_BATCH = 1000


def _columns(row: File | PrintJob) -> dict:
    return {
        column.name: getattr(row, column.name)
        for column in row.__table__.columns  # type: ignore[attr-defined]
    }


def build_print_history_at_scale(
    session: Session,
    *,
    model_ids: Sequence[int],
    printer_ids: Sequence[int],
    prints: int,
    start: datetime,
    spacing: timedelta,
) -> None:
    """Give each Model one Artifact and spread *prints* terminal jobs over them.

    Jobs rotate through *printer_ids* and finish *spacing* apart from *start*.
    One in twenty fails and one in fifty is cancelled. Commits.
    """
    if not model_ids or not printer_ids or prints < 1:
        raise ValueError("print_history_scale_shape_invalid")
    first_file = (session.exec(select(func.max(File.id))).one() or 0) + 1
    file_template = _columns(
        File(
            model_id=0,
            path="",
            original_filename="",
            file_type=FileType.GCODE,
            size_bytes=1,
            sha256="",
        )
    )
    file_ids = []
    rows = []
    for offset, model_id in enumerate(model_ids):
        file_id = first_file + offset
        file_ids.append(file_id)
        rows.append(
            file_template
            | {
                "id": file_id,
                "model_id": model_id,
                "version": 1,
                "path": f"scale/{model_id}/v1/plate.gcode",
                "original_filename": "plate.gcode",
                "sha256": hashlib.sha256(f"scale-file-{file_id}".encode()).hexdigest(),
            }
        )
        if len(rows) == _BATCH:
            session.execute(insert(File.__table__), rows)  # type: ignore[arg-type]
            rows = []
    if rows:
        session.execute(insert(File.__table__), rows)  # type: ignore[arg-type]

    first_job = (session.exec(select(func.max(PrintJob.id))).one() or 0) + 1
    job_template = _columns(PrintJob(file_id=0, model_id=0, remote_filename=""))
    rows = []
    for offset in range(prints):
        finished_at = start + offset * spacing
        state = (
            PrintJobState.FAILED
            if offset % 20 == 0
            else PrintJobState.CANCELLED
            if offset % 50 == 1
            else PrintJobState.COMPLETED
        )
        artifact = offset % len(model_ids)
        rows.append(
            job_template
            | {
                "id": first_job + offset,
                "file_id": file_ids[artifact],
                "model_id": model_ids[artifact],
                "printer_id": printer_ids[offset % len(printer_ids)],
                "remote_filename": "plate.gcode",
                "state": state,
                "progress": 1.0 if state is PrintJobState.COMPLETED else 0.4,
                "created_at": finished_at - timedelta(hours=1),
                "started_at": finished_at - timedelta(minutes=50),
                "finished_at": finished_at,
                "actual_duration_s": 3000,
                "filament_used_g": 24.0,
                "filament_g_effective": 24.0,
                "cost": 2.5,
            }
        )
        if len(rows) == _BATCH:
            session.execute(insert(PrintJob.__table__), rows)  # type: ignore[arg-type]
            rows = []
    if rows:
        session.execute(insert(PrintJob.__table__), rows)  # type: ignore[arg-type]
    session.commit()
