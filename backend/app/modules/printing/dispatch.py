"""Immediate printer dispatch with explicit product dependencies.

Authorization and artifact compatibility precede provider I/O. The persisted
UPLOADING job, terminal transfer outcome and inventory registration retain their
separate durable phases; SQL cannot roll back an accepted printer command.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Awaitable, Callable

from printstash_core.gcode import declared_print_artifact_format
from printstash_core.printers import (
    FileRefusal,
    LastRun,
    PrintArtifactFormat,
    StartRefusal,
)
from printstash_core.printers.bambu_start_options import START_OPTION_UNSUPPORTED
from sqlmodel import Session

from app.core.errors import ErrorKind, OperationError
from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import (
    CollectionRole,
    CompatibilityPolicy,
    FeedHoldReason,
    File,
    FileType,
    Model,
    Printer,
    PrinterDispatchLease,
    PrinterProvider,
    PrinterRole,
    PrintJob,
    PrintJobState,
    User,
)
from app.db.stored_ids import stored_id
from app.db.transactions import begin_write, rollback_on_failure
from app.modules.identity import printer_rbac, rbac
from app.modules.media.sliced_gcode import selected_plate
from app.modules.printing import (
    dispatch_leases,
    feed_assignments,
    fleet,
    job_names,
    materials,
    print_spools,
    printer_refusals,
    production_attempts,
    production_costing,
    sent_files,
    spool_reservations,
    start_options,
)
from app.modules.printing.dispatch_readiness import (
    StartRefused,
    UnreadableAnswer,
    proves_no_start,
    require_ready_to_send,
    require_ready_to_start,
)
from app.modules.printing.printer_files import build_traceable_remote_filename
from app.modules.printing.printer_jobs import (
    PrinterJobError,
    TransferReceipt,
    reproducibility_payload,
    transfer_artifact,
)
from app.modules.printing.printer_provider import (
    PrinterProviderClient,
    ProviderError,
    UltiMakerProvider,
)
from app.modules.printing.unattributed import forget_unused_unattributed_artifact
from app.modules.storage.storage_backend.contracts import StorageBackend
from app.schemas.feed_assignments import FeedAssignmentRead
from app.schemas.printers import (
    PrintJobRead,
    SendToPrinter,
)

logger = get_logger(__name__)


async def answer_before_start(
    session: Session,
    attempt: dispatch_leases.DispatchAttempt,
    printer_id: int,
    question: Awaitable[LastRun | None],
    *,
    introduced_placeholder: bool = False,
) -> LastRun | None:
    """Settle a direct send or start whose printer cannot take the print.

    A refusal or a transport error leaves no trace of the attempt. An answer
    that cannot be read is a failure worth keeping, so its job stays as failed.
    """
    try:
        return await question
    except UnreadableAnswer as exc:
        dispatch_leases.fail(session, attempt, exc.code)
        session.commit()
        raise OperationError(exc.code, kind=ErrorKind.UPSTREAM) from exc
    except ProviderError as exc:
        dispatch_leases.withdraw(session, attempt, printer_id)
        if introduced_placeholder:
            forget_unused_unattributed_artifact(session)
        raise _no_start(exc) from exc


async def ask_before_recording(
    session: Session, printer_id: int, provider: PrinterProviderClient
) -> None:
    """Find out about a printer that refuses the start before anything is written.

    The lease needs a job, and a job that is recorded and withdrawn moves the
    Library's revision for every open page. So this answer only saves that
    write: ``answer_before_start`` asks again under the lease, and that decides.
    A printer another start already holds is not asked at all.
    """
    if session.get(PrinterDispatchLease, printer_id) is not None:
        raise OperationError(StartRefusal.NOT_READY.value, kind=ErrorKind.CONFLICT)
    session.commit()
    try:
        await require_ready_to_start(provider)
    except UnreadableAnswer:
        return
    except ProviderError as exc:
        raise _no_start(exc) from exc


def _no_start(exc: ProviderError) -> OperationError:
    refused = isinstance(exc, StartRefused)
    return OperationError(
        exc.code, kind=ErrorKind.CONFLICT if refused else ErrorKind.UPSTREAM
    )


def require_live_gcode(session: Session, file_id: int) -> File:
    """Prove that `file_id` identifies live G-code, the identity a Job records.

    Treat a withdrawn selection as missing before revealing its format.
    """
    artifact = _require_live_row(session, File, file_id, "file_not_found")
    if artifact.file_type != FileType.GCODE:
        raise OperationError("file_not_gcode", kind=ErrorKind.INVALID)
    return artifact


@dataclass(frozen=True)
class _TransferPlan:
    authority: dispatch_leases.DispatchAuthority
    backend: StorageBackend
    remote_name: str
    native_project: bool
    plate_index: int | None
    spool_plan: tuple[print_spools.PlannedSpool, ...]


@dataclass(frozen=True)
class _ManagedStock:
    stock: fleet.StockAdmission
    selection: print_spools.VerifiedSpoolTarget
    confirmation: str | None


@dataclass(frozen=True)
class _AdmittedSend:
    transfer: _TransferPlan
    printer: Printer
    artifact: File
    provider: PrinterProviderClient
    spools: _ManagedStock | print_spools.VerifiedSpoolTarget | None
    machine_evidence: str | None = None
    """What a person confirmed to print a file sliced for another machine."""


@dataclass(frozen=True)
class _LeasedUpload:
    admitted: _AdmittedSend
    job: PrintJob
    attempt: dispatch_leases.DispatchAttempt
    printer_version: int


async def send_to_printer(
    printer_id: int,
    payload: SendToPrinter,
    current_user: User,
    session: Session,
    *,
    provider_builder: Callable[[Printer], PrinterProviderClient],
    backend_provider: Callable[[], StorageBackend],
) -> PrintJobRead:
    admitted = await _admit_send(
        printer_id,
        payload,
        current_user,
        session,
        provider_builder=provider_builder,
        backend_provider=backend_provider,
    )
    leased = _commit_leased_upload(session, current_user, payload, admitted)
    receipt = await _deliver(session, payload, leased)
    if receipt.start_requested_at is not None:
        dispatch_leases.confirm_start(
            session, leased.attempt.job_id, receipt.start_requested_at
        )
    elif not payload.start_print:
        dispatch_leases.complete_upload(session, leased.attempt)
    session.commit()
    session.refresh(leased.job)
    return dispatch_receipt(
        session,
        leased.job,
        current_user,
        include_feeds=bool(payload.feed_assignment),
    )


async def _admit_send(
    printer_id: int,
    payload: SendToPrinter,
    current_user: User,
    session: Session,
    *,
    provider_builder: Callable[[Printer], PrinterProviderClient],
    backend_provider: Callable[[], StorageBackend],
) -> _AdmittedSend:
    printer = require_printer_role(session, current_user, printer_id, PrinterRole.PRINT)
    if payload.start_print:
        printer_refusals.require_startable(printer)
        dispatch_leases.require_released_bed(session, printer_id)
    authority = dispatch_leases.DispatchAuthority.capture(printer, current_user)
    provider = provider_builder(printer)
    if not provider.capabilities.can_upload or (
        isinstance(provider, UltiMakerProvider) and not payload.start_print
    ):
        raise OperationError(
            "operation_not_supported_for_provider", kind=ErrorKind.CONFLICT
        )
    artifact = require_live_gcode(session, payload.file_id)
    artifact_format = declared_print_artifact_format(artifact.original_filename)
    if not provider.capabilities.accepts_format(artifact_format):
        raise OperationError("artifact_format_not_supported", kind=ErrorKind.CONFLICT)
    require_file_role(session, current_user, artifact, CollectionRole.EDIT)
    plan = payload.requested_plan()
    bound = bool(plan) and payload.spool_selection_target is not None
    plate_index = await asyncio.to_thread(selected_plate, artifact, payload.plate_index)
    print_spools.check_plan(session, payload.file_id, plan, plate_index)
    if payload.start_print or payload.feed_assignment:
        feed_assignments.validate(
            session, printer, payload.file_id, plate_index, payload.feed_assignment
        )
    start_options.validate(printer, plate_index, payload.start_options)
    confirmation = machine_evidence = None
    if payload.start_print and bound:
        confirmation = materials.require_compatibility_confirmation(
            session,
            payload.file_id,
            printer_id,
            plate_index,
            payload.compatibility_policy,
            payload.compatibility_confirmation,
        )
    elif payload.start_print:
        machine_evidence = materials.require_machine_confirmation(
            session,
            payload.file_id,
            printer_id,
            plate_index,
            payload.compatibility_policy,
            payload.compatibility_confirmation,
        )
    backend = backend_provider()
    blob_exists = await asyncio.to_thread(backend.exists, artifact.path)
    if not blob_exists:
        raise OperationError("file_blob_missing", kind=ErrorKind.GONE)
    original_provider = printer.provider
    native_project = (
        plate_index is not None and printer.provider == PrinterProvider.BAMBU_LAN
    )
    transfer = _TransferPlan(
        authority=authority,
        backend=backend,
        remote_name=_remote_filename(
            artifact,
            payload.remote_filename,
            artifact_format,
            plate_index=plate_index,
            native_project=native_project,
        ),
        native_project=native_project,
        plate_index=plate_index,
        spool_plan=plan,
    )
    if payload.start_print and bound:
        if not provider.capabilities.can_start:
            raise OperationError(
                "operation_not_supported_for_provider", kind=ErrorKind.CONFLICT
            )
        return await _admit_stock_start(
            session,
            current_user,
            payload,
            transfer,
            original_provider,
            confirmation,
            provider_builder,
        )
    selection = (
        print_spools.verify_selection_target(
            session, current_user, payload.spool_selection_target
        )
        if plan
        else None
    )

    if selection is not None and payload.feed_assignment:
        spool_reservations.require_feed_mapping(
            plan, spool_reservations.feed_slots(payload.feed_assignment)
        )
    return _AdmittedSend(
        transfer, printer, artifact, provider, selection, machine_evidence
    )


def _remote_filename(
    artifact: File,
    requested: str | None,
    artifact_format: PrintArtifactFormat,
    *,
    plate_index: int | None,
    native_project: bool,
) -> str:
    remote_name = (
        requested.strip()
        if requested
        else build_traceable_remote_filename(
            artifact, plate_index=plate_index, native_project=native_project
        )
    )
    if native_project:
        if not remote_name.lower().endswith(".3mf"):
            remote_name += ".3mf"
    elif artifact_format == PrintArtifactFormat.BGCODE_BINARY:
        if not remote_name.lower().endswith(".bgcode"):
            remote_name += ".bgcode"
    elif not remote_name.lower().endswith((".gcode", ".g", ".gco")):
        remote_name += ".gcode"
    return remote_name


async def _admit_stock_start(
    session: Session,
    current_user: User,
    payload: SendToPrinter,
    transfer: _TransferPlan,
    original_provider: PrinterProvider,
    confirmation: str | None,
    provider_builder: Callable[[Printer], PrinterProviderClient],
) -> _AdmittedSend:
    printer_id = transfer.authority.printer_id
    plate_index = transfer.plate_index
    stock = await fleet.observe_admission(
        session,
        current_user,
        file_id=payload.file_id,
        plate_index=plate_index,
        plate_resolved=True,
        plan=transfer.spool_plan,
        selection_target=payload.spool_selection_target,
    )
    begin_write(session, immediate=True)
    production_attempts.lock_printer(session, printer_id)
    require_printer_role(session, current_user, printer_id, PrinterRole.PRINT)
    printer = session.get(Printer, printer_id, populate_existing=True)
    artifact = session.get(File, payload.file_id, populate_existing=True)
    if (
        printer is None
        or printer.deleted_at is not None
        or artifact is None
        or artifact.deleted_at is not None
    ):
        raise OperationError("stock_selection_changed", kind=ErrorKind.CONFLICT)
    require_file_role(session, current_user, artifact, CollectionRole.EDIT)
    if (
        stock is None
        or stock.plate_of(artifact) != plate_index
        or printer.provider != original_provider
    ):
        raise OperationError("stock_selection_changed", kind=ErrorKind.CONFLICT)
    materials.require_compatibility_confirmation(
        session,
        payload.file_id,
        printer_id,
        plate_index,
        payload.compatibility_policy,
        confirmation,
    )
    provider = provider_builder(printer)
    feed_assignments.validate(
        session, printer, payload.file_id, plate_index, payload.feed_assignment
    )
    selection = fleet.lock_admission(
        session,
        current_user,
        stock,
        payload.spool_selection_target,
        printer_id=None,
    )
    return _AdmittedSend(
        transfer,
        printer,
        artifact,
        provider,
        _ManagedStock(stock, selection, confirmation),
    )


def _commit_leased_upload(
    session: Session,
    current_user: User,
    payload: SendToPrinter,
    admitted: _AdmittedSend,
) -> _LeasedUpload:
    transfer = admitted.transfer
    printer_id = transfer.authority.printer_id
    printer, artifact = admitted.printer, admitted.artifact
    if isinstance(admitted.spools, _ManagedStock):
        managed = admitted.spools
        selection = managed.selection
    else:
        managed = None
        selection = admitted.spools
    with rollback_on_failure(session):
        if not dispatch_leases.lock_revision(
            session, payload.file_id, artifact.model_id
        ):
            raise OperationError(
                dispatch_leases.REVISION_UNAVAILABLE
                if managed is None
                else "stock_selection_changed",
                kind=ErrorKind.CONFLICT,
            )

    override = (
        managed.confirmation is not None
        if managed is not None
        else payload.compatibility_policy == CompatibilityPolicy.ALLOW_MISMATCH
    )
    job = PrintJob(
        printer_id=printer_id,
        file_id=payload.file_id,
        model_id=artifact.model_id,
        remote_filename=transfer.remote_name,
        state=PrintJobState.UPLOADING,
        requested_by=current_user.id if managed is not None else None,
        plate_index=transfer.plate_index,
        compatibility_policy=payload.compatibility_policy,
        material_override_by=current_user.id if override else None,
        material_override_at=utcnow() if override else None,
    )
    session.add(job)
    session.flush()
    attempt = dispatch_leases.DispatchAttempt.of(job)
    job_id = attempt.job_id
    if not dispatch_leases.acquire(session, printer_id, job_id):
        session.rollback()
        raise OperationError(StartRefusal.NOT_READY.value, kind=ErrorKind.CONFLICT)
    if transfer.native_project and payload.start_print:
        job.provider_job_id = dispatch_leases.project_subtask_id(session, printer_id)
    print_spools.stage_plan(
        session, job, transfer.spool_plan, selection_target=selection
    )
    if payload.start_print:
        production_costing.launch_job_cost(session, printer, job, artifact)
    if payload.feed_assignment:
        assert current_user.id is not None
        feed_assignments.replace(session, job, payload.feed_assignment, current_user.id)
    start_options.choose(session, job, payload.start_options)
    if admitted.machine_evidence is not None:
        spool_reservations.set_compatibility_confirmation(
            session, job, admitted.machine_evidence
        )
    if managed is not None:
        try:
            fleet.stage_stock_admission(
                session,
                job,
                transfer.spool_plan,
                managed.selection,
                managed.stock,
                direct=True,
                compatibility_confirmation=managed.confirmation,
            )
        except OperationError:
            session.rollback()
            raise
    printer_version = printer.edit_version
    session.commit()
    return _LeasedUpload(admitted, job, attempt, printer_version)


async def _deliver(
    session: Session,
    payload: SendToPrinter,
    leased: _LeasedUpload,
) -> TransferReceipt:
    admitted = leased.admitted
    transfer = admitted.transfer
    printer_id = transfer.authority.printer_id
    job, attempt = leased.job, leased.attempt
    artifact = admitted.artifact
    stock = (
        admitted.spools.stock if isinstance(admitted.spools, _ManagedStock) else None
    )
    last_run = await answer_before_start(
        session,
        attempt,
        printer_id,
        require_ready_to_send(admitted.provider, starting=payload.start_print),
    )
    session.refresh(job)
    subtask_id = job.provider_job_id
    feeds = (
        feed_assignments.project_feeds(session, job)
        if transfer.native_project and payload.start_print
        else None
    )
    managed_start = (
        dispatch_leases.stock_start_for(
            job,
            admitted.printer,
            stock.actor,
            printer_version=leased.printer_version,
            artifact_sha256=stock.file_hash,
        )
        if stock
        else None
    )
    session.refresh(artifact)
    session.expunge(artifact)
    session.rollback()

    try:
        return await transfer_artifact(
            transfer.backend,
            admitted.provider,
            artifact,
            transfer.remote_name,
            printer_id=printer_id,
            start_print=payload.start_print,
            mark_outcome_unknown=payload.start_print,
            subtask_id=subtask_id,
            attempt=attempt,
            authority=transfer.authority if managed_start is None else None,
            managed_start=managed_start,
            plate_index=transfer.plate_index,
            feeds=feeds,
            last_run=last_run,
        )
    except (ProviderError, PrinterJobError) as exc:
        code = (
            _provider_action_code(exc) if isinstance(exc, ProviderError) else exc.code
        )
        dispatch_leases.fail(
            session,
            attempt,
            code,
            definitely_not_started=(
                proves_no_start(code) or code in FeedHoldReason._value2member_map_
            ),
        )
        session.commit()
        raise OperationError(code, kind=_transfer_error_kind(code)) from exc
    except OperationError as exc:
        dispatch_leases.fail(session, attempt, exc.code)
        session.commit()
        raise
    except Exception as exc:
        logger.error(
            "send_to_printer failed printer=%s file=%s", printer_id, payload.file_id
        )
        dispatch_leases.fail(session, attempt, "provider_error")
        session.commit()
        raise OperationError("provider_error", kind=ErrorKind.UPSTREAM) from exc


def _transfer_error_kind(code: str) -> ErrorKind:
    return {
        "invalid_binary_gcode": ErrorKind.INVALID,
        "print_artifact_extension_mismatch": ErrorKind.INVALID,
        "artifact_format_not_supported": ErrorKind.CONFLICT,
        **dict.fromkeys(StartRefusal, ErrorKind.CONFLICT),
        **dict.fromkeys(FileRefusal, ErrorKind.CONFLICT),
        dispatch_leases.INTERRUPTED_BEFORE_START: ErrorKind.CONFLICT,
        dispatch_leases.REVISION_UNAVAILABLE: ErrorKind.CONFLICT,
        materials.CONFIRMATION_REQUIRED: ErrorKind.CONFLICT,
        "file_blob_missing": ErrorKind.GONE,
        "spoolman_permission_denied": ErrorKind.FORBIDDEN,
        "spool_selection_target_changed": ErrorKind.PRECONDITION_FAILED,
        "edit_conflict": ErrorKind.PRECONDITION_FAILED,
        START_OPTION_UNSUPPORTED: ErrorKind.CONFLICT,
    }.get(
        code,
        ErrorKind.CONFLICT
        if code.startswith(("feed_", "stock_"))
        else ErrorKind.UPSTREAM,
    )


def dispatch_receipt(
    session: Session, job: PrintJob, reader: User, *, include_feeds: bool
) -> PrintJobRead:
    """Return the committed job with the feed and reproducibility evidence it owns."""
    job_id = stored_id(job)
    file = job_names.job_files(session, reader, [job]).get(job.file_id)
    return PrintJobRead(
        **job_names.shown_names(job, file),
        elapsed_known=job.elapsed_known,
        is_print=bool(sent_files.prints_among(session, {job_id})),
        feed_assignment=[
            FeedAssignmentRead.model_validate(row.model_dump())
            for row in feed_assignments.selections_for_jobs(
                session, {job_id} if include_feeds else set()
            ).get(job_id, [])
        ],
        **job.model_dump(
            exclude={"artifact_capture_error_code", "artifact_capture_error_message"}
        ),
        **reproducibility_payload(
            job,
            file_type=file.file_type if file is not None else None,
            download_url=(
                f"/api/v1/files/{job.file_id}/download"
                if job.source == "vault" or job.artifact_evidence.endswith("_archived")
                else None
            ),
        ),
    )


def _provider_action_code(exc: ProviderError) -> str:
    """Return the precise persisted reason when a provider supplies one."""

    return str(getattr(exc, "action_code", None) or exc.code)


def _require_live_row[T: (Printer, File, Model)](
    session: Session, model_type: type[T], identity: int, code: str
) -> T:
    """Load a row, reporting a trashed one exactly like one that never existed."""
    row = session.get(model_type, identity)
    if row is None or row.deleted_at is not None:
        raise OperationError(code, kind=ErrorKind.NOT_FOUND)
    return row


def require_printer_role(
    session: Session, actor: User, printer_id: int, minimum: PrinterRole
) -> Printer:
    if not actor.is_active:
        raise OperationError("printer_permission_denied", kind=ErrorKind.FORBIDDEN)
    printer = _require_live_row(session, Printer, printer_id, "printer_not_found")
    role = printer_rbac.effective_printer_role(session, actor, printer_id)
    if not printer_rbac.role_allows(role, minimum):
        raise OperationError("printer_permission_denied", kind=ErrorKind.FORBIDDEN)
    return printer


def require_file_role(
    session: Session, actor: User, file_row: File, minimum: CollectionRole
) -> None:
    model = _require_live_row(session, Model, file_row.model_id, "file_not_found")
    if model.collection_id is None and not actor.is_superuser:
        raise OperationError("root_collection_admin_required", kind=ErrorKind.FORBIDDEN)
    role = rbac.effective_collection_role(session, actor, model.collection_id)
    if not rbac.role_allows(role, minimum):
        raise OperationError("collection_permission_denied", kind=ErrorKind.FORBIDDEN)
