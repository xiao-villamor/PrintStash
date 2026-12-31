"""Printer inventory and recent print history for one accessible Model."""

from __future__ import annotations

from collections import Counter
from typing import TypedDict

from sqlalchemy import select as sa_select
from sqlalchemy.orm import Session as SASession
from sqlmodel import Session, col, select

from app.db.models import (
    File,
    FileType,
    Metadata,
    Printer,
    PrinterFile,
    PrintFailure,
    PrintJob,
)
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.modules.analytics.print_facts import projected_failure_category
from app.modules.printing import costing, print_photos, print_reviews, print_spools
from app.modules.printing.printer_faults import recorded_fault
from app.modules.printing.printer_jobs import reproducibility_payload
from app.modules.printing.sent_files import is_print
from app.schemas.models import (
    ModelPrinterFileRead,
    ModelPrintJobRead,
    PrintJobFaultRead,
)
from app.schemas.print_spools import (
    PlannedSpoolRead,
    PrintJobSpoolsRead,
    ReportedSpoolRead,
)
from app.schemas.production_costing import JobProductionCost


def printer_files(session: Session, model_id: int) -> list[ModelPrinterFileRead]:
    rows = session.exec(
        select(PrinterFile, Printer)
        .join(File, col(File.id) == PrinterFile.file_id)
        .join(Printer, col(Printer.id) == PrinterFile.printer_id)
        .where(
            File.model_id == model_id,
            File.file_type == FileType.GCODE,
            live(Printer),
        )
        .order_by(
            col(Printer.name), col(PrinterFile.remote_filename), col(PrinterFile.id)
        )
    ).all()
    files: list[ModelPrinterFileRead] = []
    for row, printer in rows:
        if row.file_id is None:
            raise RuntimeError("Joined printer file has no linked file")
        files.append(
            ModelPrinterFileRead(
                file_id=row.file_id,
                printer_id=stored_id(printer),
                printer_name=printer.name,
                remote_filename=row.name_on_storage,
                matched_by=row.matched_by,
                last_seen_at=row.last_seen_at,
                missing_since=row.missing_since,
            )
        )
    return files


class _SpoolFields(TypedDict):
    planned_spools: list[PlannedSpoolRead]
    reported_spools: list[ReportedSpoolRead]


def spool_fields(spools: print_spools.AttemptSpools) -> _SpoolFields:
    read = PrintJobSpoolsRead.of(spools)
    return {"planned_spools": read.planned, "reported_spools": read.reported}


def gcode_revision_numbers(session: Session, model_id: int) -> dict[int, int]:
    """Derived 1-based revision numbers for live G-code files within each Design Version."""
    gcode_files = session.exec(
        select(File)
        .where(File.model_id == model_id, live(File), File.file_type == FileType.GCODE)
        .order_by(col(File.version), col(File.id))
    ).all()
    counts: Counter[int] = Counter()
    numbers: dict[int, int] = {}
    for gcode in gcode_files:
        counts[gcode.design_version_id] += 1
        numbers[stored_id(gcode)] = counts[gcode.design_version_id]
    return numbers


def _recent_print_jobs(session: SASession, model_id: int):
    return session.execute(
        sa_select(
            PrintJob,
            Printer,
            File,
            Metadata,
            projected_failure_category(),
            is_print(),
        )
        .outerjoin(Printer, col(Printer.id) == PrintJob.printer_id)
        .join(File, col(File.id) == PrintJob.file_id)
        .outerjoin(PrintFailure, col(PrintFailure.job_id) == col(PrintJob.id))
        .outerjoin(Metadata, col(Metadata.file_id) == File.id)
        .where(
            PrintJob.model_id == model_id,
            live(PrintJob),
        )
        .order_by(col(PrintJob.created_at).desc(), col(PrintJob.id))
        .limit(50)
    ).all()


def recent_jobs(session: Session, model_id: int) -> list[ModelPrintJobRead]:
    rows = _recent_print_jobs(session, model_id)
    if not rows:
        return []
    revision_numbers = gcode_revision_numbers(session, model_id)
    profiles = (
        costing.cost_profiles(session)
        if any(job.filament_used_g is not None for job, *_ in rows)
        else []
    )
    job_ids = [stored_id(job) for job, *_ in rows]
    spools = print_spools.spools_for_jobs(session, job_ids)
    photos = print_photos.finish_photo_ids(session, job_ids)
    reviews = print_reviews.for_jobs(
        session, {stored_id(job): print_reviews.Run.of(job) for job, *_ in rows}
    )
    return [
        ModelPrintJobRead(
            id=stored_id(job),
            printer_id=job.printer_id,
            printer_name=(
                printer.name
                if printer is not None
                else (job.printer_name or "Unknown printer")
            ),
            file_id=job.file_id,
            remote_filename=job.remote_filename,
            source=job.source,
            external_display_name=job.external_display_name,
            artifact_evidence=job.artifact_evidence,
            gcode_revision_number=revision_numbers.get(job.file_id),
            revision_label=file.revision_label,
            state=job.state,
            material_type=md.material_type if md else None,
            error=job.error,
            fault=PrintJobFaultRead.model_validate(fault)
            if (fault := recorded_fault(printer, job))
            else None,
            failure_category=failure_category,
            filament_used_g=job.filament_used_g,
            actual_duration_s=job.actual_duration_s,
            production_cost=(
                JobProductionCost.model_validate(job.production_cost)
                if job.production_cost is not None
                else None
            ),
            filament_cost=costing.filament_cost_for_job(
                profiles, md, job.filament_used_g, job.spool_filament_id
            ),
            spool_id=job.spool_id,
            spool_name=job.spool_name,
            **spool_fields(spools.get(stored_id(job), print_spools.EMPTY)),
            plate_index=job.plate_index,
            batch_id=job.batch_id,
            finish_photo_id=photos.get(stored_id(job)),
            **reviews[stored_id(job)],
            is_print=printed,
            started_at=job.started_at,
            finished_at=job.finished_at,
            elapsed_known=job.elapsed_known,
            created_at=job.created_at,
            **reproducibility_payload(
                job,
                file_type=file.file_type,
                download_url=(
                    f"/api/v1/files/{job.file_id}/download"
                    if job.source != "external"
                    or job.artifact_evidence.endswith("_archived")
                    else None
                ),
            ),
        )
        for job, printer, file, md, failure_category, printed in rows
    ]
