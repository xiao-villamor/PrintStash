from __future__ import annotations

import asyncio
import secrets
import time
from collections import deque
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Collection, Mapping, Protocol, cast, runtime_checkable

from printstash_core.gcode import PrintArtifactFormatError, classify_print_artifact
from printstash_core.printers import LastRun, ProviderCapabilities, StartRefusal
from printstash_core.printers.bambu import BambuClient
from printstash_core.printers.bambu_feeds import ProjectFeeds
from printstash_core.printers.contracts import ProjectPrintClient
from sqlalchemy import bindparam, case, or_, true, update
from sqlmodel import Session, col, select

from app.core.errors import OperationError
from app.core.logging import get_logger
from app.core.metrics import record_fleet_dispatch
from app.core.time import utcnow
from app.core.worker_context import WorkerThreadContext
from app.db.models import (
    CollectionRole,
    CompatibilityPolicy,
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
    RoutingStrategy,
    StockReason,
    User,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.db.transactions import begin_write
from app.modules.identity import printer_rbac, rbac
from app.modules.media.sliced_gcode import is_container, plate_toolpath
from app.modules.media.three_mf_preview import EmbeddedGcodeError
from app.modules.printing import (
    dispatch_leases,
    feed_assignments,
    fleet,
    materials,
    production_attempts,
    production_costing,
    spool_reservations,
    start_schedule,
)
from app.modules.printing.dispatch_readiness import (
    ReadinessClient,
    proves_no_start,
    reason_to_wait,
    refusal_in,
    require_ready_to_send,
    require_ready_to_start,
)
from app.modules.printing.printer_files import (
    build_traceable_remote_filename,
    record_upload,
)
from app.modules.printing.printer_provider import (
    CapabilityLookup,
    PrinterProviderClient,
    ProviderError,
    PrusaLinkProvider,
    UltiMakerProvider,
    capabilities_for_provider,
)
from app.modules.storage.artifact_content import (
    ArtifactContentError,
    ArtifactContentMissingError,
    resolve,
)
from app.modules.storage.hashing import sha256_file
from app.modules.storage.storage_backend.contracts import StorageBackend
from app.modules.storage.storage_backend.runtime import get_backend

logger = get_logger(__name__)

ProviderBuilder = Callable[[Printer], PrinterProviderClient]


@dataclass
class FleetSchedulerStatus:
    """What this process remembers of its passes; a restart may lose all of it.

    ``waiting`` holds the printers that refused in a pass without time for the
    whole queue, the longest unasked first. The next pass asks them last. Lost,
    it costs one more question to each of them.
    """

    last_tick_at: datetime | None = None
    last_dispatch_at: datetime | None = None
    last_error: str | None = None
    waiting: dict[int, str] = field(default_factory=dict)


scheduler_status = FleetSchedulerStatus()
_CANDIDATE_BATCH_SIZE = 100
UNCLASSIFIED_CAPTURE_FAILURE = "artifact_capture_failed"


def reproducibility_payload(
    job: Any,
    *,
    download_url: str | None = None,
    file_type: FileType | str | None = None,
) -> dict[str, Any]:
    """Compose the typed reproducibility contract for read schemas.

    The payload groups provider fields as
    identity/metadata, while ``exact`` is reported only when an archived
    Artifact (and therefore a download seam) exists. A capture failure without
    a code of its own is reported by the generic code, never by the text of
    the exception behind it.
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
    if error_code == UNCLASSIFIED_CAPTURE_FAILURE:
        error_message = error_code
    elif error_message is None and error_code is not None:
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


class TransferClient(ReadinessClient, Protocol):
    """The printer operations a transfer uses, whichever provider supplies them."""

    async def upload(
        self, local_path: Path, remote_filename: str
    ) -> dict[str, Any]: ...

    async def start(self, remote_filename: str) -> dict[str, Any]: ...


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
                        col(PrintJob.provider_job_id) == identity,
                        col(PrintJob.external_subtask_id) == identity,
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
    command that may have reached the printer.
    """
    if isinstance(exc, ProviderError):
        return exc.code
    return "provider_error"


def _start_may_have_begun(
    code: str, *, crossed_fence: bool, sent_to_bambu: bool
) -> bool:
    """Whether a failed start leaves the printer's state in doubt.

    A managed command that crossed the fence is ambiguous unless the provider
    positively rejected it.
    """
    if code == dispatch_leases.OUTCOME_UNKNOWN:
        return True
    refused_before_publish = sent_to_bambu and code in FeedHoldReason._value2member_map_
    return crossed_fence and not proves_no_start(code) and not refused_before_publish


async def transfer_artifact(
    backend: StorageBackend,
    provider: TransferClient,
    artifact: File,
    remote_filename: str,
    *,
    start_print: bool,
    printer_id: int | None = None,
    mark_outcome_unknown: bool = False,
    subtask_id: str | None = None,
    plate_index: int | None = None,
    feeds: ProjectFeeds | None = None,
    attempt: dispatch_leases.DispatchAttempt | None = None,
    authority: dispatch_leases.DispatchAuthority | None = None,
    managed_start: dispatch_leases.StockStart | None = None,
    last_run: LastRun | None = None,
) -> TransferReceipt:
    """Single storage-to-provider transfer seam for immediate and queued sends.

    ``last_run`` is the answer of a provider that repeats the readiness check in
    its own start command. Without it the printer is asked just before the start,
    after everything else that can take time.
    """
    try:
        try:
            handle = resolve(artifact, backend=backend)
            async with AsyncExitStack() as stack:
                local = await stack.enter_async_context(
                    WorkerThreadContext(handle.materialize())
                )
                toolpath = local
                filename = artifact.original_filename
                if is_container(artifact):
                    if plate_index is None:
                        raise PrinterJobError("plate_selection_required")
                    toolpath = await stack.enter_async_context(
                        WorkerThreadContext(plate_toolpath(local, plate_index))
                    )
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
                bambu = provider if isinstance(provider, BambuClient) else None
                project_client = None
                if plate_index is not None and remote_filename.lower().endswith(".3mf"):
                    if not isinstance(provider, ProjectPrintClient):
                        raise PrinterJobError("artifact_format_not_supported")
                    if start_print and subtask_id is None:
                        raise PrinterJobError("project_subtask_required")
                    project_client = provider
                else:
                    local = toolpath
                size_bytes = local.stat().st_size
                sha256 = await asyncio.to_thread(sha256_file, local)
                requested_at = None
                if printer_id is not None:
                    assert artifact.id is not None
                    await asyncio.to_thread(
                        dispatch_leases.authorize_upload,
                        artifact.id,
                        artifact.model_id,
                        managed=managed_start is not None,
                        authority=authority,
                    )
                # An upload alone never starts a print, so its failure is definite.
                prusalink = (
                    provider if isinstance(provider, PrusaLinkProvider) else None
                )
                storage_root = None
                combined = (
                    provider.native_queue
                    if isinstance(provider, UltiMakerProvider) and start_print
                    else None
                )
                if prusalink is not None:
                    storage_root = await prusalink.upload_with_storage(
                        local, remote_filename
                    )
                elif combined is None:
                    await provider.upload(local, remote_filename)
                if printer_id is not None and combined is None:
                    assert artifact.id is not None
                    await asyncio.to_thread(
                        record_upload,
                        printer_id,
                        artifact.id,
                        remote_filename,
                        plate_index,
                        size_bytes,
                        sha256,
                        storage_root,
                    )
                if start_print:
                    before_publish = None
                    observation = None
                    if managed_start is not None:
                        try:
                            observation = await spool_reservations.observe(
                                managed_start.actor, managed_start.selection_target
                            )
                        except OperationError as exc:
                            raise dispatch_leases.StockStartRefused(exc.code) from exc
                    if last_run is None:
                        last_run = await require_ready_to_start(provider)
                    if managed_start is not None:
                        assert attempt is not None

                        def fence() -> None:
                            nonlocal requested_at
                            requested_at = dispatch_leases.begin_start(
                                attempt,
                                stock=managed_start,
                                observation=observation,
                                command_feed_slots=(
                                    spool_reservations.feed_slots(feeds.assignments)
                                    if feeds is not None
                                    else None
                                ),
                                last_run=last_run,
                            )

                        if prusalink is not None or bambu is not None:
                            before_publish = fence
                        else:
                            await asyncio.to_thread(fence)
                    elif attempt is not None:
                        requested_at = await asyncio.to_thread(
                            dispatch_leases.begin_start,
                            attempt,
                            authority=authority,
                            last_run=last_run,
                        )
                    try:
                        if (
                            project_client is not None
                            and plate_index is not None
                            and subtask_id is not None
                        ):
                            evidence = (
                                partial(
                                    feed_assignments.persist_start_evidence,
                                    attempt.job_id,
                                )
                                if attempt is not None
                                else None
                            )
                            if bambu is not None and before_publish is not None:
                                await bambu.start_project(
                                    remote_filename,
                                    plate_index,
                                    subtask_id,
                                    feeds=feeds,
                                    on_validated=evidence,
                                    before_publish=before_publish,
                                )
                            else:
                                await project_client.start_project(
                                    remote_filename,
                                    plate_index,
                                    subtask_id,
                                    feeds=feeds,
                                    on_validated=evidence,
                                )
                        elif bambu is not None and before_publish is not None:
                            await bambu.start(
                                remote_filename, before_publish=before_publish
                            )
                        elif prusalink is not None:
                            assert storage_root is not None
                            await prusalink.start(
                                f"/{storage_root}/{remote_filename}",
                                before_publish=(
                                    partial(asyncio.to_thread, before_publish)
                                    if before_publish is not None
                                    else None
                                ),
                            )
                        elif combined is not None:
                            await combined.submit(local, remote_filename)
                        else:
                            await provider.start(remote_filename)
                    except Exception as exc:
                        if mark_outcome_unknown and _start_may_have_begun(
                            start_failure_code(exc),
                            crossed_fence=managed_start is not None
                            and requested_at is not None,
                            sent_to_bambu=bambu is not None,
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
    """Settle each interrupted transfer without nesting other job locks."""
    factory = get_session_factory()
    now = utcnow()
    with factory.scoped_session() as session:
        job_ids = [
            job.id
            for job in session.exec(dispatch_leases.stranded_attempts(now))
            if job.id is not None
        ]
    count = 0
    for job_id in sorted(job_ids):
        with factory.scoped_session() as session:
            job = session.get(PrintJob, job_id)
            if job is not None and dispatch_leases.reconcile_attempt(session, job, now):
                session.commit()
                count += 1
    return count


@dataclass(frozen=True)
class StockDispatchCandidate:
    job_id: int
    printer_id: int
    job_version: datetime
    selection_target: str
    requester_id: int | None
    actor: spool_reservations.StockActor | None
    manual: bool


@dataclass(frozen=True)
class _RequesterAccess:
    """What the people who asked for one batch of prints may still do."""

    users: Mapping[int, User]
    printer_roles: Mapping[tuple[int, int], PrinterRole | None]
    collection_roles: Mapping[tuple[int, int], CollectionRole | None]

    @classmethod
    def load(
        cls,
        session: Session,
        *,
        users: Mapping[int, User],
        requester_ids: set[int],
        printer_ids: set[int],
        models: Collection[Model],
    ) -> _RequesterAccess:
        return cls(
            users,
            printer_rbac.effective_roles_for_user_printer_pairs(
                session, requester_ids, printer_ids
            ),
            rbac.effective_roles_for_user_collection_pairs(
                session,
                requester_ids,
                {
                    int(model.collection_id)
                    for model in models
                    if model.collection_id is not None
                },
            ),
        )

    def requester(self, job: PrintJob) -> User | None:
        return self.users.get(int(job.requested_by)) if job.requested_by else None

    def refusal(
        self,
        job: PrintJob,
        printer: Printer | None,
        artifact: File | None,
        model: Model | None,
    ) -> str | None:
        """Why ``job`` may no longer print for its requester, or None if it may.

        A job that nobody asked for has no access to lose.
        """
        if job.requested_by is None:
            return None
        requester = self.requester(job)
        if (
            requester is None
            or not requester.is_active
            or requester.deleted_at is not None
        ):
            return "requester_access_revoked"
        if printer is not None and not printer_rbac.role_allows(
            PrinterRole.ADMIN
            if requester.is_superuser
            else self._printer_role(job.requested_by, printer),
            PrinterRole.PRINT,
        ):
            return "printer_access_revoked"
        if (
            artifact is None
            or model is None
            or not rbac.role_allows(
                CollectionRole.ADMIN
                if requester.is_superuser
                else self._collection_role(job.requested_by, model),
                CollectionRole.EDIT,
            )
        ):
            return "collection_access_revoked"
        return None

    def _printer_role(self, user_id: int, printer: Printer) -> PrinterRole | None:
        if printer.id is None:
            return None
        return self.printer_roles.get((user_id, printer.id))

    def _collection_role(self, user_id: int, model: Model) -> CollectionRole | None:
        if model.collection_id is None:
            return None
        return self.collection_roles.get((user_id, model.collection_id))


def _claim_next_sync(
    excluded: Collection[int] = (),
    refused: Mapping[int, str] = MappingProxyType({}),
    capabilities: CapabilityLookup = capabilities_for_provider,
) -> dispatch_leases.DispatchAttempt | StockDispatchCandidate | None:
    """Resolve and claim one job using a bounded, fixed-query scheduler batch.

    Skips the jobs in ``excluded`` and the printers in ``refused``. The jobs
    that wait for one of those printers show its reason.
    """
    claimed_at = utcnow()
    with get_session_factory().scoped_session() as session:
        candidate_scope = col(PrintJob.id).not_in(excluded) if excluded else true()
        candidates = list(
            session.exec(
                select(PrintJob)
                .where(
                    col(PrintJob.state) == PrintJobState.QUEUED,
                    candidate_scope,
                    col(PrintJob.id).not_in(spool_reservations.held_jobs()),
                    col(PrintJob.hold_reason).is_(None),
                    col(PrintJob.dispatch_claimed_at).is_(None),
                    start_schedule.may_start(claimed_at),
                    live(PrintJob),
                )
                .order_by(
                    col(PrintJob.blocked_reason).is_not(None),
                    case(
                        (col(PrintJob.priority) == JobPriority.RUSH, 0),
                        (col(PrintJob.priority) == JobPriority.NORMAL, 1),
                        else_=2,
                    ),
                    col(PrintJob.queue_position),
                    col(PrintJob.created_at),
                    col(PrintJob.id),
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
        routing = fleet.build_routing_snapshot(session, file_ids, refused=refused)
        assigned_feeds = feed_assignments.selections_for_jobs(
            session,
            {
                job.id
                for job in candidates
                if job.id is not None and job.plate_index is not None
            },
        )
        users = {
            int(row.id): row
            for row in session.exec(
                select(User).where(col(User.id).in_(requester_ids))
            ).all()
            if row.id is not None
        }
        artifacts = {
            int(row.id): row
            for row in session.exec(
                select(File).where(col(File.id).in_(file_ids))
            ).all()
            if row.id is not None
        }
        models = {
            int(row.id): row
            for row in session.exec(
                select(Model).where(col(Model.id).in_(model_ids))
            ).all()
            if row.id is not None
        }

        resolved: list[tuple[PrintJob, Printer | None, str | None]] = []
        selected_printer_ids: set[int] = set()
        for row in candidates:
            assert row.id is not None
            requested_printer_id = (
                row.printer_id if row.routing_strategy.value == "manual" else None
            )
            try:
                printer, blocked_reason = fleet.choose_printer(
                    session,
                    row.routing_strategy,
                    requested_printer_id,
                    snapshot=routing,
                    capabilities=capabilities,
                    file_id=row.file_id,
                    plate_index=row.plate_index,
                    assignments=assigned_feeds.get(row.id, []),
                    check_feeds=True,
                    target_group=row.target_group,
                    compatibility_policy=(
                        CompatibilityPolicy.SAFE
                        if row.spool_selection_target is not None
                        else row.compatibility_policy
                    ),
                    check_manual_compatibility=row.spool_selection_target is None,
                )
            except fleet.FleetError as exc:
                blocked_reason = exc.code
                printer = next(
                    (p for p in routing.printers if p.id == requested_printer_id), None
                )
            if printer is not None and printer.id is not None:
                selected_printer_ids.add(int(printer.id))
                blocked_reason = reason_to_wait(blocked_reason, refused.get(printer.id))
            resolved.append((row, printer, blocked_reason))

        access = _RequesterAccess.load(
            session,
            users=users,
            requester_ids=requester_ids,
            printer_ids=selected_printer_ids,
            models=models.values(),
        )

        candidate: (
            tuple[dispatch_leases.DispatchAttempt, int, datetime]
            | StockDispatchCandidate
            | None
        ) = None
        rates, estimate = None, None
        pending_updates: list[dict[str, object]] = []
        for row, printer, blocked_reason in resolved:
            requester = access.requester(row)
            artifact = artifacts.get(int(row.file_id))
            model = models.get(int(row.model_id))
            assigned_id = printer.id if printer else None
            assert row.id is not None
            routed = blocked_reason is None
            blocked_reason = (
                access.refusal(row, printer, artifact, model) or blocked_reason
            )
            if (
                routed
                and assigned_id is not None
                and row.spool_selection_target is not None
                and artifact is not None
                and artifact.deleted_at is None
                and model is not None
                and model.deleted_at is None
            ):
                actor = (
                    spool_reservations.StockActor(requester.id, requester.auth_version)
                    if blocked_reason is None
                    and requester is not None
                    and requester.id is not None
                    and requester.is_superuser
                    and requester.is_active
                    and requester.deleted_at is None
                    else None
                )
                candidate = StockDispatchCandidate(
                    row.id,
                    assigned_id,
                    row.updated_at,
                    row.spool_selection_target,
                    row.requested_by,
                    actor,
                    row.routing_strategy == RoutingStrategy.MANUAL,
                )
                break
            hold = (
                FeedHoldReason(blocked_reason)
                if blocked_reason in FeedHoldReason._value2member_map_
                else None
            )
            if (
                blocked_reason is None
                and assigned_id is not None
                and printer is not None
                and row.spool_selection_target is None
            ):
                candidate = (
                    dispatch_leases.DispatchAttempt(row.id, row.dispatch_attempts + 1),
                    assigned_id,
                    row.updated_at,
                )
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
            if (
                len(pending_updates) > 1
                and session.get_bind().dialect.name == "postgresql"
            ):
                # The first update takes the shared library revision. Lock
                # all rows in the lane editor's order before that trigger can
                # run, so an editor holding a later job can finish its write.
                session.exec(
                    select(col(PrintJob.id))
                    .where(
                        col(PrintJob.id).in_(row["job_id"] for row in pending_updates)
                    )
                    .order_by(col(PrintJob.id))
                    .with_for_update()
                ).all()
            session.connection().execute(
                update(PrintJob)
                .where(
                    col(PrintJob.id) == bindparam("job_id"),
                    col(PrintJob.updated_at) == bindparam("job_version"),
                    col(PrintJob.state) == PrintJobState.QUEUED,
                )
                .values(
                    printer_id=bindparam("printer_id"),
                    printer_name=bindparam("printer_name"),
                    blocked_reason=bindparam("blocked_reason"),
                    hold_reason=bindparam("hold_reason"),
                    updated_at=bindparam("updated_at"),
                ),
                sorted(pending_updates, key=lambda row: cast(int, row["job_id"])),
            )
        if candidate is None:
            session.commit()
            return None
        if isinstance(candidate, StockDispatchCandidate):
            session.commit()
            return candidate
        attempt, printer_id, expected_updated_at = candidate
        printer_name = next(
            row.name for row in routing.printers if row.id == printer_id
        )
        if pending_updates:
            # Queue edits lock jobs by ID. The next runnable job can have a
            # lower ID than an earlier blocked row. Release the advisory writes
            # before taking its lock, then claim only the version we inspected.
            session.commit()
        if not _stage_dispatch_claim(
            session,
            attempt.job_id,
            printer_id,
            expected_updated_at,
            claimed_at,
            printer_name,
            rates,
            estimate,
        ):
            session.rollback()
            return None
        session.commit()
        return attempt


def _stage_dispatch_claim(
    session: Session,
    candidate_id: int,
    printer_id: int,
    expected_updated_at: datetime,
    claimed_at: datetime,
    printer_name: str,
    rates: dict[str, Any] | None,
    estimate: dict[str, Any] | None,
    *,
    leased: bool = False,
) -> bool:
    result = session.exec(
        update(PrintJob)
        .where(
            col(PrintJob.id) == candidate_id,
            col(PrintJob.updated_at) == expected_updated_at,
            col(PrintJob.hold_reason).is_(None),
            col(PrintJob.state) == PrintJobState.QUEUED,
            col(PrintJob.dispatch_claimed_at).is_(None),
            live(PrintJob),
        )
        .values(
            state=PrintJobState.UPLOADING,
            printer_id=printer_id,
            printer_name=printer_name,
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
    if result.rowcount != 1:
        return False
    if not leased and not dispatch_leases.acquire(session, printer_id, candidate_id):
        return False
    return True


def _lock_stock_candidate(
    session: Session, candidate: StockDispatchCandidate
) -> PrintJob | None:
    begin_write(session, immediate=True)
    production_attempts.lock_printer(session, candidate.printer_id)
    job = production_attempts.lock_job(session, candidate.job_id)
    if (
        job is None
        or job.state != PrintJobState.QUEUED
        or job.deleted_at is not None
        or job.dedupe_absorbed_at is not None
        or job.hold_reason is not None
        or job.dispatch_claimed_at is not None
        or job.start_requested_at is not None
        or job.start_confirmed_at is not None
        or job.updated_at != candidate.job_version
        or job.spool_selection_target != candidate.selection_target
        or job.requested_by != candidate.requester_id
        or candidate.manual != (job.routing_strategy == RoutingStrategy.MANUAL)
        or (candidate.manual and job.printer_id != candidate.printer_id)
    ):
        return None
    return job


def _hold_stock_candidate(
    candidate: StockDispatchCandidate,
    reason: StockReason,
    *,
    check_compatibility: bool = False,
) -> bool:
    with get_session_factory().scoped_session() as session:
        job = _lock_stock_candidate(session, candidate)
        if job is None:
            return False
        if check_compatibility:
            try:
                spool_reservations.require_saved_compatibility(
                    session, job, candidate.printer_id
                )
            except OperationError as exc:
                if exc.code != materials.CONFIRMATION_REQUIRED:
                    return False
            else:
                return False
        lease = session.exec(
            select(col(PrinterDispatchLease.job_id))
            .where(col(PrinterDispatchLease.job_id) == candidate.job_id)
            .with_for_update()
        ).one_or_none()
        if lease is not None:
            return False
        if candidate.actor is None and candidate.requester_id is not None:
            spool_reservations.lock_stock(session)
            if spool_reservations.eligible_requesters(
                session, [candidate.requester_id], lock=True
            ):
                # The candidate had no authority to observe. Scan it again
                # with the requester's new authorization snapshot.
                return False
        if not spool_reservations.stage_execution_hold(session, job, reason):
            return False
        if check_compatibility:
            job.blocked_reason = materials.CONFIRMATION_REQUIRED
        job.updated_at = max(
            utcnow().replace(tzinfo=None), job.updated_at + timedelta(microseconds=1)
        )
        session.commit()
        return True


def _claim_stock_dispatch(
    candidate: StockDispatchCandidate,
    observation: spool_reservations.StockObservation,
    refused: Collection[int] = (),
    capabilities: CapabilityLookup = capabilities_for_provider,
) -> dispatch_leases.FleetStockClaim | StockReason | None:
    assert candidate.actor is not None
    with get_session_factory().scoped_session() as session:
        job = _lock_stock_candidate(session, candidate)
        if job is None:
            return None
        routing = fleet.build_routing_snapshot(session, {job.file_id}, refused=refused)
        feeds = feed_assignments.selections_for_jobs(session, {candidate.job_id})
        printer, reason = fleet.choose_printer(
            session,
            job.routing_strategy,
            job.printer_id,
            snapshot=routing,
            capabilities=capabilities,
            file_id=job.file_id,
            plate_index=job.plate_index,
            assignments=feeds.get(candidate.job_id, []),
            check_feeds=True,
            target_group=job.target_group,
            compatibility_policy=CompatibilityPolicy.SAFE,
            check_manual_compatibility=False,
        )
        artifact = session.get(File, job.file_id, populate_existing=True)
        model = session.get(Model, job.model_id, populate_existing=True)
        if (
            reason is not None
            or printer is None
            or printer.id != candidate.printer_id
            or artifact is None
            or artifact.deleted_at is not None
            or model is None
            or model.deleted_at is not None
        ):
            return None
        if candidate.manual:
            spool_reservations.require_saved_compatibility(
                session, job, candidate.printer_id
            )
        if not dispatch_leases.acquire(session, candidate.printer_id, candidate.job_id):
            return None
        job.printer_id = candidate.printer_id
        job.printer_name = printer.name
        decision = spool_reservations.stage_claim(
            session, candidate.actor, job, observation
        )
        if not decision.granted:
            dispatch_leases.release(session, candidate.job_id)
            session.commit()
            return decision.reason
        rates, estimate = production_costing.job_cost_snapshot(
            session, printer, job, artifact
        )
        claim = dispatch_leases.FleetStockClaim(
            candidate.job_id,
            candidate.printer_id,
            job.dispatch_attempts + 1,
            candidate.selection_target,
            candidate.actor,
            printer.edit_version,
        )
        # The lease was inserted before taking the stock mutex. Commit it with
        # the frozen allocation and the exact queue row.
        if not _stage_dispatch_claim(
            session,
            candidate.job_id,
            candidate.printer_id,
            candidate.job_version,
            utcnow(),
            printer.name,
            rates,
            estimate,
            leased=True,
        ):
            return None
        session.commit()
        return claim


async def _claim_next(
    excluded: set[int],
    refused: Mapping[int, str],
    deadline: float | None,
    capabilities: CapabilityLookup,
) -> tuple[
    dispatch_leases.DispatchAttempt | None, dispatch_leases.FleetStockClaim | None
]:
    """Claim the next job, holding each verified plan its stock refuses."""
    claimed = await asyncio.to_thread(_claim_next_sync, excluded, refused, capabilities)
    while isinstance(claimed, StockDispatchCandidate):
        if deadline is not None and time.monotonic() >= deadline:
            return None, None
        held = False
        if claimed.actor is None:
            held = await asyncio.to_thread(
                _hold_stock_candidate, claimed, StockReason.REVIEW_REQUIRED
            )
        elif claimed.manual and await asyncio.to_thread(
            _hold_stock_candidate,
            claimed,
            StockReason.REVIEW_REQUIRED,
            check_compatibility=True,
        ):
            held = True
        else:
            try:
                observation = await spool_reservations.observe(
                    claimed.actor, claimed.selection_target
                )
                result = await asyncio.to_thread(
                    _claim_stock_dispatch, claimed, observation, refused, capabilities
                )
                if isinstance(result, dispatch_leases.FleetStockClaim):
                    return result.attempt, result
                held = result is not None
            except OperationError as exc:
                logger.info(
                    "stock claim refused job=%s code=%s", claimed.job_id, exc.code
                )
                reason = dispatch_leases.stock_refusal_reason(exc.code)
                if reason is not None:
                    held = await asyncio.to_thread(
                        _hold_stock_candidate,
                        claimed,
                        reason,
                        check_compatibility=exc.code == materials.CONFIRMATION_REQUIRED,
                    )
        if not held:
            excluded.add(claimed.job_id)
        if len(excluded) >= _CANDIDATE_BATCH_SIZE:
            return None, None
        claimed = await asyncio.to_thread(
            _claim_next_sync, excluded, refused, capabilities
        )
    return claimed, None


@runtime_checkable
class _DispatchProviders(Protocol):
    def __call__(self, printer: Printer, /) -> PrinterProviderClient: ...
    def capabilities(self, provider: PrinterProvider, /) -> ProviderCapabilities: ...


async def dispatch_next(
    provider_builder: ProviderBuilder,
    *,
    deadline: float | None = None,
    refused: dict[int, str] | None = None,
    capabilities: CapabilityLookup | None = None,
) -> int | None:
    """Atomically claim and dispatch oldest eligible assigned fleet job.

    A printer that refuses the start is left alone: the job goes back to the
    queue with the reason, and the next job for another printer takes its turn.
    ``refused`` names the printers to leave alone from the start, and gains the
    ones that refuse now. A wrapper around a registry must also expose its
    capabilities or pass the lookup explicitly. Plain builders use the built-in
    adapters.
    """
    if capabilities is None:
        capabilities = (
            provider_builder.capabilities
            if isinstance(provider_builder, _DispatchProviders)
            else capabilities_for_provider
        )
    excluded: set[int] = set()
    refused = {} if refused is None else refused
    while True:
        attempt, claim = await _claim_next(excluded, refused, deadline, capabilities)
        if attempt is None:
            return None
        refusal = await _dispatch_attempt(attempt, claim, provider_builder)
        if refusal is None:
            return attempt.job_id
        printer_id, reason = refusal
        refused[printer_id] = reason.value
        if deadline is not None and time.monotonic() >= deadline:
            return None


async def _dispatch_attempt(
    attempt: dispatch_leases.DispatchAttempt,
    claim: dispatch_leases.FleetStockClaim | None,
    provider_builder: ProviderBuilder,
) -> tuple[int, StartRefusal] | None:
    """Send one claimed job; say which printer it still waits for, and why."""
    job_id = attempt.job_id
    try:
        if claim is None:
            await _dispatch_claimed(attempt, provider_builder)
        else:
            await _dispatch_claimed(attempt, provider_builder, claim=claim)
        record_fleet_dispatch("started")
    except dispatch_leases.StockHoldWriteError as exc:
        raise exc.error from None
    except Exception as exc:  # noqa: BLE001 - terminal state must always persist
        code = (
            exc.code
            if isinstance(exc, (ProviderError, PrinterJobError, OperationError))
            else "provider_error"
        )
        if (refusal := refusal_in(exc)) is not None:
            logger.info("fleet dispatch waits job=%s reason=%s", job_id, refusal)
            record_fleet_dispatch("waiting")
            printer_id = await asyncio.to_thread(_return_to_queue, attempt, claim=claim)
            return None if printer_id is None else (printer_id, refusal)
        logger.warning("fleet dispatch failed job=%s code=%s", job_id, code)
        record_fleet_dispatch("failed")
        if (
            claim is not None
            and isinstance(exc, dispatch_leases.StockStartRefused)
            and (reason := dispatch_leases.stock_refusal_reason(code)) is not None
        ):
            if exc.needs_hold_check:
                await asyncio.to_thread(dispatch_leases.hold_stock_claim, claim, reason)
        else:
            await asyncio.to_thread(_mark_dispatch_failed, attempt, code, claim=claim)
    return None


@dataclass(frozen=True)
class DispatchContext:
    printer: Printer
    artifact: File
    remote_filename: str
    plate_index: int | None
    subtask_id: str | None
    feeds: ProjectFeeds | None
    leased: bool
    authority: dispatch_leases.DispatchAuthority | None
    stock_start: dispatch_leases.StockStart | None = None


def _load_dispatch_context(
    attempt: dispatch_leases.DispatchAttempt,
    claim: dispatch_leases.FleetStockClaim | None = None,
) -> DispatchContext:
    with get_session_factory().scoped_session() as session:
        if claim is not None:
            job = dispatch_leases.lock_stock_claim(session, claim)
            if (
                job is None
                or job.start_requested_at is not None
                or job.start_confirmed_at is not None
            ):
                raise dispatch_leases.StockStartRefused(
                    "stock_review_required", needs_hold_check=False
                )
        else:
            job = session.get(PrintJob, attempt.job_id)
        if (
            job is None
            or not attempt.owns(job)
            or job.deleted_at is not None
            or job.printer_id is None
        ):
            raise RuntimeError("queue_job_not_found")
        printer = session.get(Printer, job.printer_id)
        artifact = session.get(File, job.file_id)
        if claim is not None and (
            printer is None
            or artifact is None
            or printer.edit_version != claim.printer_version
            or printer.deleted_at is not None
            or artifact.deleted_at is not None
        ):
            raise dispatch_leases.StockStartRefused("stock_selection_changed")
        if printer is None or artifact is None:
            raise RuntimeError("queue_dependency_missing")
        if job.spool_selection_target is not None and claim is None:
            raise dispatch_leases.StockStartRefused("stock_review_required")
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
        lease = session.get(PrinterDispatchLease, job.printer_id)
        authority = None
        if claim is None and job.requested_by is not None:
            authority = dispatch_leases.DispatchAuthority.capture(
                job.printer_id, session.get(User, job.requested_by)
            )
        return DispatchContext(
            printer=printer,
            authority=authority,
            artifact=artifact,
            remote_filename=job.remote_filename,
            plate_index=job.plate_index,
            subtask_id=job.provider_job_id,
            leased=claim is not None
            or (
                job.dispatch_claimed_at is not None
                and lease is not None
                and lease.job_id == attempt.job_id
            ),
            stock_start=dispatch_leases.stock_start_for(
                job,
                printer,
                claim.actor,
                printer_version=claim.printer_version,
                artifact_sha256=artifact.sha256,
                claim=claim,
            )
            if claim is not None
            else None,
            feeds=feed_assignments.project_feeds(session, job)
            if job.plate_index is not None
            and printer.provider == PrinterProvider.BAMBU_LAN
            else None,
        )


def _return_to_queue(
    attempt: dispatch_leases.DispatchAttempt,
    *,
    claim: dispatch_leases.FleetStockClaim | None = None,
    hold: FeedHoldReason | None = None,
) -> int | None:
    """Give back a claimed job whose start was certainly never sent.

    Returns the printer it had claimed, or ``None`` when this attempt no longer
    owned the job.
    """
    with get_session_factory().scoped_session() as session:
        job = (
            dispatch_leases.lock_stock_claim(session, claim)
            if claim is not None
            else production_attempts.lock_job(session, attempt.job_id)
        )
        if job is None or not attempt.owns(job):
            return None
        printer_id = job.printer_id
        dispatch_leases.lock_stock_settlement(session, [job])
        changed = (
            session.exec(
                update(PrintJob)
                .where(attempt.transferring())
                .values(
                    state=PrintJobState.QUEUED,
                    hold_reason=hold,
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
        if not changed:
            return None
        dispatch_leases.release_unstarted(session, job, confirmed=True)
        session.commit()
        return printer_id


def _mark_dispatch_failed(
    attempt: dispatch_leases.DispatchAttempt,
    code: str,
    *,
    claim: dispatch_leases.FleetStockClaim | None = None,
) -> None:
    if code in FeedHoldReason._value2member_map_:
        _return_to_queue(attempt, claim=claim, hold=FeedHoldReason(code))
        return
    with get_session_factory().scoped_session() as session:
        if claim is not None and (
            dispatch_leases.lock_stock_claim(session, claim) is None
        ):
            return
        dispatch_leases.fail(
            session,
            attempt,
            code,
            queued=True,
            definitely_not_started=proves_no_start(code),
        )
        session.commit()


def _mark_dispatch_started(
    attempt: dispatch_leases.DispatchAttempt, receipt: TransferReceipt
) -> None:
    with get_session_factory().scoped_session() as session:
        if receipt.start_requested_at is not None:
            dispatch_leases.confirm_start(
                session, attempt.job_id, receipt.start_requested_at
            )
        else:
            # Older locally claimed work can finish its transfer without new proof.
            now = utcnow()
            # MQTT progress or completion can arrive before the start acknowledgement.
            started = session.exec(
                update(PrintJob)
                .where(attempt.transferring())
                .values(
                    state=PrintJobState.STARTED,
                    started_at=now,
                    error=None,
                    retryable=False,
                    blocked_reason=None,
                    updated_at=now,
                )
            )
            if started.rowcount == 1:
                dispatch_leases.release(session, attempt.job_id)
        session.commit()


async def _dispatch_claimed(
    attempt: dispatch_leases.DispatchAttempt,
    provider_builder: ProviderBuilder,
    *,
    claim: dispatch_leases.FleetStockClaim | None = None,
) -> None:
    context = (
        await asyncio.to_thread(_load_dispatch_context, attempt)
        if claim is None
        else await asyncio.to_thread(_load_dispatch_context, attempt, claim)
    )
    printer = context.printer
    assert printer.id is not None
    artifact = context.artifact
    remote_filename = context.remote_filename

    provider = provider_builder(printer)
    if not provider.capabilities.can_upload or not provider.capabilities.can_start:
        raise ProviderError(
            "operation_not_supported_for_provider",
            code="operation_not_supported_for_provider",
        )
    last_run = await require_ready_to_send(provider, starting=True)

    receipt = await transfer_artifact(
        get_backend(),
        provider,
        artifact,
        remote_filename,
        start_print=True,
        printer_id=printer.id,
        mark_outcome_unknown=True,
        plate_index=context.plate_index,
        subtask_id=context.subtask_id,
        feeds=context.feeds,
        attempt=attempt if context.leased or context.authority is not None else None,
        authority=context.authority,
        managed_start=context.stock_start,
        last_run=last_run,
    )

    try:
        await asyncio.to_thread(_mark_dispatch_started, attempt, receipt)
    except Exception as exc:
        logger.error(
            "fleet start not recorded job=%s error=%s",
            attempt.job_id,
            type(exc).__name__,
        )
        raise DispatchOutcomeUnknownError() from exc


async def drain_dispatch_queue(
    provider_builder: ProviderBuilder, *, budget_seconds: float
) -> int:
    """Dispatch eligible queued fleet jobs until none is eligible or time runs out.

    A pass asks each printer once. Those that refused in an earlier pass without
    time for the whole queue come after everyone else, the longest unasked
    first, so silent printers cannot keep the others from their turn.
    """
    deadline = time.monotonic() + budget_seconds
    waiting = scheduler_status.waiting
    asked_before = deque(waiting)
    dispatched = 0
    while time.monotonic() < deadline:
        scheduler_status.last_tick_at = utcnow()
        try:
            job_id = await dispatch_next(
                provider_builder, deadline=deadline, refused=waiting
            )
            scheduler_status.last_error = None
        except Exception as exc:  # noqa: BLE001 - one bad claim ends the slice
            logger.exception("fleet dispatch slice failed")
            scheduler_status.last_error = exc.__class__.__name__
            break
        if job_id is None:
            if time.monotonic() >= deadline:
                break
            if not asked_before:
                waiting.clear()
                break
            del waiting[asked_before.popleft()]
            continue
        dispatched += 1
        scheduler_status.last_dispatch_at = utcnow()
    return dispatched
