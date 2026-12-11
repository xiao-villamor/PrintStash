"""Record and resolve the identity acknowledged by a Moonraker upload."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlmodel import Session, col, func, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    SENTINEL_MODEL_HASH,
    File,
    Model,
    OrcaPrintReceipt,
    Printer,
    PrinterProvider,
    PrinterRole,
    PrintJob,
    PrintJobState,
    User,
)
from app.db.scopes import live
from app.db.transactions import begin_write
from app.modules.identity import printer_rbac


def origin(value: str) -> tuple[str, str, int]:
    url = urlsplit(value if "://" in value else f"http://{value}")
    if url.scheme not in ("http", "https") or not url.hostname:
        raise ValueError("invalid printer address")
    return url.scheme, url.hostname, url.port or (443 if url.scheme == "https" else 80)


class DirectPrint(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    source_id: int = Field(gt=0)
    plate_index: int = Field(ge=1, le=1000)
    plate_name: str = Field(default="", max_length=96)
    printer_origin: str = Field(max_length=512)
    remote_filename: str = Field(min_length=1, max_length=512)
    remote_modified: float = Field(gt=0)
    remote_size: int = Field(gt=0)

    @field_validator("remote_filename")
    @classmethod
    def validate_remote_filename(cls, value: str) -> str:
        path = PurePosixPath(value)
        if (
            path.is_absolute()
            or ".." in path.parts
            or str(path) != value
            or "\\" in value
        ):
            raise ValueError("expected a relative file path")
        if any(ord(character) < 32 for character in value):
            raise ValueError("invalid character in path")
        return value


def parse_direct_print(value: str) -> DirectPrint:
    try:
        if len(value) > 4096:
            raise ValueError("direct print payload too large")
        result = DirectPrint.model_validate_json(value)
        origin(result.printer_origin)
        return result
    except (ValidationError, ValueError) as exc:
        raise OperationError("orca_direct_print_invalid") from exc


def resolve_printer(session: Session, user: User, address: str) -> int:
    expected = origin(address)
    matches = []
    for printer in session.exec(
        select(Printer).where(
            live(Printer), Printer.provider == PrinterProvider.MOONRAKER
        )
    ):
        try:
            if origin(printer.moonraker_url) == expected:
                matches.append(printer)
        except ValueError:
            continue
    if len(matches) != 1 or matches[0].id is None:
        raise OperationError(
            "orca_direct_printer_not_resolved", kind=ErrorKind.NOT_FOUND
        )
    printer_id = matches[0].id
    printer_rbac.require_printer_role(session, user, printer_id, PrinterRole.PRINT)
    return printer_id


def receipt_key(printer_id: int, filename: str, modified: float, size: int) -> str:
    values = [printer_id, filename, float(modified).hex(), size]
    return sha256(
        json.dumps(values, ensure_ascii=True, separators=(",", ":")).encode()
    ).hexdigest()


def store_receipt(
    session: Session, details: DirectPrint, printer_id: int, file_id: int
) -> OrcaPrintReceipt:
    row = OrcaPrintReceipt(
        key=receipt_key(
            printer_id,
            details.remote_filename,
            details.remote_modified,
            details.remote_size,
        ),
        printer_id=printer_id,
        source_id=details.source_id,
        file_id=file_id,
        plate_index=details.plate_index,
        printer_origin=details.printer_origin,
        remote_filename=details.remote_filename,
        remote_modified=details.remote_modified,
        remote_size=details.remote_size,
    )
    session.add(row)
    return row


def verify_replay(
    session: Session, file: File, details: DirectPrint, printer_id: int, digest: str
) -> None:
    receipt = session.get(
        OrcaPrintReceipt,
        receipt_key(
            printer_id,
            details.remote_filename,
            details.remote_modified,
            details.remote_size,
        ),
    )
    if (
        receipt is None
        or receipt.file_id != file.id
        or receipt.source_id != details.source_id
        or receipt.plate_index != details.plate_index
        or file.sha256 != digest
        or file.deleted_at is not None
    ):
        raise OperationError("orca_direct_upload_conflict", kind=ErrorKind.CONFLICT)


class HistoryMetadata(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    size: int = Field(gt=0)
    modified: float = Field(gt=0)


class HistoryRun(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    job_id: str = Field(min_length=1, max_length=255)
    filename: str = Field(min_length=1, max_length=512)
    start_time: float = Field(gt=0, lt=253402300799)
    end_time: float | None = Field(default=None, gt=0, lt=253402300799)
    print_duration: int | float | None = Field(default=None, ge=0)
    filament_used: float | None = Field(default=None, ge=0)
    status: str
    metadata: HistoryMetadata

    def key(self, printer_id: int) -> str:
        return receipt_key(
            printer_id, self.filename, self.metadata.modified, self.metadata.size
        )


_STATES = {
    "in_progress": PrintJobState.PRINTING,
    "completed": PrintJobState.COMPLETED,
    "cancelled": PrintJobState.CANCELLED,
    "error": PrintJobState.FAILED,
    "interrupted": PrintJobState.FAILED,
    "klippy_shutdown": PrintJobState.FAILED,
    "klippy_disconnect": PrintJobState.FAILED,
}


def _timestamp(value: float) -> datetime:
    return datetime.fromtimestamp(value, tz=timezone.utc).replace(tzinfo=None)


def reconcile_since(session: Session, printer_id: int) -> float | None:
    return session.exec(
        select(func.min(OrcaPrintReceipt.remote_modified)).where(
            OrcaPrintReceipt.printer_id == printer_id
        )
    ).one()


def apply_history(session: Session, printer_id: int, history: list[dict]) -> int:
    """Prove a file match from the upload and history records, then upsert the run."""
    runs = []
    for item in history:
        try:
            run = HistoryRun.model_validate(item)
        except ValidationError:
            continue
        if run.status in _STATES and run.start_time >= run.metadata.modified:
            runs.append(run)
    if not runs:
        return 0

    begin_write(session, immediate=True)
    printer = session.exec(
        select(Printer).where(Printer.id == printer_id, live(Printer)).with_for_update()
    ).first()
    if printer is None or printer.provider != PrinterProvider.MOONRAKER:
        return 0
    unattributed_model_id = session.exec(
        select(col(Model.id)).where(Model.hash == SENTINEL_MODEL_HASH)
    ).one_or_none()
    receipts = {
        receipt.key: (receipt, file)
        for receipt, file in session.exec(
            select(OrcaPrintReceipt, File)
            .join(File, col(File.id) == col(OrcaPrintReceipt.file_id))
            .join(Model, col(Model.id) == col(File.model_id))
            .where(
                col(OrcaPrintReceipt.key).in_({run.key(printer_id) for run in runs}),
                live(File),
                live(Model),
            )
        )
        if origin(receipt.printer_origin) == origin(printer.moonraker_url)
    }
    changed = 0
    for run in sorted(runs, key=lambda value: value.start_time):
        matched = receipts.get(run.key(printer_id))
        if matched is None:
            continue
        receipt, file = matched
        assert file.id is not None
        started = _timestamp(run.start_time)
        finished = _timestamp(run.end_time) if run.end_time is not None else None
        state = _STATES[run.status]
        # IDs can be reused after a printer-side history reset.
        job = session.exec(
            select(PrintJob).where(
                PrintJob.printer_id == printer_id,
                PrintJob.provider_job_id == run.job_id,
                PrintJob.started_at == started,
            )
        ).first()
        if job is not None:
            # Generic history sync can record the same run before the upload
            # receipt is reconciled. Promote its unattributed row in place.
            unattributed = (
                unattributed_model_id is not None
                and job.model_id == unattributed_model_id
                and job.source == "printer_history"
            )
            if job.deleted_at is not None or not (
                unattributed or live_job_matches(job, file.id)
            ):
                continue
        if job is None:
            candidates = session.exec(
                select(PrintJob).where(
                    PrintJob.printer_id == printer_id,
                    PrintJob.remote_filename == run.filename,
                    col(PrintJob.provider_job_id).is_(None),
                    col(PrintJob.started_at) >= started - timedelta(seconds=3),
                    col(PrintJob.started_at)
                    <= (finished or started) + timedelta(seconds=3),
                    live(PrintJob),
                )
            ).all()
            plausible = [row for row in candidates if live_job_matches(row, file.id)]
            if len(plausible) > 1:
                continue
            job = (
                plausible[0]
                if plausible
                else PrintJob(
                    printer_id=printer_id,
                    model_id=file.model_id,
                    file_id=file.id,
                    remote_filename=run.filename,
                    source="printer_history",
                )
            )
        elif job.file_id == file.id and job.finished_at is not None:
            continue
        job.file_id = file.id
        job.model_id = file.model_id
        job.plate_index = receipt.plate_index
        job.provider_job_id = run.job_id
        job.provider_started_at = started
        job.started_at = started
        job.artifact_evidence = "vault"
        if state != PrintJobState.PRINTING or job.state != PrintJobState.PAUSED:
            job.state = state
        job.finished_at = finished
        job.actual_duration_s = (
            int(run.print_duration) if run.print_duration is not None else None
        )
        job.filament_used_mm = run.filament_used
        session.add(job)
        changed += 1
    if changed:
        session.commit()
    return changed


def live_job_matches(job: PrintJob, file_id: int) -> bool:
    return job.file_id == file_id or (
        job.source == "external" and job.artifact_evidence == "metadata_only"
    )
