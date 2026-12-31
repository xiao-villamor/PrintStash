"""Start an existing remote file under the same lease as a direct upload."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

from printstash_core.printers import FileRefusal, StartRefusal
from printstash_core.printers.contracts import ProjectPrintClient
from sqlmodel import Session, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    CollectionRole,
    File,
    Printer,
    PrinterProvider,
    PrinterRole,
    PrintJob,
    PrintJobState,
    User,
)
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.modules.media.sliced_gcode import is_sliced_filename
from app.modules.printing import (
    dispatch,
    dispatch_leases,
    feed_assignments,
    materials,
    printer_refusals,
    production_costing,
    start_options,
    unattributed,
)
from app.modules.printing.dispatch_readiness import require_ready_to_start
from app.modules.printing.printer_files import confirmed_revision_id, find_printer_file
from app.modules.printing.printer_jobs import start_failure_code
from app.modules.printing.printer_provider import PrinterProviderClient
from app.schemas.printers import PrintJobRead, StartPrinterFile


@dataclass(frozen=True, slots=True)
class _Selection:
    file_id: int | None
    plate_index: int | None
    project: bool
    remote_path: str


def _select(
    session: Session,
    current_user: User,
    p: Printer,
    provider: PrinterProviderClient,
    payload: StartPrinterFile,
) -> _Selection:
    printer_id = stored_id(p)
    stored_remote = find_printer_file(session, p, payload.remote_filename)
    confirmed_id = (
        confirmed_revision_id(session, stored_remote) if stored_remote else None
    )
    requested_id = payload.file_id
    if confirmed_id is not None:
        if requested_id is not None and requested_id != confirmed_id:
            raise OperationError("file_not_found", kind=ErrorKind.NOT_FOUND)
        requested_id = confirmed_id

    file_row = None
    if requested_id is not None:
        file_row = dispatch.require_live_gcode(session, requested_id)
    elif stored_remote is not None and stored_remote.file_id is not None:
        file_row = session.exec(
            select(File).where(File.id == stored_remote.file_id, live(File))
        ).first()
    if file_row is not None:
        dispatch.require_file_role(session, current_user, file_row, CollectionRole.EDIT)

    native_project = (
        p.provider == PrinterProvider.BAMBU_LAN
        and payload.remote_filename.lower().endswith(".3mf")
    )
    if native_project:
        if (
            not isinstance(provider, ProjectPrintClient)
            or stored_remote is None
            or stored_remote.plate_index is None
            or file_row is None
            or stored_remote.file_id != file_row.id
            or not is_sliced_filename(file_row.original_filename)
            or confirmed_id is None
        ):
            raise OperationError(
                "artifact_format_not_supported", kind=ErrorKind.CONFLICT
            )
        if (
            materials.compatibility_for_printer(
                session, confirmed_id, printer_id, stored_remote.plate_index
            ).verdict
            == "mismatch"
        ):
            raise OperationError(
                "material_mismatch_confirmation_required", kind=ErrorKind.CONFLICT
            )
    elif (
        p.provider == PrinterProvider.BAMBU_LAN
        and not payload.remote_filename.lower().endswith((".gcode", ".g", ".gco"))
    ):
        raise OperationError("artifact_format_not_supported", kind=ErrorKind.CONFLICT)

    known_id = file_row.id if file_row is not None else None
    selected_index = (
        stored_remote.plate_index
        if stored_remote is not None
        and known_id is not None
        and stored_remote.file_id == known_id
        else None
    )
    feed_assignments.validate(
        session, p, known_id, selected_index, payload.feed_assignment
    )
    start_options.validate(
        p, selected_index if native_project else None, payload.start_options
    )
    return _Selection(
        known_id,
        selected_index,
        native_project,
        stored_remote.remote_filename if stored_remote else payload.remote_filename,
    )


async def start_printer_file(
    printer_id: int,
    payload: StartPrinterFile,
    current_user: User,
    session: Session,
    *,
    provider_builder: Callable[[Printer], PrinterProviderClient],
) -> PrintJobRead:
    """Authorize the selection before I/O, then check readiness under the dispatch lease."""
    p = dispatch.require_printer_role(
        session, current_user, printer_id, PrinterRole.PRINT
    )
    printer_refusals.require_startable(p)
    dispatch_leases.require_released_bed(session, printer_id)
    provider = provider_builder(p)
    if not provider.capabilities.can_start:
        raise OperationError(
            "operation_not_supported_for_provider", kind=ErrorKind.CONFLICT
        )
    authority = dispatch_leases.DispatchAuthority.capture(p, current_user)
    selection = _select(session, current_user, p, provider, payload)
    known_id = selection.file_id
    selected_index = selection.plate_index
    native_project = selection.project
    file_row = None
    introduces_placeholder = known_id is None and not unattributed.exists(session)
    await dispatch.ask_before_recording(session, printer_id, provider)

    if known_id is not None:
        file_row = session.get(File, known_id)
        if file_row is None:
            raise OperationError("file_not_found", kind=ErrorKind.NOT_FOUND)
        file_id = known_id
        model_id = file_row.model_id
        source = "vault"
    else:
        file_id, model_id = unattributed.ensure_unattributed_artifact(session)
        source = "external"

    job = PrintJob(
        printer_id=printer_id,
        file_id=file_id,
        model_id=model_id,
        remote_filename=payload.remote_filename,
        plate_index=selected_index,
        state=PrintJobState.UPLOADING,
        source=source,
    )
    production_costing.launch_job_cost(session, p, job, file_row)
    session.add(job)
    session.flush()
    attempt = dispatch_leases.DispatchAttempt.of(job)
    job_id = attempt.job_id
    if not dispatch_leases.acquire(session, printer_id, job_id):
        session.rollback()
        raise OperationError(StartRefusal.NOT_READY.value, kind=ErrorKind.CONFLICT)
    if native_project:
        job.provider_job_id = dispatch_leases.project_subtask_id(session, printer_id)
    assert current_user.id is not None
    if payload.feed_assignment:
        feed_assignments.replace(session, job, payload.feed_assignment, current_user.id)
    start_options.choose(session, job, payload.start_options)

    subtask_id = job.provider_job_id
    feeds = feed_assignments.project_feeds(session, job) if native_project else None
    session.commit()

    last_run = await dispatch.answer_before_start(
        session,
        attempt,
        printer_id,
        require_ready_to_start(provider),
        introduced_placeholder=introduces_placeholder,
    )

    try:
        requested_at = await asyncio.to_thread(
            dispatch_leases.begin_start,
            attempt,
            authority=authority,
            last_run=last_run,
        )
        if (
            native_project
            and isinstance(provider, ProjectPrintClient)
            and selected_index is not None
            and subtask_id is not None
        ):
            await provider.start_project(
                payload.remote_filename,
                selected_index,
                subtask_id,
                feeds=feeds,
                on_validated=partial(feed_assignments.persist_start_evidence, job_id),
            )
        else:
            await provider.start(selection.remote_path)
    except OperationError as exc:
        dispatch_leases.fail(session, attempt, exc.code)
        session.commit()
        raise
    except Exception as exc:
        code = start_failure_code(exc)
        dispatch_leases.fail(session, attempt, code)
        session.commit()
        raise OperationError(
            code,
            kind=ErrorKind.CONFLICT
            if code in StartRefusal
            or code in FileRefusal
            or code == dispatch_leases.REVISION_UNAVAILABLE
            or code.startswith("feed_")
            else ErrorKind.UPSTREAM,
        ) from exc

    dispatch_leases.confirm_start(session, job_id, requested_at)
    session.commit()
    session.refresh(job)

    return dispatch.dispatch_receipt(
        session, job, current_user, include_feeds=bool(payload.feed_assignment)
    )
