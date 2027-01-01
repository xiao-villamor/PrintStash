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

from sqlalchemy import func, insert, update
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    DesignVersion,
    DesignVersionOrigin,
    File,
    FileType,
    Model,
    PrintJob,
    PrintJobState,
)

_BATCH = 1000


def _columns(row: File | PrintJob) -> dict:
    return {
        column.name: getattr(row, column.name)
        for column in row.__table__.columns  # type: ignore[attr-defined]
    }


def _active_versions(session: Session, model_ids: Sequence[int]) -> dict[int, int]:
    """Each Model's active Design Version, creating v1 in bulk where absent."""
    active: dict[int, int | None] = {}
    for start in range(0, len(model_ids), _BATCH):
        active.update(
            session.exec(
                select(Model.id, Model.active_design_version_id).where(
                    col(Model.id).in_(model_ids[start : start + _BATCH])
                )
            ).all()
        )
    missing = [model_id for model_id in model_ids if active.get(model_id) is None]
    for start in range(0, len(missing), _BATCH):
        chunk = missing[start : start + _BATCH]
        session.execute(
            insert(DesignVersion.__table__),  # type: ignore[arg-type]
            [
                {
                    "model_id": model_id,
                    "number": 1,
                    "origin": DesignVersionOrigin.CREATED.value,
                    "created_at": utcnow(),
                }
                for model_id in chunk
            ],
        )
        for model_id, version_id in session.exec(
            select(DesignVersion.model_id, DesignVersion.id).where(
                col(DesignVersion.model_id).in_(chunk)
            )
        ).all():
            active[model_id] = version_id
        session.execute(
            update(Model)  # pyright: ignore[reportCallIssue]
            .where(col(Model.id).in_(chunk))
            .values(
                active_design_version_id=select(DesignVersion.id)
                .where(DesignVersion.model_id == Model.id)
                .scalar_subquery(),
                next_design_version_number=2,
            )
        )
    return {model_id: int(version_id) for model_id, version_id in active.items()}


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
    versions = _active_versions(session, model_ids)
    first_file = (session.exec(select(func.max(File.id))).one() or 0) + 1
    file_template = _columns(
        File(
            model_id=0,
            design_version_id=0,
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
                "design_version_id": versions[model_id],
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
                "start_time_known": True,
                "finish_time_known": True,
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
