"""Preserve an administrator-selected card video with one completed attempt."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryFile
from typing import BinaryIO

from printstash_core.printers.bambu import BambuClient
from printstash_core.printers.bambu_storage import CardFolder
from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    JobKind,
    LaneName,
    Printer,
    PrinterProvider,
    PrinterRole,
    PrintJob,
    PrintJobState,
    PrintTimelapse,
    User,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.modules.identity import printer_rbac
from app.modules.printing.card_files import CardAccess
from app.modules.printing.printer_provider import get_provider_client
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_deletion import (
    enqueue_prepared_owned_deletion,
    prepare_owned_key_deletion,
)
from app.modules.storage.storage_ownership import (
    abandon_publication,
    adopt_publication,
    prepare_stream,
)
from app.modules.work import service
from app.modules.work.async_steps import run_async
from app.modules.work.contracts import JobContext, JobDefinition, Step
from app.modules.work.submission import nudge_after_commit

MAX_BYTES = 512 * 1024 * 1024
_FOLDER = CardFolder.TIMELAPSE


def authorize(session: Session, user: User, printer_id: int, job_id: int) -> Printer:
    printer_rbac.require_printer_role(session, user, printer_id, PrinterRole.ADMIN)
    printer = session.get(Printer, printer_id)
    job = session.exec(
        select(PrintJob).where(
            PrintJob.id == job_id, PrintJob.printer_id == printer_id, live(PrintJob)
        )
    ).first()
    if (
        not printer
        or not job
        or printer.provider != PrinterProvider.BAMBU_LAN
        or job.state != PrintJobState.COMPLETED
    ):
        raise OperationError("print_job_not_found", kind=ErrorKind.NOT_FOUND)
    return printer


def attach(session: Session, video: PrintTimelapse) -> None:
    if video.size_bytes > MAX_BYTES:
        raise OperationError("timelapse_too_large", kind=ErrorKind.TOO_LARGE)
    if (
        Path(video.name).suffix.lower() not in {".mp4", ".avi"}
        or Path(video.name).name != video.name
    ):
        raise OperationError("invalid_timelapse")
    try:
        session.add(video)
        session.flush()
        service.request(
            session,
            definition=JobKind.PRINTING_TIMELAPSE,
            subject_key=video.token,
            owner_user_id=video.requested_by,
        )
        nudge_after_commit(session, JobKind.PRINTING_TIMELAPSE)
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise OperationError(
            "timelapse_already_selected", kind=ErrorKind.CONFLICT
        ) from exc


def remove(session: Session, job_id: int, token: str) -> None:
    video = session.get(PrintTimelapse, job_id)
    if not video or video.token != token or (not video.failed and not video.sha256):
        raise OperationError("edit_conflict", kind=ErrorKind.CONFLICT)
    backend = get_backend()
    prepared = (
        prepare_owned_key_deletion(
            session,
            backend,
            backend.print_photo_key(job_id, token),
            required_proof=True,
            resource_kind="print_timelapse",
            resource_id=job_id,
        )
        if video.sha256
        else None
    )
    removed = session.scalar(
        delete(PrintTimelapse)
        .where(col(PrintTimelapse.token) == token)
        .returning(col(PrintTimelapse.job_id))
    )
    if removed is None:
        raise OperationError("edit_conflict", kind=ErrorKind.CONFLICT)
    if prepared:
        enqueue_prepared_owned_deletion(session, prepared, required_proof=True)
    session.commit()


def _pending(token: str):
    return (
        col(PrintTimelapse.token) == token,
        col(PrintTimelapse.sha256).is_(None),
        col(PrintTimelapse.failed).is_(False),
    )


def _failed(session: Session, token: str) -> None:
    session.execute(update(PrintTimelapse).where(*_pending(token)).values(failed=True))


def _verify(client: BambuClient, access: CardAccess, video: PrintTimelapse) -> None:
    files = run_async(client.list_folder(_FOLDER))
    if not any(
        f.name == video.name
        and f.size == video.size_bytes
        and access.deletion_etag(_FOLDER, f) == video.card_etag
        for f in files
    ):
        raise OperationError("timelapse_changed", kind=ErrorKind.CONFLICT)


def _copy(
    ctx: JobContext,
    video: PrintTimelapse,
    client: BambuClient,
    access: CardAccess,
    target: BinaryIO,
) -> str:
    _verify(client, access, video)
    opened = run_async(client.open_file(_FOLDER, video.name))
    digest = sha256()
    try:
        for index, chunk in enumerate(opened.chunks):
            if target.tell() + len(chunk) > video.size_bytes or (
                index % 64 == 0 and ctx.cancelled()
            ):
                raise OperationError("timelapse_interrupted")
            target.write(chunk)
            digest.update(chunk)
    finally:
        opened.close()
    if target.tell() != video.size_bytes:
        raise OperationError("timelapse_incomplete")
    _verify(client, access, video)
    target.seek(0)
    return digest.hexdigest()


def _save(ctx: JobContext) -> None:
    from app.modules.printing.jobs import provider_builder

    factory = get_session_factory()
    with factory.scoped_session() as session:
        video = session.exec(
            select(PrintTimelapse).where(*_pending(ctx.subject_key))
        ).first()
        if video is None:
            return
        user = session.get(User, video.requested_by)
        job = session.get(PrintJob, video.job_id)
        if not user or not user.is_active or not job or job.printer_id is None:
            raise OperationError("timelapse_unavailable")
        printer = authorize(session, user, job.printer_id, video.job_id)
        access = CardAccess.of(printer)
        client = get_provider_client(printer, registry=provider_builder())
        if not isinstance(client, BambuClient):
            raise OperationError("operation_not_supported_for_provider")
        session.expunge(video)
    with TemporaryFile() as target:
        digest = _copy(ctx, video, client, access, target)
        backend = get_backend()
        with factory.scoped_session() as session:
            candidate = prepare_stream(
                session,
                backend,
                backend.print_photo_key(video.job_id, video.token),
                target,
                object_kind="print_timelapse",
                expected_size=video.size_bytes,
                sha256=digest,
            )
            try:
                saved = session.scalar(
                    update(PrintTimelapse)
                    .where(*_pending(video.token))
                    .values(sha256=digest)
                    .returning(col(PrintTimelapse.job_id))
                )
                if saved is None:
                    raise OperationError("timelapse_interrupted")
                adopt_publication(session, candidate)
                session.commit()
            except Exception:
                session.rollback()
                abandon_publication(session, candidate)
                raise


def definition() -> JobDefinition:
    return JobDefinition(
        name=JobKind.PRINTING_TIMELAPSE,
        lane=LaneName.NETWORK,
        label="Save print timelapse",
        steps=(Step("printing.timelapse.save", _save),),
        cancel=_failed,
        on_failure=lambda session, subject, _error: _failed(session, subject),
    )
