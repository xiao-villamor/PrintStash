from __future__ import annotations

from itertools import batched
from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from printstash_core.printers.bambu_start_options import START_OPTION_UNSUPPORTED
from sqlalchemy import and_
from sqlmodel import Session, col, select

from app.core.security import (
    McpPrinterOperation,
    allow_mcp_printer_operation,
    get_token_payload,
    is_library_credential,
    require_user,
)
from app.db.models import (
    CollectionRole,
    DispatchResolution,
    File,
    Model,
    Printer,
    PrinterRole,
    PrintJob,
    PrintJobFeedAssignment,
    PrintJobState,
    RoutingStrategy,
    User,
)
from app.db.session import get_session
from app.db.stored_ids import stored_id
from app.modules.analytics.failed_destination import (
    FailedDestination,
    read_failed_destination,
)
from app.modules.analytics.queue_advice import QueueAdvice, read_queue_advice
from app.modules.identity import printer_rbac, rbac
from app.modules.library import design_versions
from app.modules.printing import (
    batch_preview,
    feed_assignments,
    fleet,
    fleet_overview,
    fleet_summary,
    job_names,
    job_outcomes,
    job_progress,
    maintenance,
    materials,
    observations,
    plate_reading,
    print_notices,
    print_options,
    print_spools,
    queue_context,
    queue_page,
    sent_files,
    spool_levels,
    spool_reservations,
    start_schedule,
)
from app.modules.printing.dispatch_wake import wake_dispatch
from app.modules.printing.printer_jobs import reproducibility_payload
from app.schemas.batch_preview import BatchPreviewRead, BatchPreviewRequest
from app.schemas.feed_assignments import FeedAssignmentRead
from app.schemas.fleet import (
    ActiveJobResolution,
    BatchConflict,
    BatchCreate,
    DispatchOutcomeResolution,
    FleetOverviewRead,
    FleetSpoolLevels,
    FleetSummary,
    MaintenanceLogCreate,
    MaintenanceLogRead,
    MaintenanceLogUpdate,
    MaintenanceWindowCreate,
    MaintenanceWindowRead,
    MaintenanceWindowUpdate,
    OperatorDecision,
    PrintBatchRead,
    PrinterRoutingRead,
    PrinterRoutingUpdate,
    QueueJobCreate,
    QueueJobUpdate,
)
from app.schemas.materials import CompatibilityRead, CompatibilityRequest
from app.schemas.print_alerts import AlertInstant, PrintAlertPage
from app.schemas.print_options import PrintCostBasis, PrintOptionsRead
from app.schemas.print_reviews import PrintReviewFields
from app.schemas.print_spools import PrintJobSpoolsRead
from app.schemas.print_start import CheapestStartRead, StartInstant
from app.schemas.printers import PrintJobRead

router = APIRouter(prefix="/fleet", tags=["fleet"])


def _stock_held_jobs(session: Session, rows: list[PrintJob]) -> set[int]:
    bound_ids = [
        row.id
        for row in rows
        if row.id is not None
        and row.state == PrintJobState.QUEUED
        and row.spool_selection_target is not None
    ]
    return {
        job_id
        for ids in batched(bound_ids, 500, strict=False)
        for job_id in session.exec(
            select(col(PrintJob.id)).where(
                col(PrintJob.id).in_(ids),
                col(PrintJob.id).in_(spool_reservations.held_jobs()),
            )
        )
        if job_id is not None
    }


def _print_job_read(session: Session, job: PrintJob, reader: User) -> PrintJobRead:
    return _job_item(
        job,
        job_progress.shown_progress(session, [job])[stored_id(job)],
        job_names.job_files(session, reader, [job]).get(job.file_id),
        feed_assignments.selections_for_jobs(session, {stored_id(job)}).get(
            stored_id(job), []
        )
        if job.plate_index is not None
        else [],
        is_print=bool(sent_files.prints_among(session, {stored_id(job)})),
        stock_held=job.id in _stock_held_jobs(session, [job]),
        review=job_outcomes.reviews_with_release(session, reader, [job]).get(
            stored_id(job)
        ),
        context=queue_context.for_jobs(session, reader, [job])[stored_id(job)],
    )


def _job_item(
    job: PrintJob,
    progress: float,
    file: job_names.JobFile | None,
    selections: list[PrintJobFeedAssignment] | None = None,
    *,
    is_print: bool,
    context: queue_context.QueueContextFields,
    stock_held: bool = False,
    review: PrintReviewFields | None = None,
) -> PrintJobRead:
    return PrintJobRead(
        **job_names.shown_names(job, file),
        **context,
        progress=progress,
        is_print=is_print,
        elapsed_known=job.elapsed_known,
        stock_held=stock_held,
        review=review["review"] if review is not None else None,
        can_review=review is not None and review["can_review"],
        feed_assignment=[
            FeedAssignmentRead(**row.model_dump()) for row in selections or []
        ],
        **job.model_dump(
            exclude={
                "progress",
                "artifact_capture_error_code",
                "artifact_capture_error_message",
            }
        ),
        **reproducibility_payload(
            job,
            file_type=file.file_type if file is not None else None,
            download_url=(
                f"/api/v1/files/{job.file_id}/download"
                if job.source != "external"
                or job.artifact_evidence.endswith("_archived")
                else None
            ),
        ),
    )


@router.get("/overview", response_model=FleetOverviewRead)
@allow_mcp_printer_operation(McpPrinterOperation.READ)
def get_fleet_overview(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> FleetOverviewRead:
    return fleet_overview.read_overview(session, current_user)


@router.get("/print-alerts")
@allow_mcp_printer_operation(McpPrinterOperation.READ)
def print_alerts(
    after: Annotated[AlertInstant, Query()],
    after_job_id: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrintAlertPage:
    return print_notices.alerts_since(session, current_user, after, after_job_id, limit)


@router.get("/spool-levels", response_model=FleetSpoolLevels)
@allow_mcp_printer_operation(McpPrinterOperation.READ)
async def get_fleet_spool_levels(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> FleetSpoolLevels:
    """Filament left on spools loaded in the caller's printers, from Spoolman."""
    printer_ids = printer_rbac.accessible_printer_ids(session, current_user)
    return await spool_levels.read_levels(session, printer_ids)


@router.get("/summary", response_model=FleetSummary)
@allow_mcp_printer_operation(McpPrinterOperation.READ)
def get_fleet_summary(
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> FleetSummary:
    printer_ids = printer_rbac.accessible_printer_ids(session, current_user)
    return FleetSummary.model_validate(
        fleet_summary.fleet_summary(
            session,
            printer_ids,
            snapshots=observations.snapshots(session, printer_ids),
            include_unassigned_queue=current_user.is_superuser,
            reader=current_user,
        )
    )


@router.get(
    "/models/{model_id}/print-options",
    summary="Rank tested G-code revisions by estimated run cost",
)
@allow_mcp_printer_operation(McpPrinterOperation.READ)
def get_print_options(
    request: Request,
    model_id: int,
    printer_id: int = Query(gt=0),
    cost_basis: PrintCostBasis = Query(default="material"),
    limit: int = Query(default=5, ge=1, le=50),
    plate_index: int | None = Query(default=None, ge=1),
    design_version_id: int | None = Query(
        default=None,
        ge=1,
        description="Design Version to print; defaults to the active one",
    ),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrintOptionsRead:
    model = session.get(Model, model_id)
    if model is None or model.deleted_at is not None:
        raise HTTPException(status_code=404, detail="model_not_found")
    rbac.require_model_collection_role(
        session, current_user, model.collection_id, CollectionRole.EDIT
    )
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.PRINT
    )
    printer = session.get(Printer, printer_id)
    if printer is None or printer.deleted_at is not None:
        raise HTTPException(status_code=404, detail="printer_not_found")
    if design_version_id is not None:
        design_versions.version_of(session, model_id, design_version_id)
    return print_options.print_options(
        session,
        model_id,
        printer,
        design_version_id=design_version_id or model.active_design_version_id,
        capabilities=request.app.state.printer_provider_registry.capabilities,
        cost_basis=cost_basis,
        limit=limit,
        plate_index=plate_index,
    )


def _require_editable_file(session: Session, user: User, file_id: int) -> File:
    artifact = session.get(File, file_id)
    model = session.get(Model, artifact.model_id) if artifact is not None else None
    if (
        artifact is None
        or artifact.deleted_at is not None
        or model is None
        or model.deleted_at is not None
    ):
        raise HTTPException(status_code=404, detail="file_not_found")
    rbac.require_model_collection_role(
        session, user, model.collection_id, CollectionRole.EDIT
    )
    return artifact


@router.get(
    "/queue-advice",
    summary="Read history and confirmed duration advice for a queue choice",
)
def queue_advice(
    file_id: Annotated[int, Query(gt=0)],
    printer_id: Annotated[int, Query(gt=0)],
    plate_index: Annotated[int | None, Query(ge=0)] = None,
    spool_filament_id: Annotated[int | None, Query(gt=0)] = None,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> QueueAdvice:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.PRINT
    )
    artifact = _require_editable_file(session, current_user, file_id)
    return read_queue_advice(
        session, artifact, printer_id, plate_index, spool_filament_id
    )


@router.get(
    "/failed-destination",
    summary="Read the printer where the last attempt at a file failed",
)
def failed_destination(
    file_id: Annotated[int, Query(gt=0)],
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> FailedDestination | None:
    _require_editable_file(session, current_user, file_id)
    return read_failed_destination(
        session,
        file_id,
        printer_rbac.accessible_printer_ids(session, current_user),
    )


@router.get(
    "/cheapest-start",
    summary="Preview the cheapest electricity start for a queue choice",
)
def get_cheapest_start(
    request: Request,
    file_id: Annotated[int, Query(gt=0)],
    latest_start_at: Annotated[StartInstant, Query()],
    strategy: Annotated[RoutingStrategy, Query()] = RoutingStrategy.MANUAL,
    printer_id: Annotated[int | None, Query(gt=0)] = None,
    target_group: Annotated[str | None, Query(max_length=128)] = None,
    plate_index: Annotated[int | None, Query(ge=0)] = None,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> CheapestStartRead:
    if printer_id is not None:
        printer_rbac.require_printer_role(
            session, current_user, printer_id, PrinterRole.PRINT
        )
    elif not current_user.is_superuser:
        raise HTTPException(status_code=403, detail="printer_permission_denied")
    if strategy != RoutingStrategy.MANUAL and not current_user.is_superuser:
        raise HTTPException(status_code=403, detail="printer_permission_denied")
    _require_editable_file(session, current_user, file_id)
    return start_schedule.preview(
        session,
        start_schedule.StartTarget(
            file_id, plate_index, strategy, printer_id, target_group
        ),
        latest_start_at,
        capabilities=request.app.state.printer_provider_registry.capabilities,
    )


@router.get("/queue", response_model=list[PrintJobRead])
@allow_mcp_printer_operation(McpPrinterOperation.READ)
def get_queue(
    history_limit: int = Query(default=20, ge=0, le=100),
    history_offset: int = Query(default=0, ge=0),
    focus_job_id: int | None = Query(default=None, gt=0, le=2**31 - 1),
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[PrintJobRead]:
    if focus_job_id is not None:
        job = fleet_overview.focused_job(
            session,
            current_user,
            focus_job_id,
            stock_hold=and_(
                col(PrintJob.state) == PrintJobState.QUEUED,
                col(PrintJob.spool_selection_target).is_not(None),
                col(PrintJob.id).in_(spool_reservations.held_jobs()),
            ),
        )
        return [] if job is None else [_print_job_read(session, job, current_user)]
    visible_ids = printer_rbac.accessible_printer_ids(session, current_user)
    rows = queue_page.list_queue_page(
        session,
        history_limit=history_limit,
        history_offset=history_offset,
        visible_printer_ids=visible_ids,
        include_unassigned_queue=current_user.is_superuser,
    )
    files = job_names.job_files(session, current_user, rows)
    assignments = feed_assignments.selections_for_jobs(
        session, {stored_id(job) for job in rows if job.plate_index is not None}
    )
    held = _stock_held_jobs(session, rows)
    progress = job_progress.shown_progress(session, rows)
    printed = sent_files.prints_among(session, progress.keys())
    reviews = job_outcomes.reviews_with_release(session, current_user, rows)
    contexts = queue_context.for_jobs(session, current_user, rows)
    return [
        _job_item(
            job,
            progress[stored_id(job)],
            files.get(job.file_id),
            assignments.get(stored_id(job)),
            is_print=stored_id(job) in printed,
            context=contexts[stored_id(job)],
            stock_held=job.id in held,
            review=reviews.get(stored_id(job)),
        )
        for job in rows
    ]


@router.post(
    "/queue",
    response_model=PrintJobRead,
    status_code=status.HTTP_201_CREATED,
)
@allow_mcp_printer_operation(McpPrinterOperation.QUEUE)
async def create_queue_job(
    request: Request,
    payload: QueueJobCreate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
    request_id: Annotated[UUID | None, Header(alias="Idempotency-Key")] = None,
    authorization: dict | None = Depends(get_token_payload),
) -> PrintJobRead:
    if not current_user.is_superuser:
        if payload.strategy != RoutingStrategy.MANUAL or payload.printer_id is None:
            raise HTTPException(status_code=403, detail="printer_permission_denied")
        printer_rbac.require_printer_role(
            session, current_user, payload.printer_id, PrinterRole.PRINT
        )
    elif payload.printer_id is not None:
        printer_rbac.require_printer_role(
            session, current_user, payload.printer_id, PrinterRole.PRINT
        )
    artifact = session.get(File, payload.file_id)
    if artifact is not None:
        model = session.get(Model, artifact.model_id)
        if model is not None:
            rbac.require_model_collection_role(
                session, current_user, model.collection_id, CollectionRole.EDIT
            )
    if payload.spool_selection_target is not None and is_library_credential(
        authorization
    ):
        payload = payload.model_copy(update={"spool_selection_target": None})
    try:
        job = fleet.queue_replay(session, payload, current_user, request_id)
        if job is None:
            stock = await fleet.observe_admission(
                session,
                current_user,
                file_id=payload.file_id,
                plate_index=payload.plate_index,
                plan=payload.requested_plan(),
                selection_target=payload.spool_selection_target,
            )
            plate = (
                await plate_reading.read_plate(
                    session, file_id=payload.file_id, plate_index=payload.plate_index
                )
                if stock is None
                else None
            )
            job = fleet.enqueue_job(
                session,
                payload,
                current_user,
                request_id=request_id,
                stock=stock,
                capabilities=request.app.state.printer_provider_registry.capabilities,
                plate=plate,
            )
    except fleet.FleetError as exc:
        raise _queue_error(exc) from exc
    if request_id is not None:
        assert job.id is not None
        _require_queue_job_role(session, current_user, job.id, PrinterRole.PRINT)
    wake_dispatch()
    return _print_job_read(session, job, current_user)


@router.post("/compatibility", response_model=CompatibilityRead)
def check_compatibility(
    payload: CompatibilityRequest,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> CompatibilityRead:
    artifact = session.get(File, payload.file_id)
    if artifact is None or artifact.deleted_at is not None:
        raise HTTPException(status_code=404, detail="file_not_found")
    model = session.get(Model, artifact.model_id)
    if model is None or model.deleted_at is not None:
        raise HTTPException(status_code=404, detail="file_not_found")
    rbac.require_model_collection_role(
        session, current_user, model.collection_id, CollectionRole.EDIT
    )
    for printer_id in set(payload.printer_ids):
        printer_rbac.require_printer_role(
            session, current_user, printer_id, PrinterRole.VIEW
        )
    try:
        return materials.compatibility_report(
            session, payload.file_id, payload.printer_ids, payload.plate_index
        )
    except materials.MaterialStateError as exc:
        raise HTTPException(status_code=404, detail=exc.code) from exc


def _authorize_batch(
    session: Session, current_user: User, payload: BatchCreate | BatchPreviewRequest
) -> None:
    if not current_user.is_superuser:
        if payload.strategy != RoutingStrategy.MANUAL or payload.printer_id is None:
            raise HTTPException(status_code=403, detail="printer_permission_denied")
        printer_rbac.require_printer_role(
            session, current_user, payload.printer_id, PrinterRole.PRINT
        )
    elif payload.printer_id is not None:
        printer_rbac.require_printer_role(
            session, current_user, payload.printer_id, PrinterRole.PRINT
        )
    artifact = session.get(File, payload.file_id)
    if artifact is not None:
        model = session.get(Model, artifact.model_id)
        if model is not None:
            rbac.require_model_collection_role(
                session, current_user, model.collection_id, CollectionRole.EDIT
            )


def _batch_error(exc: fleet.FleetError) -> HTTPException:
    status_code = 404 if exc.code in {"file_not_found", "printer_not_found"} else 400
    if exc.code.startswith("feed_") or exc.code in {
        "material_mismatch_confirmation_required",
        "enqueue_request_conflict",
        START_OPTION_UNSUPPORTED,
    }:
        status_code = 409
    return HTTPException(status_code=status_code, detail=exc.code)


@router.post(
    "/batches/preview",
    response_model=BatchPreviewRead,
    summary="Preview a batch's start, print time and printer without queueing it",
    responses={409: {"model": BatchConflict}},
)
@allow_mcp_printer_operation(McpPrinterOperation.READ)
async def preview_batch(
    request: Request,
    payload: BatchPreviewRequest,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> BatchPreviewRead:
    _authorize_batch(session, current_user, payload)
    plate = await plate_reading.read_plate(
        session, file_id=payload.file_id, plate_index=payload.plate_index
    )
    try:
        return batch_preview.preview_batch(
            session,
            payload,
            current_user,
            capabilities=request.app.state.printer_provider_registry.capabilities,
            plate=plate,
        )
    except fleet.FleetError as exc:
        raise _batch_error(exc) from exc


@router.post(
    "/batches",
    response_model=PrintBatchRead,
    status_code=status.HTTP_201_CREATED,
    responses={409: {"model": BatchConflict}},
)
@allow_mcp_printer_operation(McpPrinterOperation.QUEUE)
async def create_batch(
    request: Request,
    payload: BatchCreate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
    request_id: Annotated[UUID | None, Header(alias="Idempotency-Key")] = None,
    authorization: dict | None = Depends(get_token_payload),
) -> PrintBatchRead:
    if payload.spool_selection_target is not None and is_library_credential(
        authorization
    ):
        raise HTTPException(status_code=403, detail="mcp_permission_denied")
    _authorize_batch(session, current_user, payload)
    try:
        created = fleet.batch_replay(session, payload, current_user, request_id)
        if created is None:
            stock = await fleet.observe_admission(
                session,
                current_user,
                file_id=payload.file_id,
                plate_index=payload.plate_index,
                plan=print_spools.plan_from_legacy(
                    payload.spool_id, payload.spool_name, payload.spool_filament_id
                ),
                selection_target=payload.spool_selection_target,
            )
            plate = (
                await plate_reading.read_plate(
                    session, file_id=payload.file_id, plate_index=payload.plate_index
                )
                if stock is None
                else None
            )
            created = fleet.create_batch(
                session,
                payload,
                current_user,
                request_id=request_id,
                stock=stock,
                capabilities=request.app.state.printer_provider_registry.capabilities,
                plate=plate,
            )
        batch, jobs = created
    except fleet.FleetError as exc:
        raise _batch_error(exc) from exc
    if request_id is not None:
        for job in jobs:
            assert job.id is not None
            _require_queue_job_role(session, current_user, job.id, PrinterRole.PRINT)
    wake_dispatch()
    assignments = feed_assignments.selections_for_jobs(
        session, {stored_id(job) for job in jobs} if payload.feed_assignment else set()
    )
    held = _stock_held_jobs(session, jobs)
    files = job_names.job_files(session, current_user, jobs)
    progress = job_progress.shown_progress(session, jobs)
    printed = sent_files.prints_among(session, progress.keys())
    contexts = queue_context.for_jobs(session, current_user, jobs)
    return PrintBatchRead(
        **batch.model_dump(),
        jobs=[
            _job_item(
                job,
                progress[stored_id(job)],
                files.get(job.file_id),
                assignments.get(stored_id(job)),
                is_print=stored_id(job) in printed,
                context=contexts[stored_id(job)],
                stock_held=job.id in held,
            )
            for job in jobs
        ],
    )


def _queue_error(exc: fleet.FleetError) -> HTTPException:
    if exc.code in {"queue_job_not_found", "file_not_found", "printer_not_found"}:
        return HTTPException(status_code=404, detail=exc.code)
    if exc.code.startswith("feed_") or exc.code in {
        "queue_job_not_editable",
        "enqueue_request_conflict",
        "queue_job_changed",
        "operator_decision_not_pending",
        "operator_release_required",
        "material_mismatch_confirmation_required",
        "printer_still_active",
        "queue_job_not_resolvable",
        "start_unanswered",
        START_OPTION_UNSUPPORTED,
    }:
        return HTTPException(status_code=409, detail=exc.code)
    return HTTPException(status_code=400, detail=exc.code)


def _require_queue_job_role(
    session: Session, current_user: User, job_id: int, minimum: PrinterRole
) -> PrintJob:
    job = session.get(PrintJob, job_id)
    if job is None or job.deleted_at is not None or job.dedupe_absorbed_at is not None:
        raise HTTPException(status_code=404, detail="queue_job_not_found")
    if job.printer_id is None:
        if current_user.is_superuser:
            return job
        raise HTTPException(status_code=404, detail="queue_job_not_found")
    printer_rbac.require_printer_role(session, current_user, job.printer_id, minimum)
    return job


def _require_outcome_role(
    session: Session, current_user: User, job_id: int
) -> PrintJob:
    """Who may record what became of a job, including one whose printer is gone.

    A deleted printer takes its grants with it, so only a superuser can still
    close a job it left open, as for a job without a printer.
    """
    job = session.get(PrintJob, job_id)
    printer = (
        session.get(Printer, job.printer_id)
        if job is not None and job.printer_id is not None
        else None
    )
    if (
        job is not None
        and job.deleted_at is None
        and job.dedupe_absorbed_at is None
        and printer is not None
        and printer.deleted_at is not None
        and current_user.is_superuser
    ):
        return job
    return _require_queue_job_role(session, current_user, job_id, PrinterRole.CONTROL)


@router.get(
    "/queue/{job_id}/spools",
    response_model=PrintJobSpoolsRead,
    summary="Read an attempt's planned and printer-reported spools",
)
@allow_mcp_printer_operation(McpPrinterOperation.READ)
def get_job_spools(
    job_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
    authorization: dict | None = Depends(get_token_payload),
) -> PrintJobSpoolsRead:
    """The previous selection a repeat of this attempt starts from."""
    job = _require_queue_job_role(session, current_user, job_id, PrinterRole.VIEW)
    spools = print_spools.spools_for_jobs(session, [job_id])
    return PrintJobSpoolsRead.of(
        spools.get(job_id, print_spools.EMPTY),
        selection_target=job.spool_selection_target
        if current_user.is_superuser and not is_library_credential(authorization)
        else None,
    )


@router.patch("/queue/{job_id}", response_model=PrintJobRead)
@allow_mcp_printer_operation(McpPrinterOperation.QUEUE)
def patch_queue_job(
    request: Request,
    job_id: int,
    payload: QueueJobUpdate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrintJobRead:
    _require_queue_job_role(session, current_user, job_id, PrinterRole.PRINT)
    if not current_user.is_superuser and payload.strategy not in {
        None,
        RoutingStrategy.MANUAL,
    }:
        raise HTTPException(status_code=403, detail="printer_permission_denied")
    if payload.printer_id is not None:
        printer_rbac.require_printer_role(
            session, current_user, payload.printer_id, PrinterRole.PRINT
        )
    try:
        job = fleet.update_queue_job(
            session,
            job_id,
            payload,
            current_user,
            capabilities=request.app.state.printer_provider_registry.capabilities,
        )
    except fleet.FleetError as exc:
        raise _queue_error(exc) from exc
    if payload.start is not None or job.spool_selection_target is not None:
        wake_dispatch()
    return _print_job_read(session, job, current_user)


@router.delete("/queue/{job_id}", response_model=PrintJobRead)
@allow_mcp_printer_operation(McpPrinterOperation.QUEUE)
def delete_queue_job(
    job_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrintJobRead:
    _require_queue_job_role(session, current_user, job_id, PrinterRole.PRINT)
    try:
        job = fleet.delete_queue_job(session, job_id, current_user)
    except fleet.FleetError as exc:
        raise _queue_error(exc) from exc
    if job.spool_selection_target is not None:
        wake_dispatch()
    return _print_job_read(session, job, current_user)


@router.post("/queue/{job_id}/resolve", response_model=PrintJobRead)
def resolve_active_job(
    job_id: int,
    payload: ActiveJobResolution,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrintJobRead:
    _require_outcome_role(session, current_user, job_id)
    try:
        job = fleet.resolve_active_job(
            session, job_id, payload.resolution, current_user
        )
    except fleet.FleetError as exc:
        raise _queue_error(exc) from exc
    if job.spool_selection_target is not None:
        wake_dispatch()
    return _print_job_read(session, job, current_user)


@router.post("/queue/{job_id}/resolve-dispatch", response_model=PrintJobRead)
def resolve_dispatch_outcome(
    job_id: int,
    payload: DispatchOutcomeResolution,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrintJobRead:
    job = _require_outcome_role(session, current_user, job_id)
    try:
        job = fleet.resolve_dispatch(
            session, job, DispatchResolution(payload.resolution), current_user
        )
    except fleet.FleetError as exc:
        raise _queue_error(exc) from exc
    wake_dispatch()
    return _print_job_read(session, job, current_user)


@router.post("/queue/{job_id}/retry", response_model=PrintJobRead)
@allow_mcp_printer_operation(McpPrinterOperation.QUEUE)
async def retry_queue_job(
    request: Request,
    job_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrintJobRead:
    _require_queue_job_role(session, current_user, job_id, PrinterRole.PRINT)
    try:
        job = fleet.retry_queue_job(
            session,
            job_id,
            current_user,
            capabilities=request.app.state.printer_provider_registry.capabilities,
        )
    except fleet.FleetError as exc:
        raise _queue_error(exc) from exc
    wake_dispatch()
    return _print_job_read(session, job, current_user)


@router.post("/queue/{job_id}/operator-decision", response_model=PrintJobRead)
async def decide_operator_release(
    job_id: int,
    payload: OperatorDecision,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrintJobRead:
    _require_queue_job_role(session, current_user, job_id, PrinterRole.PRINT)
    try:
        job = fleet.operator_decision(session, job_id, payload.action, current_user)
    except fleet.FleetError as exc:
        raise _queue_error(exc) from exc
    if payload.action == "release":
        wake_dispatch()
    return _print_job_read(session, job, current_user)


@router.patch(
    "/printers/{printer_id}/routing",
    response_model=PrinterRoutingRead,
)
def patch_printer_routing(
    request: Request,
    printer_id: int,
    payload: PrinterRoutingUpdate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> PrinterRoutingRead:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.ADMIN
    )
    try:
        printer = fleet.update_routing(
            session,
            printer_id,
            payload,
            current_user,
            capabilities=request.app.state.printer_provider_registry.capabilities,
        )
    except fleet.FleetError as exc:
        status_code = 409 if exc.code == "default_printer_conflict" else 404
        raise HTTPException(status_code=status_code, detail=exc.code) from exc
    return PrinterRoutingRead(
        printer_id=stored_id(printer),
        is_default=printer.is_default,
        drain_mode=printer.drain_mode,
        drain_reason=printer.drain_reason,
        drain_updated_at=printer.drain_updated_at,
    )


@router.get(
    "/printers/{printer_id}/maintenance-windows",
    response_model=list[MaintenanceWindowRead],
)
def get_maintenance_windows(
    printer_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[MaintenanceWindowRead]:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.VIEW
    )
    try:
        rows = maintenance.list_maintenance_windows(session, printer_id)
    except fleet.FleetError as exc:
        raise HTTPException(status_code=404, detail=exc.code) from exc
    return [MaintenanceWindowRead(**row.model_dump()) for row in rows]


@router.post(
    "/printers/{printer_id}/maintenance-windows",
    response_model=MaintenanceWindowRead,
    status_code=status.HTTP_201_CREATED,
)
def post_maintenance_window(
    printer_id: int,
    payload: MaintenanceWindowCreate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> MaintenanceWindowRead:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.ADMIN
    )
    try:
        row = maintenance.create_maintenance_window(
            session, printer_id, payload, current_user
        )
    except fleet.FleetError as exc:
        raise HTTPException(status_code=404, detail=exc.code) from exc
    return MaintenanceWindowRead(**row.model_dump())


@router.patch(
    "/printers/{printer_id}/maintenance-windows/{window_id}",
    response_model=MaintenanceWindowRead,
)
def patch_maintenance_window(
    printer_id: int,
    window_id: int,
    payload: MaintenanceWindowUpdate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> MaintenanceWindowRead:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.ADMIN
    )
    try:
        row = maintenance.update_maintenance_window(
            session, printer_id, window_id, payload, current_user
        )
    except fleet.FleetError as exc:
        raise HTTPException(status_code=404, detail=exc.code) from exc
    return MaintenanceWindowRead(**row.model_dump())


@router.delete(
    "/printers/{printer_id}/maintenance-windows/{window_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def remove_maintenance_window(
    printer_id: int,
    window_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> Response:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.ADMIN
    )
    try:
        maintenance.delete_maintenance_window(
            session, printer_id, window_id, current_user
        )
    except fleet.FleetError as exc:
        raise HTTPException(status_code=404, detail=exc.code) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/printers/{printer_id}/maintenance-log",
    response_model=list[MaintenanceLogRead],
)
def get_maintenance_log(
    printer_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[MaintenanceLogRead]:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.VIEW
    )
    try:
        rows = maintenance.list_maintenance_log(session, printer_id)
    except fleet.FleetError as exc:
        raise HTTPException(status_code=404, detail=exc.code) from exc
    return [MaintenanceLogRead(**row.model_dump()) for row in rows]


@router.post(
    "/printers/{printer_id}/maintenance-log",
    response_model=MaintenanceLogRead,
    status_code=status.HTTP_201_CREATED,
)
def post_maintenance_log(
    printer_id: int,
    payload: MaintenanceLogCreate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> MaintenanceLogRead:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.ADMIN
    )
    try:
        row = maintenance.create_maintenance_log(
            session, printer_id, payload, current_user
        )
    except fleet.FleetError as exc:
        raise HTTPException(status_code=404, detail=exc.code) from exc
    return MaintenanceLogRead(**row.model_dump())


@router.patch(
    "/printers/{printer_id}/maintenance-log/{log_id}",
    response_model=MaintenanceLogRead,
)
def patch_maintenance_log(
    printer_id: int,
    log_id: int,
    payload: MaintenanceLogUpdate,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> MaintenanceLogRead:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.ADMIN
    )
    try:
        row = maintenance.update_maintenance_log(
            session, printer_id, log_id, payload, current_user
        )
    except fleet.FleetError as exc:
        raise HTTPException(status_code=404, detail=exc.code) from exc
    return MaintenanceLogRead(**row.model_dump())


@router.delete(
    "/printers/{printer_id}/maintenance-log/{log_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def remove_maintenance_log(
    printer_id: int,
    log_id: int,
    current_user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> Response:
    printer_rbac.require_printer_role(
        session, current_user, printer_id, PrinterRole.ADMIN
    )
    try:
        maintenance.delete_maintenance_log(session, printer_id, log_id, current_user)
    except fleet.FleetError as exc:
        raise HTTPException(status_code=404, detail=exc.code) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
