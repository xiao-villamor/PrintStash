"""Immediate printer dispatch with explicit product dependencies.

Authorization and artifact compatibility precede provider I/O. The persisted
UPLOADING job, terminal transfer outcome and inventory registration retain their
separate durable phases; SQL cannot roll back an accepted printer command.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Callable
from uuid import uuid4

from printstash_core.gcode import declared_print_artifact_format
from sqlalchemy import update
from sqlmodel import Session

from app.core.errors import ErrorKind, OperationError
from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import (
    CollectionRole,
    CompatibilityPolicy,
    File,
    FileType,
    Model,
    Printer,
    PrinterProvider,
    PrinterRole,
    PrintJob,
    PrintJobState,
    User,
)
from app.modules.administration import audit
from app.modules.identity import printer_rbac, rbac
from app.modules.media.sliced_gcode import selected_plate
from app.modules.printing import (
    dispatch_leases,
    feed_assignments,
    materials,
    print_spools,
    production_costing,
)
from app.modules.printing.connect.bindings import Binding
from app.modules.printing.printer_files import (
    build_traceable_remote_filename,
    upsert_printer_file,
)
from app.modules.printing.printer_jobs import (
    PrinterJobError,
    project_subtask_id,
    reproducibility_payload,
    transfer_artifact,
)
from app.modules.printing.printer_provider import (
    ConnectProvider,
    PrinterProviderClient,
    ProviderError,
)
from app.modules.storage.storage_backend.contracts import StorageBackend
from app.schemas.feed_assignments import FeedAssignmentRead
from app.schemas.printers import (
    PrintJobRead,
    SendToPrinter,
)

logger = get_logger(__name__)


async def require_ready_before_send(provider: PrinterProviderClient) -> None:
    if provider.capabilities.requires_ready_before_send:
        try:
            status = await provider.query_status()
        except ProviderError as exc:
            raise OperationError(exc.code, kind=ErrorKind.UPSTREAM) from exc
        state = str(
            status.get("result", {})
            .get("status", {})
            .get("print_stats", {})
            .get("state", "")
        ).lower()
        if isinstance(provider, ConnectProvider):
            live = status["result"]["status"]
            if state == "error" or (
                "webhooks" in live and live["webhooks"].get("state") != "ready"
            ):
                raise OperationError("printer_not_ready", kind=ErrorKind.CONFLICT)
        if state not in {"standby", "ready", "idle", "complete", "cancelled", "error"}:
            raise OperationError("printer_not_ready", kind=ErrorKind.CONFLICT)


@dataclass(frozen=True)
class ConnectAuthorization:
    """Revalidate the actor and exact artifact after waiting for the farm."""

    actor_id: int
    auth_version: int
    printer_id: int
    binding: str
    epoch: str
    file_id: int
    sha256: str

    @classmethod
    def capture(cls, actor: User, printer: Printer, file: File) -> ConnectAuthorization:
        assert actor.id is not None and printer.id is not None and file.id is not None
        assert printer.connect_binding is not None
        return cls(
            actor.id,
            actor.auth_version,
            printer.id,
            printer.connect_binding,
            printer.edit_epoch,
            file.id,
            file.sha256,
        )

    def verify(self, session: Session) -> None:
        session.expire_all()
        actor = _require_row(session, User, self.actor_id, "printer_permission_denied")
        if actor.auth_version != self.auth_version:
            raise OperationError("printer_permission_denied", kind=ErrorKind.FORBIDDEN)
        _require_printer_role(session, actor, self.printer_id, PrinterRole.PRINT)
        printer = _require_row(session, Printer, self.printer_id, "printer_not_found")
        if printer.connect_binding != self.binding or printer.edit_epoch != self.epoch:
            raise OperationError("connect_binding_changed", kind=ErrorKind.CONFLICT)
        file = _require_row(session, File, self.file_id, "file_not_found")
        if file.deleted_at is not None or file.sha256 != self.sha256:
            raise OperationError("connect_receipt_required", kind=ErrorKind.CONFLICT)
        _require_file_role(session, actor, file, CollectionRole.EDIT)


def commit_result(
    session: Session,
    authorization: ConnectAuthorization | None,
    job_id: int,
    result: str,
    *,
    operation: str | None = None,
) -> None:
    """Commit a remote result with its actor and exact immutable grant.

    Direct SQL outcome updates bypass the audit listener. The audit insert
    must share their transaction, including when a start response is lost.
    """
    if authorization is None:
        session.commit()
        return
    binding = Binding.model_validate_json(authorization.binding)
    audit.record(
        session,
        actor_id=authorization.actor_id,
        action="connect.start" if operation else "connect.upload",
        resource_type="printers",
        resource_id=authorization.printer_id,
        diff={
            "site": binding.site,
            **binding.target(),
            "job_id": job_id,
            "operation": operation,
            "result": result,
        },
    )


async def send_to_printer(
    printer_id: int,
    payload: SendToPrinter,
    current_user: User,
    session: Session,
    *,
    provider_builder: Callable[[Printer], PrinterProviderClient],
    backend_provider: Callable[[], StorageBackend],
) -> PrintJobRead:
    _require_printer_role(session, current_user, printer_id, PrinterRole.PRINT)
    p = _require_row(session, Printer, printer_id, "printer_not_found")
    remote = p.connect_binding is not None
    if remote and (
        payload.start_print or payload.remote_filename or payload.feed_assignment
    ):
        raise OperationError("connect_explicit_start_required", kind=ErrorKind.CONFLICT)
    try:
        provider = provider_builder(p)
    except ProviderError as exc:
        raise OperationError(exc.code, kind=ErrorKind.CONFLICT) from exc
    if remote and not isinstance(provider, ConnectProvider):
        raise OperationError("connect_remote_only", kind=ErrorKind.CONFLICT)
    if not provider.capabilities.can_upload:
        raise OperationError(
            "operation_not_supported_for_provider", kind=ErrorKind.CONFLICT
        )
    # Resolve and authorize the artifact before any provider I/O. Besides avoiding
    # unnecessary traffic, this guarantees unsupported/corrupt requests cannot
    # disclose a printer's live state or wake a device on the local network.
    f = _require_row(session, File, payload.file_id, "file_not_found")
    if f.file_type != FileType.GCODE:
        raise OperationError("file_not_gcode", kind=ErrorKind.INVALID)
    artifact_format = declared_print_artifact_format(f.original_filename)
    if not provider.capabilities.accepts_format(artifact_format):
        raise OperationError("artifact_format_not_supported", kind=ErrorKind.CONFLICT)
    _require_file_role(session, current_user, f, CollectionRole.EDIT)
    plan = payload.requested_plan()
    plate_index = await asyncio.to_thread(selected_plate, f, payload.plate_index)
    print_spools.check_plan(session, payload.file_id, plan, plate_index)
    if payload.start_print or payload.feed_assignment:
        feed_assignments.validate(
            session, p, payload.file_id, plate_index, payload.feed_assignment
        )
    if payload.start_print:
        try:
            compatibility = materials.compatibility_for_printer(
                session, int(f.id), printer_id
            )
        except materials.MaterialStateError as exc:
            raise OperationError(exc.code, kind=ErrorKind.NOT_FOUND) from exc
        if (
            compatibility.verdict == "mismatch"
            and payload.compatibility_policy == CompatibilityPolicy.SAFE
        ):
            raise OperationError(
                "material_mismatch_confirmation_required", kind=ErrorKind.CONFLICT
            )
    backend = backend_provider()
    blob_exists = await asyncio.to_thread(backend.exists, f.path)
    if not blob_exists:
        raise OperationError("file_blob_missing", kind=ErrorKind.GONE)
    native_project = plate_index is not None and p.provider == PrinterProvider.BAMBU_LAN
    remote_name = (
        payload.remote_filename.strip()
        if payload.remote_filename
        else build_traceable_remote_filename(
            f, plate_index=plate_index, native_project=native_project
        )
    )
    if native_project:
        if not remote_name.lower().endswith(".3mf"):
            remote_name += ".3mf"
    elif artifact_format.value == "bgcode_binary":
        if not remote_name.lower().endswith(".bgcode"):
            remote_name += ".bgcode"
    elif not remote_name.lower().endswith((".gcode", ".g", ".gco")):
        remote_name += ".gcode"

    authorization = ConnectAuthorization.capture(current_user, p, f) if remote else None
    if remote:
        # Never overwrite an earlier receipt or leak a library filename.
        extension = ".3mf" if native_project else ".gcode"
        remote_name = f"ps-{uuid4().hex}{extension}"

    job = PrintJob(
        printer_id=printer_id,
        file_id=f.id,  # type: ignore[arg-type]
        model_id=f.model_id,
        remote_filename=remote_name,
        state=PrintJobState.UPLOADING,
        plate_index=plate_index,
        compatibility_policy=payload.compatibility_policy,
        material_override_by=(
            current_user.id
            if payload.compatibility_policy == CompatibilityPolicy.ALLOW_MISMATCH
            else None
        ),
        material_override_at=(
            utcnow()
            if payload.compatibility_policy == CompatibilityPolicy.ALLOW_MISMATCH
            else None
        ),
    )
    selection = (
        print_spools.verify_selection_target(
            session, current_user, payload.spool_selection_target
        )
        if plan
        else None
    )
    session.add(job)
    session.flush()
    assert job.id is not None
    job_id = job.id
    if not remote and not dispatch_leases.acquire(session, printer_id, job_id):
        session.rollback()
        raise OperationError("printer_not_ready", kind=ErrorKind.CONFLICT)
    if native_project and payload.start_print:
        job.provider_job_id = project_subtask_id(session, printer_id)
    print_spools.stage_plan(session, job, plan, selection_target=selection)
    if payload.start_print:
        production_costing.launch_job_cost(session, p, job, f)
    if payload.feed_assignment:
        assert current_user.id is not None
        feed_assignments.replace(session, job, payload.feed_assignment, current_user.id)
    session.commit()
    try:
        await require_ready_before_send(provider)
    except OperationError:
        dispatch_leases.release(session, job_id)
        session.delete(job)
        session.commit()
        raise
    session.refresh(job)
    subtask_id = job.provider_job_id
    if remote:
        # Keep a detached copy for storage access. Slow WAN staging must not
        # monopolise a DB connection or pin a pre-revocation transaction.
        session.refresh(f)
        session.expunge(f)
        session.rollback()

    async def before_publish() -> None:
        # Staging can take minutes and is harmless. Fence just the physical
        # publication, after staging and a fresh status/permission check.
        assert authorization is not None
        await require_ready_before_send(provider)
        authorization.verify(session)
        if not dispatch_leases.acquire_publication(session, printer_id, job_id):
            raise OperationError("printer_not_ready", kind=ErrorKind.CONFLICT)
        session.commit()

    try:
        receipt = await transfer_artifact(
            backend,
            provider,
            f,
            remote_name,
            start_print=payload.start_print,
            mark_outcome_unknown=payload.start_print,
            before_publish=before_publish if remote else None,
            subtask_id=subtask_id,
            job_id=job_id,
            plate_index=plate_index,
            feeds=feed_assignments.project_feeds(session, job)
            if native_project and payload.start_print
            else None,
        )
    except (ProviderError, PrinterJobError) as exc:
        code = (
            _provider_action_code(exc) if isinstance(exc, ProviderError) else exc.code
        )
        dispatch_leases.fail(session, job_id, code)
        commit_result(session, authorization, job_id, code)
        error_kind = {
            "invalid_binary_gcode": ErrorKind.INVALID,
            "print_artifact_extension_mismatch": ErrorKind.INVALID,
            "artifact_format_not_supported": ErrorKind.CONFLICT,
            "printer_not_ready": ErrorKind.CONFLICT,
            "file_blob_missing": ErrorKind.GONE,
        }.get(
            code, ErrorKind.CONFLICT if code.startswith("feed_") else ErrorKind.UPSTREAM
        )
        raise OperationError(code, kind=error_kind) from exc
    except OperationError as exc:
        # A domain refusal keeps its own code and status; it still ends this
        # attempt and frees the printer.
        dispatch_leases.fail(session, job_id, exc.code)
        commit_result(session, authorization, job_id, exc.code)
        raise
    except Exception as exc:
        logger.error("send_to_printer failed printer=%s file=%s", printer_id, f.id)
        dispatch_leases.fail(session, job_id, "provider_error")
        commit_result(session, authorization, job_id, "provider_error")
        raise OperationError("provider_error", kind=ErrorKind.UPSTREAM) from exc
    # Upload-only is not a queued print. It only records transfer history; user
    # can start the remote file later from printer inventory.
    if receipt.start_requested_at is not None:
        dispatch_leases.confirm_start(session, job_id, receipt.start_requested_at)
    elif not payload.start_print:
        now = utcnow()
        session.exec(
            update(PrintJob)
            .where(PrintJob.id == job_id, PrintJob.state == PrintJobState.UPLOADING)
            .values(state=PrintJobState.COMPLETED, finished_at=now, updated_at=now)
        )
        dispatch_leases.release(session, job_id)
    commit_result(session, authorization, job_id, "published")
    session.refresh(job)
    out = PrintJobRead(
        feed_assignment=[
            FeedAssignmentRead.model_validate(row.model_dump())
            for row in feed_assignments.selections_for_jobs(
                session, {job_id} if payload.feed_assignment else set()
            ).get(job_id, [])
        ],
        **job.model_dump(
            exclude={"artifact_capture_error_code", "artifact_capture_error_message"}
        ),
        **reproducibility_payload(
            job,
            file_type=f.file_type,
            download_url=(
                f"/api/v1/files/{job.file_id}/download"
                if job.source == "vault" or job.artifact_evidence.endswith("_archived")
                else None
            ),
        ),
    )
    upsert_printer_file(
        session,
        printer_id=printer_id,
        file_id=f.id,  # type: ignore[arg-type]
        remote_filename=remote_name,
        size_bytes=receipt.size_bytes,
        sha256=receipt.sha256,
        matched_by="upload_history",
        plate_index=plate_index,
    )
    return out


def _provider_action_code(exc: ProviderError) -> str:
    """Return the precise persisted reason when a provider supplies one."""

    return str(getattr(exc, "action_code", None) or exc.code)


def _require_row(session, model_type, identity, code):
    row = session.get(model_type, identity)
    if row is None:
        raise OperationError(code, kind=ErrorKind.NOT_FOUND)
    return row


def _require_printer_role(session, actor, printer_id, minimum):
    if not actor.is_active or actor.deleted_at is not None:
        raise OperationError("printer_permission_denied", kind=ErrorKind.FORBIDDEN)
    printer = _require_row(session, Printer, printer_id, "printer_not_found")
    if printer.deleted_at is not None:
        raise OperationError("printer_not_found", kind=ErrorKind.NOT_FOUND)
    role = printer_rbac.effective_printer_role(session, actor, printer_id)
    if not printer_rbac.role_allows(role, minimum):
        raise OperationError("printer_permission_denied", kind=ErrorKind.FORBIDDEN)


def _require_file_role(session, actor, file_row, minimum):
    model = _require_row(session, Model, file_row.model_id, "file_not_found")
    if model.deleted_at is not None or file_row.deleted_at is not None:
        raise OperationError("file_not_found", kind=ErrorKind.NOT_FOUND)
    if model.collection_id is None and not actor.is_superuser:
        raise OperationError("root_collection_admin_required", kind=ErrorKind.FORBIDDEN)
    role = rbac.effective_collection_role(session, actor, model.collection_id)
    if not rbac.role_allows(role, minimum):
        raise OperationError("collection_permission_denied", kind=ErrorKind.FORBIDDEN)
