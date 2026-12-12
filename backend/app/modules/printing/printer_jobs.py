from __future__ import annotations

import asyncio
import secrets
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Any, Awaitable, Callable

from printstash_core.gcode import PrintArtifactFormatError, classify_print_artifact
from printstash_core.printers.bambu_feeds import ProjectFeeds
from printstash_core.printers.contracts import ProjectPrintClient
from sqlalchemy import bindparam, case, or_, update
from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.metrics import record_fleet_dispatch
from app.core.time import utcnow
from app.db.models import (
    CollectionRole,
    FeedHoldReason,
    File,
    FileType,
    JobPriority,
    Model,
    Printer,
    PrinterDispatchLease,
    PrinterProvider,
    PrinterRole,
    PrintJob,
    PrintJobState,
    User,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.modules.identity import printer_rbac, rbac
from app.modules.media.sliced_gcode import is_container, plate_toolpath
from app.modules.media.three_mf_preview import EmbeddedGcodeError
from app.modules.printing import (
    dispatch_leases,
    feed_assignments,
    fleet,
    production_costing,
)
from app.modules.printing.printer_files import (
    build_traceable_remote_filename,
    upsert_printer_file,
)
from app.modules.printing.printer_provider import (
    ConnectProvider,
    PrinterProviderClient,
    ProviderError,
)
from app.modules.storage.artifact_content import (
    ArtifactContentError,
    ArtifactContentMissingError,
    resolve,
)
from app.modules.storage.hashing import sha256_file
from app.modules.storage.storage_backend.runtime import get_backend

logger = get_logger(__name__)

ProviderBuilder = Callable[[Printer], PrinterProviderClient]


@dataclass
class FleetSchedulerStatus:
    last_tick_at: datetime | None = None
    last_dispatch_at: datetime | None = None
    last_error: str | None = None


scheduler_status = FleetSchedulerStatus()
_CANDIDATE_BATCH_SIZE = 100


def reproducibility_payload(
    job: Any,
    *,
    download_url: str | None = None,
    file_type: FileType | str | None = None,
) -> dict[str, Any]:
    """Compose the typed Bambu reproducibility contract for read schemas.

    The payload is deliberately evidence-based: MQTT fields are grouped as
    identity/metadata, while ``exact`` is reported only when an archived
    Artifact (and therefore a download seam) exists.
    """

    identity = {
        "display_name": job.external_display_name,
        "task_id": job.external_task_id,
        "subtask_id": job.external_subtask_id,
        "project_id": job.external_project_id,
        "profile_id": job.external_profile_id,
        "gcode_file": job.external_gcode_file,
        "plate_index": job.plate_index
        if job.plate_index is not None
        else job.external_plate_index,
    }
    metadata = {
        "current_layer": job.external_current_layer,
        "total_layers": job.external_total_layers,
        "nozzle_diameter": job.external_nozzle_diameter,
    }
    has_identity = any(value is not None for value in identity.values())
    exact = (
        job.source != "external"
        or job.artifact_evidence in {"gcode_archived", "project_archived"}
    ) and download_url is not None
    level = "exact" if exact else "metadata" if has_identity else "basic"
    error_code = getattr(job, "artifact_capture_error_code", None)
    error_message = getattr(job, "artifact_capture_error_message", None)
    if error_code is None and job.artifact_capture_error:
        error_code = job.artifact_capture_error
    if error_message is None and error_code is not None:
        error_message = job.artifact_capture_error or error_code
    error = (
        {"code": error_code, "message": error_message}
        if error_code is not None
        else None
    )
    effective_file_type = file_type or getattr(job, "file_type", None)
    if isinstance(effective_file_type, FileType):
        is_three_mf = effective_file_type == FileType.THREE_MF
    else:
        is_three_mf = str(effective_file_type).lower() in {"3mf", "filetype.three_mf"}
    toolpath_preview_url = None
    if (
        job.plate_index is not None
        or (job.artifact_evidence == "project_archived" and is_three_mf)
    ) and getattr(job, "file_id", None) is not None:
        plate_index = (
            job.plate_index if job.plate_index is not None else job.external_plate_index
        )
        # A malformed provider value must never become an advertised URL query;
        # the preview endpoint treats the absent index as its unique-candidate
        # fallback instead.
        query = (
            f"?plate_index={plate_index}"
            if plate_index is not None and plate_index >= 0
            else ""
        )
        toolpath_preview_url = f"/api/v1/files/{job.file_id}/embedded-gcode{query}"
    return {
        "reproducibility_level": level,
        "identity": identity,
        "metadata": metadata,
        "reproducibility": {
            "level": level,
            "identity": identity,
            "metadata": metadata,
            "error": error,
            "download_url": download_url if exact else None,
            "toolpath_preview_url": toolpath_preview_url,
        },
        "download_url": download_url if exact else None,
        "toolpath_preview_url": toolpath_preview_url,
        "artifact_capture_error_code": error_code,
        "artifact_capture_error_message": error_message,
    }


class PrinterJobError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class DispatchOutcomeUnknownError(PrinterJobError):
    """Provider I/O began, so retrying could duplicate a physical print."""

    def __init__(self) -> None:
        super().__init__(dispatch_leases.OUTCOME_UNKNOWN)


@dataclass(frozen=True)
class TransferReceipt:
    size_bytes: int
    sha256: str
    start_requested_at: datetime | None = None


def project_subtask_id(session: Session, printer_id: int) -> str:
    """Allocate below the firmware's int32 clamp while holding the printer lease."""
    while True:
        identity = str(secrets.randbelow(2**31 - 2) + 1)
        if (
            session.exec(
                select(PrintJob.id)
                .where(
                    PrintJob.printer_id == printer_id,
                    or_(
                        PrintJob.provider_job_id == identity,
                        PrintJob.external_subtask_id == identity,
                    ),
                )
                .limit(1)
            ).first()
            is None
        ):
            return identity


def start_failure_code(exc: Exception) -> str:
    """The job error for a failed start command.

    Providers report ``dispatch_outcome_unknown`` when they cannot confirm a
    command that may have reached the printer. This includes Bambu failures
    after publishing and Moonraker success statuses with malformed
    acknowledgements. Moonraker transport errors keep their provider code.
    """
    if isinstance(exc, ProviderError):
        return exc.code
    return "provider_error"


async def transfer_artifact(
    backend,
    provider,
    artifact: File,
    remote_filename: str,
    *,
    start_print: bool,
    mark_outcome_unknown: bool = False,
    subtask_id: str | None = None,
    plate_index: int | None = None,
    feeds: ProjectFeeds | None = None,
    job_id: int | None = None,
    before_publish: Callable[[], Awaitable[None]] | None = None,
) -> TransferReceipt:
    """Single storage-to-provider transfer seam for immediate and queued sends."""
    try:
        try:
            handle = resolve(artifact, backend=backend)
            with ExitStack() as stack:
                local = stack.enter_context(handle.materialize())
                if isinstance(provider, ConnectProvider) and plate_index is not None:
                    if await asyncio.to_thread(sha256_file, local) != artifact.sha256:
                        raise PrinterJobError("connect_receipt_required")
                toolpath = local
                filename = artifact.original_filename
                if is_container(artifact):
                    if plate_index is None:
                        raise PrinterJobError("plate_selection_required")
                    toolpath = stack.enter_context(plate_toolpath(local, plate_index))
                    filename = toolpath.name
                elif plate_index is not None:
                    raise PrinterJobError("plate_not_supported")
                artifact_format = await asyncio.to_thread(
                    classify_print_artifact,
                    toolpath,
                    filename=filename,
                )
                if not provider.capabilities.accepts_format(artifact_format):
                    raise PrinterJobError("artifact_format_not_supported")
                project = plate_index is not None and remote_filename.lower().endswith(
                    ".3mf"
                )
                if project and not isinstance(
                    provider, (ProjectPrintClient, ConnectProvider)
                ):
                    raise PrinterJobError("artifact_format_not_supported")
                if project and start_print and subtask_id is None:
                    raise PrinterJobError("project_subtask_required")
                if not project:
                    local = toolpath
                size_bytes = local.stat().st_size
                sha256 = await asyncio.to_thread(sha256_file, local)
                requested_at = None
                # An upload alone never starts a print, so its failure is definite.
                if isinstance(provider, ConnectProvider):
                    if start_print or before_publish is None:
                        raise PrinterJobError("connect_explicit_start_required")
                    if plate_index is None and artifact.sha256 != sha256:
                        raise PrinterJobError("connect_receipt_required")
                    await provider.publish(
                        local,
                        remote_filename,
                        size_bytes,
                        sha256,
                        before_publish,
                    )
                else:
                    await provider.upload(local, remote_filename)
                if start_print:
                    if job_id is not None:
                        requested_at = await asyncio.to_thread(
                            dispatch_leases.begin_start, job_id
                        )
                    try:
                        if (
                            project
                            and plate_index is not None
                            and subtask_id is not None
                        ):
                            await provider.start_project(
                                remote_filename,
                                plate_index,
                                subtask_id,
                                feeds=feeds,
                                on_validated=partial(
                                    feed_assignments.persist_start_evidence, job_id
                                )
                                if job_id is not None
                                else None,
                            )
                        else:
                            await provider.start(remote_filename)
                    except Exception as exc:
                        # Only the provider knows whether the start command left
                        # (start_failure_code); replaying one that may have reached
                        # the printer could start a second physical print.
                        if (
                            mark_outcome_unknown
                            and start_failure_code(exc)
                            == dispatch_leases.OUTCOME_UNKNOWN
                        ):
                            raise DispatchOutcomeUnknownError() from exc
                        raise
                return TransferReceipt(size_bytes, sha256, requested_at)
        except ArtifactContentMissingError as exc:
            raise PrinterJobError("file_blob_missing") from exc
        except ArtifactContentError as exc:
            raise PrinterJobError("storage_error") from exc
        except (PrintArtifactFormatError, EmbeddedGcodeError) as exc:
            raise PrinterJobError(exc.code) from exc
    except OSError as exc:
        raise PrinterJobError("storage_error") from exc


def reconcile_stranded_dispatches() -> int:
    """Keep ambiguous interrupted attempts fenced until their outcome is known."""
    with get_session_factory().scoped_session() as session:
        now = utcnow()
        rows = session.exec(dispatch_leases.stranded_attempts(now)).all()
        count = sum(
            dispatch_leases.reconcile_attempt(session, row, now) for row in rows
        )
        session.commit()
        return count


def _claim_next_sync() -> int | None:
    """Resolve and claim one job using a bounded, fixed-query scheduler batch."""
    claimed_at = utcnow()
    with get_session_factory().scoped_session() as session:
        candidates = list(
            session.exec(
                select(PrintJob)
                .where(
                    PrintJob.state == PrintJobState.QUEUED,
                    col(PrintJob.hold_reason).is_(None),
                    PrintJob.dispatch_claimed_at.is_(None),  # type: ignore[union-attr]
                    live(PrintJob),
                )
                .order_by(
                    PrintJob.blocked_reason.is_not(None),  # type: ignore[union-attr]
                    case(
                        (PrintJob.priority == JobPriority.RUSH, 0),
                        (PrintJob.priority == JobPriority.NORMAL, 1),
                        else_=2,
                    ),
                    PrintJob.queue_position,
                    PrintJob.created_at,
                    PrintJob.id,
                )
                .limit(_CANDIDATE_BATCH_SIZE)
            ).all()
        )
        if not candidates:
            return None

        requester_ids = {
            int(row.requested_by) for row in candidates if row.requested_by is not None
        }
        file_ids = {int(row.file_id) for row in candidates}
        model_ids = {int(row.model_id) for row in candidates}
        routing = fleet.build_routing_snapshot(session, file_ids)
        assigned_feeds = feed_assignments.selections_for_jobs(
            session, {int(job.id) for job in candidates if job.plate_index is not None}
        )
        users = {
            int(row.id): row
            for row in session.exec(
                select(User).where(User.id.in_(requester_ids))  # type: ignore[union-attr]
            ).all()
            if row.id is not None
        }
        artifacts = {
            int(row.id): row
            for row in session.exec(
                select(File).where(File.id.in_(file_ids))  # type: ignore[union-attr]
            ).all()
            if row.id is not None
        }
        models = {
            int(row.id): row
            for row in session.exec(
                select(Model).where(Model.id.in_(model_ids))  # type: ignore[union-attr]
            ).all()
            if row.id is not None
        }

        resolved: list[tuple[PrintJob, Printer | None, str | None]] = []
        selected_printer_ids: set[int] = set()
        for row in candidates:
            requested_printer_id = (
                row.printer_id if row.routing_strategy.value == "manual" else None
            )
            try:
                printer, blocked_reason = fleet.choose_printer(
                    session,
                    row.routing_strategy,
                    requested_printer_id,
                    snapshot=routing,
                    file_id=row.file_id,
                    plate_index=row.plate_index,
                    assignments=assigned_feeds.get(int(row.id), []),
                    check_feeds=True,
                    target_group=row.target_group,
                    compatibility_policy=row.compatibility_policy,
                )
            except fleet.FleetError as exc:
                printer, blocked_reason = None, exc.code
            if printer is not None and printer.id is not None:
                selected_printer_ids.add(int(printer.id))
            resolved.append((row, printer, blocked_reason))

        printer_roles = printer_rbac.effective_roles_for_user_printer_pairs(
            session,
            requester_ids,
            selected_printer_ids,
        )
        collection_ids = {
            int(model.collection_id)
            for model in models.values()
            if model.collection_id is not None
        }
        collection_roles = rbac.effective_roles_for_user_collection_pairs(
            session,
            requester_ids,
            collection_ids,
        )

        candidate: tuple[int, int, datetime] | None = None
        rates, estimate = None, None
        pending_updates: list[dict[str, object]] = []
        for row, printer, blocked_reason in resolved:
            requester = users.get(int(row.requested_by)) if row.requested_by else None
            artifact = artifacts.get(int(row.file_id))
            model = models.get(int(row.model_id))
            if row.requested_by is not None and (
                requester is None
                or not requester.is_active
                or requester.deleted_at is not None
            ):
                blocked_reason = "requester_access_revoked"
            elif (
                requester is not None
                and printer is not None
                and not printer_rbac.role_allows(
                    PrinterRole.ADMIN
                    if requester.is_superuser
                    else printer_roles.get((int(requester.id), int(printer.id))),
                    PrinterRole.PRINT,
                )
            ):
                blocked_reason = "printer_access_revoked"
            elif requester is not None and (
                artifact is None
                or model is None
                or not rbac.role_allows(
                    CollectionRole.ADMIN
                    if requester.is_superuser
                    else collection_roles.get(
                        (int(requester.id), int(model.collection_id))
                    )
                    if model.collection_id is not None
                    else None,
                    CollectionRole.EDIT,
                )
            ):
                blocked_reason = "collection_access_revoked"
            assigned_id = printer.id if printer else None
            hold = (
                FeedHoldReason(blocked_reason)
                if blocked_reason in FeedHoldReason._value2member_map_
                else None
            )
            assert row.id is not None
            if (
                blocked_reason is None
                and assigned_id is not None
                and printer is not None
            ):
                candidate = (row.id, assigned_id, row.updated_at)
                rates, estimate = production_costing.job_cost_snapshot(
                    session, printer, row, artifact
                )
                break
            if (
                row.printer_id != assigned_id
                or row.blocked_reason != blocked_reason
                or hold is not None
            ):
                pending_updates.append(
                    {
                        "job_id": row.id,
                        "job_version": row.updated_at,
                        "printer_id": assigned_id,
                        "printer_name": printer.name if printer else None,
                        "blocked_reason": None if hold else blocked_reason,
                        "hold_reason": hold,
                        "updated_at": claimed_at,
                    }
                )
        if pending_updates:
            # One bounded batch. A concurrent queue edit can supersede an
            # advisory routing decision, including one that would set a hold.
            jobs = PrintJob.__table__
            session.connection().execute(
                jobs.update()
                .where(
                    jobs.c.id == bindparam("job_id"),
                    jobs.c.updated_at == bindparam("job_version"),
                    jobs.c.state == PrintJobState.QUEUED,
                )
                .values(
                    printer_id=bindparam("printer_id"),
                    printer_name=bindparam("printer_name"),
                    blocked_reason=bindparam("blocked_reason"),
                    hold_reason=bindparam("hold_reason"),
                    updated_at=bindparam("updated_at"),
                ),
                pending_updates,
            )
        if candidate is None:
            session.commit()
            return None
        candidate_id, printer_id, expected_updated_at = candidate
        result = session.exec(
            update(PrintJob)
            .where(
                PrintJob.id == candidate_id,
                PrintJob.updated_at == expected_updated_at,
                col(PrintJob.hold_reason).is_(None),
                PrintJob.state == PrintJobState.QUEUED,
                PrintJob.dispatch_claimed_at.is_(None),  # type: ignore[union-attr]
                live(PrintJob),
            )
            .values(
                state=PrintJobState.UPLOADING,
                printer_id=printer_id,
                printer_name=next(
                    row.name for row in routing.printers if row.id == printer_id
                ),
                blocked_reason=None,
                production_rates=rates,
                production_cost=estimate,
                dispatch_claimed_at=claimed_at,
                start_requested_at=None,
                start_confirmed_at=None,
                dispatch_attempts=PrintJob.dispatch_attempts + 1,
                updated_at=claimed_at,
            )
        )
        if result.rowcount != 1:  # type: ignore[attr-defined]
            session.rollback()
            return None
        if not dispatch_leases.acquire(session, printer_id, candidate_id):
            session.rollback()
            return None
        session.commit()
        return candidate_id


async def dispatch_next(provider_builder: ProviderBuilder) -> int | None:
    """Atomically claim and dispatch oldest eligible assigned fleet job."""
    job_id = await asyncio.to_thread(_claim_next_sync)
    if job_id is None:
        return None

    try:
        await _dispatch_claimed(job_id, provider_builder)
        record_fleet_dispatch("started")
    except Exception as exc:  # noqa: BLE001 - terminal state must always persist
        code = (
            exc.code
            if isinstance(exc, (ProviderError, PrinterJobError))
            else "provider_error"
        )
        logger.warning("fleet dispatch failed job=%s code=%s", job_id, code)
        record_fleet_dispatch("failed")
        await asyncio.to_thread(_mark_dispatch_failed, job_id, code)
    return job_id


@dataclass(frozen=True)
class DispatchContext:
    printer: Printer
    artifact: File
    remote_filename: str
    plate_index: int | None
    subtask_id: str | None
    feeds: ProjectFeeds | None
    leased: bool


def _load_dispatch_context(job_id: int) -> DispatchContext:
    with get_session_factory().scoped_session() as session:
        job = session.get(PrintJob, job_id)
        if job is None or job.deleted_at is not None or job.printer_id is None:
            raise RuntimeError("queue_job_not_found")
        printer = session.get(Printer, job.printer_id)
        artifact = session.get(File, job.file_id)
        if printer is None or artifact is None:
            raise RuntimeError("queue_dependency_missing")
        if job.plate_index is not None:
            # Automatic routing can change the destination after the job was queued.
            job.remote_filename = build_traceable_remote_filename(
                artifact,
                plate_index=job.plate_index,
                native_project=printer.provider == PrinterProvider.BAMBU_LAN,
            )
            if printer.provider == PrinterProvider.BAMBU_LAN:
                job.provider_job_id = project_subtask_id(session, job.printer_id)
            session.add(job)
            session.commit()
            session.refresh(printer)
            session.refresh(artifact)
        return DispatchContext(
            printer=printer,
            artifact=artifact,
            remote_filename=job.remote_filename,
            plate_index=job.plate_index,
            subtask_id=job.provider_job_id,
            leased=job.dispatch_claimed_at is not None
            and session.get(PrinterDispatchLease, job.printer_id) is not None,
            feeds=feed_assignments.project_feeds(session, job)
            if job.plate_index is not None
            and printer.provider == PrinterProvider.BAMBU_LAN
            else None,
        )


def _mark_dispatch_failed(job_id: int, code: str) -> None:
    with get_session_factory().scoped_session() as session:
        if code in FeedHoldReason._value2member_map_:
            changed = (
                session.execute(
                    update(PrintJob)
                    .where(
                        PrintJob.id == job_id, PrintJob.state == PrintJobState.UPLOADING
                    )
                    .values(
                        state=PrintJobState.QUEUED,
                        hold_reason=FeedHoldReason(code),
                        provider_job_id=None,
                        dispatch_claimed_at=None,
                        start_requested_at=None,
                        start_confirmed_at=None,
                        production_cost=None,
                        production_rates=None,
                        updated_at=utcnow(),
                    )
                ).rowcount
                == 1
            )
            if changed:
                dispatch_leases.release(session, job_id)
        else:
            dispatch_leases.fail(session, job_id, code, queued=True)
        session.commit()


def _mark_dispatch_started(
    job_id: int, context: DispatchContext, receipt: TransferReceipt
) -> None:
    with get_session_factory().scoped_session() as session:
        if receipt.start_requested_at is not None:
            dispatch_leases.confirm_start(session, job_id, receipt.start_requested_at)
        else:
            # Older locally claimed work can finish its transfer without new proof.
            now = utcnow()
            # MQTT progress or completion can arrive before the start acknowledgement.
            session.exec(
                update(PrintJob)
                .where(PrintJob.id == job_id, PrintJob.state == PrintJobState.UPLOADING)
                .values(
                    state=PrintJobState.STARTED,
                    started_at=now,
                    error=None,
                    retryable=False,
                    blocked_reason=None,
                    updated_at=now,
                )
            )
            dispatch_leases.release(session, job_id)
        session.commit()
        upsert_printer_file(
            session,
            printer_id=int(context.printer.id),
            file_id=int(context.artifact.id),
            remote_filename=context.remote_filename,
            size_bytes=receipt.size_bytes,
            sha256=receipt.sha256,
            matched_by="upload_history",
            plate_index=context.plate_index,
        )


async def _dispatch_claimed(job_id: int, provider_builder: ProviderBuilder) -> None:
    context = await asyncio.to_thread(_load_dispatch_context, job_id)
    printer = context.printer
    if printer.connect_binding is not None:
        raise ProviderError(
            "connect_explicit_start_required", code="connect_explicit_start_required"
        )
    artifact = context.artifact
    remote_filename = context.remote_filename

    provider = provider_builder(printer)
    if not provider.capabilities.can_upload or not provider.capabilities.can_start:
        raise ProviderError(
            "operation_not_supported_for_provider",
            code="operation_not_supported_for_provider",
        )
    if provider.capabilities.requires_ready_before_send:
        status = await provider.query_status()
        state = str(
            status.get("result", {})
            .get("status", {})
            .get("print_stats", {})
            .get("state", "")
        ).lower()
        if state not in {"standby", "ready", "idle", "complete", "cancelled", "error"}:
            raise ProviderError("printer_not_ready", code="printer_not_ready")

    receipt = await transfer_artifact(
        get_backend(),
        provider,
        artifact,
        remote_filename,
        start_print=True,
        mark_outcome_unknown=True,
        plate_index=context.plate_index,
        subtask_id=context.subtask_id,
        feeds=context.feeds,
        job_id=job_id if context.leased else None,
    )

    await asyncio.to_thread(_mark_dispatch_started, job_id, context, receipt)


async def drain_dispatch_queue(
    provider_builder: ProviderBuilder, *, budget_seconds: float
) -> int:
    """Dispatch eligible queued fleet jobs until none is eligible or time runs out."""
    import time

    deadline = time.monotonic() + budget_seconds
    dispatched = 0
    while time.monotonic() < deadline:
        scheduler_status.last_tick_at = utcnow()
        try:
            job_id = await dispatch_next(provider_builder)
            scheduler_status.last_error = None
        except Exception as exc:  # noqa: BLE001 - one bad claim ends the slice
            logger.exception("fleet dispatch slice failed")
            scheduler_status.last_error = exc.__class__.__name__
            break
        if job_id is None:
            break
        dispatched += 1
        scheduler_status.last_dispatch_at = utcnow()
    return dispatched
