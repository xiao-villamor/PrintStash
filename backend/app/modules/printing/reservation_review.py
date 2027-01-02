"""Administrative reservation reads and conditional operator commands."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime, timedelta
from itertools import batched
from typing import Literal

from sqlmodel import Session, col, select

from app.core.conditional_edits import parse_if_match
from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    CollectionRole,
    FeedHoldReason,
    File,
    FilePlate,
    FileType,
    LocalSpool,
    MaterialSource,
    Model,
    Printer,
    PrinterDispatchLease,
    PrinterRole,
    PrintJob,
    PrintJobFeedAssignment,
    PrintJobState,
    RoutingStrategy,
    SpoolReservationPlan,
    SystemConfig,
    User,
)
from app.db.models.spool_consumption import SpoolConsumptionResolution
from app.db.models.types import DISPATCH_OUTCOME_UNKNOWN
from app.db.scopes import live
from app.db.transactions import begin_write, read_snapshot, rollback_on_failure
from app.modules.identity import printer_rbac, rbac
from app.modules.media.sliced_gcode import is_container
from app.modules.printing import (
    feed_assignments,
    fleet,
    materials,
    print_spools,
    production_attempts,
    queue_page,
    spool_consumption_admin,
    spoolman_editing,
)
from app.modules.printing import spool_reservations as stock
from app.modules.printing.printer_provider import (
    CapabilityLookup,
    capabilities_for_provider,
)
from app.modules.printing.spool_inventory import source as inventory_source
from app.modules.printing.spool_inventory import tool_usage
from app.modules.printing.spool_reservations import StockReason
from app.schemas.editing import EditingBase, EditPrecondition
from app.schemas.feed_assignments import FeedSelection
from app.schemas.print_spools import PlannedSpoolRead
from app.schemas.spool_reservations import (
    AccountingItem,
    AccountingRoll,
    AttemptAccountingDecision,
    AttemptAccountingReceipt,
    DeductRoll,
    HeldPlanDecision,
    HeldPlanReceipt,
    ManualLoadingRead,
    MarginRead,
    MeasuredTools,
    ObservationRead,
    ObservationState,
    PreservedPlanRole,
    QueueIdentity,
    QueuePlanRequirements,
    QueueReview,
    QueueRow,
    QueueShortage,
    ReleaseBlocker,
    ReplacementRead,
    RequiredPlanMaterial,
    ReselectHeldPlan,
    ReservationAssessment,
    ReservationPreview,
    ReservationPreviewRequest,
    ReservationReason,
    ReservationState,
    RollRead,
    SaveMargin,
    StockRead,
)

MARGIN_AGGREGATE = "spool-reservation-margin"


def _job_aggregate(job_id: int) -> str:
    return f"spool-reservation-job-{job_id}"


def _attempt_aggregate(attempt_id: int) -> str:
    return f"spool-reservation-attempt-{attempt_id}"


def _tag(aggregate: str, epoch: str, version: int) -> str:
    return f'"{aggregate}-e{epoch}-v{version}"'


def _required_base(aggregate: str, precondition: EditPrecondition) -> EditingBase:
    base = parse_if_match(aggregate, precondition)
    if base is None:
        raise OperationError(
            "edit_precondition_required", kind=ErrorKind.PRECONDITION_REQUIRED
        )
    return base


def _check_base(base: EditingBase, epoch: str, version: int) -> None:
    if base.edit_epoch != epoch or base.edit_version != version:
        raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)


def _require_admin(
    session: Session, actor: stock.StockActor, *, lock: bool = False
) -> User:
    spool_consumption_admin.require_current_admin(
        session, actor.user_id, actor.auth_version, lock=lock
    )
    user = session.get(User, actor.user_id, populate_existing=True)
    assert user is not None
    return user


def _file_for_print(
    session: Session, user: User, file_id: int, role: CollectionRole
) -> File:
    result = session.exec(
        select(File, col(Model.collection_id))
        .join(Model, col(File.model_id) == col(Model.id))
        .where(col(File.id) == file_id, live(File), live(Model))
    ).one_or_none()
    if result is None:
        raise OperationError("file_not_found", kind=ErrorKind.NOT_FOUND)
    file, collection_id = result
    rbac.require_model_collection_role(session, user, collection_id, role)
    return file


def _draft_plate(session: Session, file: File, plate_index: int | None) -> int | None:
    if not is_container(file):
        if plate_index is not None:
            raise OperationError("plate_not_supported")
        return None
    indexes = session.exec(
        select(col(FilePlate.number)).where(col(FilePlate.file_id) == file.id)
    ).all()
    if plate_index is None:
        if len(indexes) != 1:
            raise OperationError("plate_selection_required")
        return indexes[0]
    if indexes and plate_index not in indexes:
        raise OperationError("embedded_gcode_not_found")
    # A missing published estimate can be reviewed without opening the Artifact.
    return plate_index


def _preview_candidate(
    session: Session,
    actor: stock.StockActor,
    draft: ReservationPreviewRequest,
    capabilities: CapabilityLookup = capabilities_for_provider,
) -> tuple[File, int | None, Printer | None, ReservationReason | None]:
    user = _require_admin(session, actor)
    file = _file_for_print(session, user, draft.file_id, CollectionRole.EDIT)
    if file.file_type != FileType.GCODE:
        raise OperationError("file_not_gcode")
    plate = _draft_plate(session, file, draft.plate_index)
    if draft.printer_id is not None:
        printer_rbac.require_printer_role(
            session, user, draft.printer_id, PrinterRole.PRINT
        )
    snapshot = fleet.build_routing_snapshot(session, {draft.file_id})
    try:
        printer, _ = fleet.choose_printer(
            session,
            draft.strategy,
            draft.printer_id,
            snapshot=snapshot,
            capabilities=capabilities,
            file_id=draft.file_id,
            plate_index=plate,
            target_group=draft.target_group,
            compatibility_policy=draft.compatibility_policy,
            # Preview only forecasts filament. Physical compatibility is
            # reviewed separately and checked again at admission and start.
            check_manual_compatibility=False,
        )
    except fleet.FleetError as exc:
        kind = (
            ErrorKind.NOT_FOUND
            if exc.code == "printer_not_found"
            else ErrorKind.CONFLICT
        )
        raise OperationError(exc.code, kind=kind) from exc
    if printer is not None:
        assert printer.id is not None
        printer_rbac.require_printer_role(session, user, printer.id, PrinterRole.PRINT)
    try:
        feed_assignments.validate(
            session,
            printer,
            draft.file_id,
            plate,
            draft.feed_assignment,
            draft.strategy,
        )
    except OperationError as exc:
        if exc.kind != ErrorKind.CONFLICT:
            raise
        return file, plate, printer, ReservationReason.FEED_CHANGED
    return file, plate, printer, None


def _observed(
    observation: stock.StockObservation | None, state: ObservationState
) -> ObservationRead:
    if observation is None or not observation.available:
        return ObservationRead(
            state=state if observation is None else ObservationState.UNAVAILABLE,
            observed_at=None,
            fresh_until=None,
        )
    assert observation.observed_at is not None and observation.fresh_until is not None
    if ensure_utc(observation.fresh_until) < ensure_utc(utcnow()):
        return ObservationRead(
            state=ObservationState.UNAVAILABLE, observed_at=None, fresh_until=None
        )
    return ObservationRead(
        state=ObservationState.FRESH,
        observed_at=ensure_utc(observation.observed_at),
        fresh_until=ensure_utc(observation.fresh_until),
    )


async def _observe(
    session: Session, actor: stock.StockActor, target: str
) -> stock.StockObservation:
    # Observe uses its own short transactions on either side of the provider call.
    session.rollback()
    return await stock.observe(actor, target)


_REASONS = {
    StockReason.SHORTAGE: ReservationReason.INSUFFICIENT_STOCK,
    StockReason.UNAVAILABLE: ReservationReason.INVENTORY_UNAVAILABLE,
    StockReason.OBSERVATION_STALE: ReservationReason.INVENTORY_UNAVAILABLE,
    StockReason.SELECTION_CHANGED: ReservationReason.SELECTION_CHANGED,
    StockReason.DEMAND_UNKNOWN: ReservationReason.DEMAND_UNVERIFIED,
    StockReason.ACCOUNTING_PENDING: ReservationReason.ACCOUNTING_PENDING,
    StockReason.REVIEW_REQUIRED: ReservationReason.OPERATOR_REVIEW,
}


def _stock_read(
    balance: stock.StockBalance,
    observation: stock.StockObservation | None,
) -> StockRead:
    roll = (
        observation.spools.get(balance.spool_id)
        if observation is not None
        and balance.observed_g is not None
        and observation.selection_target == balance.selection_target
        else None
    )
    return StockRead(
        spool_id=balance.spool_id,
        filament_id=roll.filament_id if roll else None,
        name=roll.name if roll else None,
        material=roll.material if roll else None,
        color_hex=roll.color_hex if roll else None,
        location=roll.location if roll else None,
        observed_g=balance.observed_g if observation is not None else None,
        pending_g=balance.reserved_g,
        margin_g=balance.margin_g,
        free_g=balance.free_g if observation is not None else None,
    )


def _assessment(
    decision: stock.StockDecision,
    observation: stock.StockObservation | None,
    plan: Sequence[print_spools.PlannedSpool],
    printer_id: int | None,
    slot_by_tool: dict[int, str],
) -> ReservationAssessment:
    tools_by_spool: dict[int, list[int]] = defaultdict(list)
    for entry in plan:
        if entry.tool_index is not None:
            tools_by_spool[entry.spool.spool_id].append(entry.tool_index)
    missing = {item.balance.spool_id: item.missing_g for item in decision.shortages}
    # A changed plan/observation cannot designate the current contents of a roll.
    details = (
        None
        if decision.reason
        in {StockReason.SELECTION_CHANGED, StockReason.OBSERVATION_STALE}
        else observation
    )
    rolls: list[RollRead] = []
    for balance in decision.balances:
        spool_id = balance.spool_id
        tools = sorted(tools_by_spool[spool_id])
        keys = {slot_by_tool.get(tool) for tool in tools}
        if not tools and len(slot_by_tool) == 1:
            keys.update(slot_by_tool.values())
        loading = ManualLoadingRead(
            printer_id=printer_id,
            slot_key=next(iter(keys)) if len(keys) == 1 else None,
            tool_indexes=tools,
            tool_slots={
                tool: slot_by_tool[tool] for tool in tools if tool in slot_by_tool
            },
        )
        replacements: list[ReplacementRead] = []
        for option in decision.alternatives.get(spool_id, ()):
            assert option.balance.free_g is not None
            replacements.append(
                ReplacementRead(
                    spool_id=option.spool_id,
                    spool_filament_id=option.filament_id,
                    spool_selection_target=option.selection_target,
                    name=option.name,
                    material=option.material,
                    color_hex=option.color_hex,
                    location=option.location,
                    free_g=option.balance.free_g,
                    loading=loading,
                )
            )
        rolls.append(
            RollRead(
                stock=_stock_read(balance, details),
                tool_indexes=tools,
                demand_g=decision.required_g.get(spool_id),
                shortage_g=missing.get(spool_id),
                loading=loading,
                replacements=replacements,
            )
        )
    if decision.reason is None:
        state = ReservationState.FITS
    elif decision.reason == StockReason.SHORTAGE:
        state = ReservationState.SHORTAGE
    else:
        state = ReservationState.NEEDS_REVIEW
    return ReservationAssessment(
        state=state,
        reason=_REASONS[decision.reason] if decision.reason is not None else None,
        rolls=rolls,
    )


def _without_stock(reason: ReservationReason | None) -> ReservationAssessment:
    return ReservationAssessment(
        state=ReservationState.NO_PLAN
        if reason is None
        else ReservationState.NEEDS_REVIEW,
        reason=reason,
        rolls=[],
    )


async def preview(
    session: Session,
    actor: stock.StockActor,
    draft: ReservationPreviewRequest,
    *,
    capabilities: CapabilityLookup = capabilities_for_provider,
) -> ReservationPreview:
    file, plate, printer, reason = _preview_candidate(
        session, actor, draft, capabilities
    )
    plan = draft.requested_plan()
    print_spools.check_plan(session, draft.file_id, plan, plate)
    selection_target = draft.spool_selection_target
    observation = None
    first_short_copy = None
    observation_state = ObservationState.NOT_REQUIRED
    printer_id = printer.id if printer is not None else None
    if not plan:
        assessment = _without_stock(reason)
    elif selection_target is None:
        assessment = _without_stock(reason or ReservationReason.PLAN_UNVERIFIED)
    elif reason is not None:
        assessment = _without_stock(reason)
    else:
        original_artifact = (file.sha256, plate)
        original_printer = (printer_id, printer.edit_version if printer else None)
        observation = await _observe(session, actor, selection_target)
        with read_snapshot(session):
            file, plate, printer, reason = _preview_candidate(
                session, actor, draft, capabilities
            )
            printer_id = printer.id if printer is not None else None
            if (file.sha256, plate) != original_artifact or (
                printer_id,
                printer.edit_version if printer else None,
            ) != original_printer:
                raise OperationError(
                    "reservation_draft_changed", kind=ErrorKind.PRECONDITION_FAILED
                )
            print_spools.check_plan(session, draft.file_id, plan, plate)
            candidate = stock.StockCandidate(
                draft.file_id,
                plate,
                plan,
                selection_target,
                printer_id=printer_id,
                printer_name=printer.name if printer else None,
                priority=draft.priority,
                feed_slots=stock.feed_slots(draft.feed_assignment),
            )
            if reason is not None:
                assessment = _without_stock(reason)
            else:
                if draft.mode == "send":
                    decisions = (
                        stock.evaluate(
                            session, actor, candidate, observation, direct=True
                        ),
                    )
                else:
                    decisions = stock.evaluate_batch(
                        session, actor, candidate, observation, quantity=draft.quantity
                    )
                first_short_copy = next(
                    (
                        index
                        for index, result in enumerate(decisions, 1)
                        if result.reason == StockReason.SHORTAGE
                    ),
                    None,
                )
                selected = next(
                    (result for result in decisions if not result.granted),
                    decisions[-1],
                )
                assessment = _assessment(
                    selected,
                    observation,
                    plan,
                    printer_id,
                    {
                        item.filament_index: item.slot_key
                        for item in draft.feed_assignment
                    },
                )
                if printer is None and assessment.state == ReservationState.FITS:
                    assessment.state = ReservationState.NEEDS_REVIEW
                    assessment.reason = ReservationReason.DESTINATION_UNRESOLVED
                if selected.reason == StockReason.OBSERVATION_STALE:
                    observation = None
                    observation_state = ObservationState.UNAVAILABLE
    return ReservationPreview(
        **assessment.model_dump(),
        file_id=draft.file_id,
        plate_index=plate,
        printer_id=printer_id,
        quantity=draft.quantity,
        first_short_copy=first_short_copy,
        observation=_observed(observation, observation_state),
    )


def _queue_rows(session: Session, printer_id: int | None) -> list[PrintJob]:
    statement = (
        select(PrintJob)
        .join(File, col(PrintJob.file_id) == col(File.id))
        .join(Model, col(File.model_id) == col(Model.id))
        .outerjoin(Printer, col(PrintJob.printer_id) == col(Printer.id))
        .where(
            col(PrintJob.state) == PrintJobState.QUEUED,
            live(PrintJob),
            live(File),
            live(Model),
            live(Printer),
        )
        .order_by(*queue_page.queue_order())
    )
    if printer_id is not None:
        statement = statement.where(col(PrintJob.printer_id) == printer_id)
    return list(session.exec(statement))


def _identity(job: PrintJob) -> QueueIdentity:
    assert job.id is not None
    return QueueIdentity(
        job_id=job.id,
        printer_id=job.printer_id,
        printer_name=job.printer_name if job.printer_id is not None else None,
        file_id=job.file_id,
        plate_index=job.plate_index,
    )


_JOB_EPOCH = datetime(1970, 1, 1)


def _job_version(job: PrintJob, *, held: bool) -> int:
    delta = job.updated_at.replace(tzinfo=None) - _JOB_EPOCH
    # A worker can record a stock hold without editing the Fleet row.
    return 2 * (delta // timedelta(microseconds=1)) + int(held)


def _planned_read(
    plan: Sequence[print_spools.PlannedSpool], rolls: Sequence[RollRead], *, local: bool
) -> list[PlannedSpoolRead]:
    current = {roll.stock.spool_id: roll.stock for roll in rolls}
    return [
        PlannedSpoolRead(
            tool_index=entry.tool_index,
            spool_id=entry.spool.spool_id,
            spool_filament_id=entry.spool.spool_filament_id,
            spool_name=(
                roll.name
                if (roll := current.get(entry.spool.spool_id)) is not None
                and (local or roll.filament_id is not None)
                and roll.filament_id == entry.spool.spool_filament_id
                else None
            ),
        )
        for entry in plan
    ]


def _saved_role_material(
    saved: SpoolReservationPlan | None, entry: print_spools.PlannedSpool
) -> str | None:
    if saved is None:
        return None
    identity = saved.identities.get(str(entry.spool.spool_id))
    if (
        not identity
        or len(identity) != 3
        or identity[0] != entry.spool.spool_filament_id
    ):
        return None
    material = identity[1]
    return material if isinstance(material, str) else None


def _plan_requirements(
    evidence: stock.PlateEvidence | None,
    plan: Sequence[print_spools.PlannedSpool],
    *,
    saved: SpoolReservationPlan | None,
    observation: stock.StockObservation | None,
    current_spools: frozenset[int] = frozenset(),
) -> QueuePlanRequirements:
    if evidence is None or (not evidence.tools and evidence.plain_grams is None):
        return QueuePlanRequirements(
            kind="unknown", tool_indexes=[], demand_ready=False, preserved=[]
        )
    tools = sorted(evidence.tools)
    if not evidence.is_container and len(tools) > 1:
        return QueuePlanRequirements(
            kind="unknown", tool_indexes=tools, demand_ready=False, preserved=[]
        )
    kind: Literal["whole", "per_tool"] = (
        "per_tool"
        if len(tools) > 1 or any(entry.tool_index in evidence.tools for entry in plan)
        else "whole"
    )
    demand_ready = (
        evidence.tool_grams.keys() == evidence.tools.keys()
        if evidence.is_container
        else evidence.plain_grams is not None
    )
    roles: Sequence[int | None] = [None] if kind == "whole" else tools
    requirements = {
        tool: (
            evidence.tools[tools[0] if tool is None else tool]
            if evidence.is_container
            else evidence.plain_requirement
        )
        for tool in roles
    }
    saved_by_role = {
        entry.tool_index: _saved_role_material(saved, entry)
        for entry in plan
        if entry.tool_index in requirements
    }
    # Published requirements win. A durable identity can fill only an absent
    # material requirement. Its color and numeric ID describe the old roll.
    materials = [
        RequiredPlanMaterial(tool_index=tool, material=material)
        for tool, (artifact_material, _) in requirements.items()
        if (material := artifact_material or saved_by_role.get(tool)) is not None
    ]
    preserved = []
    if saved is not None and saved.identities and observation is not None:
        for entry in plan:
            tool = entry.tool_index
            if tool not in requirements:
                continue
            spool_id = entry.spool.spool_id
            if spool_id not in current_spools:
                continue
            current = stock.verified_identities((entry,), observation).get(
                str(spool_id)
            )
            if current is None or current != saved.identities.get(str(spool_id)):
                continue
            roll = observation.spools[spool_id]
            assert roll.material is not None
            material, color = requirements[tool]
            if (material is None or material == roll.material) and (
                color is None or color == roll.color_hex
            ):
                preserved.append(
                    PreservedPlanRole(
                        tool_index=tool,
                        material=roll.material,
                        color_hex=roll.color_hex,
                    )
                )
    return QueuePlanRequirements(
        kind=kind,
        tool_indexes=tools,
        demand_ready=demand_ready,
        preserved=preserved,
        required_materials=materials,
    )


def _stock_target(edit: EditingBase, config: SystemConfig | None) -> str | None:
    return inventory_source.stock_target(edit, config)


def _visible_accounting(
    session: Session,
    actor: stock.StockActor,
    *,
    epoch: str,
    printer_id: int | None,
    job_id: int | None,
) -> list[AccountingItem]:
    pending = [
        item
        for item in stock.read_accounting(session, actor)
        if (printer_id is None or item.printer_id == printer_id)
        and (job_id is None or item.job_id == job_id)
    ]
    printer_ids = {item.printer_id for item in pending if item.printer_id is not None}
    job_ids = {item.job_id for item in pending if item.job_id is not None}
    printers = {
        row_id: name
        for ids in batched(sorted(printer_ids), 500, strict=False)
        for row_id, name in session.exec(
            select(col(Printer.id), col(Printer.name)).where(
                col(Printer.id).in_(ids), live(Printer)
            )
        )
    }
    files = {
        row_id: file_id
        for ids in batched(sorted(job_ids), 500, strict=False)
        for row_id, file_id in session.exec(
            select(col(PrintJob.id), col(File.id))
            .select_from(PrintJob)
            .join(File, col(PrintJob.file_id) == col(File.id))
            .join(Model, col(File.model_id) == col(Model.id))
            .where(col(PrintJob.id).in_(ids), live(PrintJob), live(File), live(Model))
        )
    }
    local_ids = {
        key
        for item in pending
        if inventory_source.is_local_target(item.selection_target)
        for key in item.spool_ids
    }
    local_rolls = {
        roll.id: AccountingRoll(
            name=roll.name, revision=roll.revision, remaining_g=roll.remaining_mg / 1000
        )
        for ids in batched(sorted(local_ids), 500, strict=False)
        for roll in session.exec(
            select(LocalSpool).where(
                col(LocalSpool.id).in_(ids), col(LocalSpool.archived).is_(False)
            )
        )
    }
    return [
        AccountingItem(
            production_attempt_id=item.production_attempt_id
            if inventory_source.is_local_target(item.selection_target)
            else None,
            local_rolls={
                key: local_rolls[key] for key in item.spool_ids if key in local_rolls
            },
            attempt_id=item.attempt_id,
            job_id=item.job_id,
            printer_id=item.printer_id if item.printer_id in printers else None,
            printer_name=printers.get(item.printer_id),
            file_id=files.get(item.job_id),
            plate_index=item.plate_index,
            spool_ids=list(item.spool_ids),
            receipt_id=item.receipt_id,
            can_account=item.receipt_id is None,
            etag=_tag(_attempt_aggregate(item.attempt_id), epoch, item.version),
        )
        for item in pending
    ]


def _has_stock_interest(session: Session, actor: stock.StockActor, target: str) -> bool:
    job = session.exec(
        select(col(PrintJob.id))
        .where(
            col(PrintJob.spool_selection_target) == target,
            (
                col(PrintJob.state).in_(
                    (
                        PrintJobState.QUEUED,
                        PrintJobState.UPLOADING,
                        PrintJobState.STARTED,
                        PrintJobState.PRINTING,
                        PrintJobState.PAUSED,
                    )
                )
                | (col(PrintJob.error) == DISPATCH_OUTCOME_UNKNOWN)
            ),
            live(PrintJob),
        )
        .limit(1)
    ).first()
    return job is not None or bool(stock.read_accounting(session, actor))


def _can_reselect(
    job: PrintJob,
    *,
    held: bool,
    target: str | None,
    observation: stock.StockObservation | None,
    decision: stock.StockDecision | None,
) -> bool:
    if (
        target is None
        or job.spool_selection_target is None
        or job.dispatch_claimed_at is not None
    ):
        return False
    if held or job.spool_selection_target != target:
        return True
    if decision is None or observation is None or not observation.available:
        return False
    if decision.reason in {
        StockReason.REVIEW_REQUIRED,
        StockReason.SHORTAGE,
        StockReason.SELECTION_CHANGED,
    }:
        return True
    # Allocation reports staleness and accounting separately. For a healthy
    # catalog, a selected roll with unknown weight is itself a repairable fault.
    return decision.reason == StockReason.UNAVAILABLE and any(
        (roll := observation.spools.get(balance.spool_id)) is not None
        and roll.observed_g is None
        for balance in decision.balances
    )


async def queue_review(
    session: Session,
    actor: stock.StockActor,
    *,
    job_id: int | None,
    printer_id: int | None,
    limit: int,
    offset: int,
) -> QueueReview:
    user = _require_admin(session, actor)
    if printer_id is not None:
        printer_rbac.require_printer_role(session, user, printer_id, PrinterRole.VIEW)
    edit, config = spoolman_editing.read(session)
    target = _stock_target(edit, config)
    observation = None
    # Active or terminal commitments can compete even without a visible queue.
    if target is not None and _has_stock_interest(session, actor, target):
        observation = await _observe(session, actor, target)
    with read_snapshot(session):
        user = _require_admin(session, actor)
        edit, config = spoolman_editing.read(session)
        if printer_id is not None:
            printer_rbac.require_printer_role(
                session, user, printer_id, PrinterRole.VIEW
            )
        current_target = _stock_target(edit, config)
        if observation is not None and target != current_target:
            raise OperationError(
                "spool_selection_target_changed", kind=ErrorKind.PRECONDITION_FAILED
            )
        target = current_target
        rows = _queue_rows(session, printer_id)
        accounting = _visible_accounting(
            session,
            actor,
            epoch=edit.edit_epoch,
            printer_id=printer_id,
            job_id=job_id,
        )
        focused = (
            [row for row in rows if row.id == job_id] if job_id is not None else None
        )
        if focused == [] and not accounting:
            raise OperationError("queue_job_not_found", kind=ErrorKind.NOT_FOUND)
        page = focused if focused is not None else rows[offset : offset + limit]
        bound_ids = {
            row.id
            for row in rows
            if row.id is not None and row.spool_selection_target == target
        }
        decisions, balance_rows = (
            stock.read_queue_projection(
                session,
                actor,
                observation,
                job_ids=bound_ids,
                detail_job_ids={row.id for row in page if row.id is not None},
            )
            if observation is not None
            else ({}, ())
        )
        held_ids = set(session.exec(stock.held_jobs()))
        shortlist = next(
            (
                row
                for row in rows
                if row.id is not None
                and (decision := decisions.get(row.id)) is not None
                and decision.reason == StockReason.SHORTAGE
            ),
            None,
        )
        displayed = [*page, *([shortlist] if shortlist is not None else [])]
        ids = {row.id for row in displayed if row.id is not None}
        plans = print_spools.spools_for_jobs(session, ids)
        feeds = feed_assignments.selections_for_jobs(session, ids)
        candidates = [
            stock.candidate_for_job(job, plans.get(job.id, print_spools.EMPTY).planned)
            for job in page
            if job.id is not None and job.spool_selection_target is not None
        ]
        evidence = stock.load_evidence(session, candidates)
        candidate_ids = {
            candidate.job_id for candidate in candidates if candidate.job_id is not None
        }
        saved_proofs = (
            {
                row.job_id: row
                for row in session.exec(
                    select(SpoolReservationPlan).where(
                        col(SpoolReservationPlan.job_id).in_(candidate_ids)
                    )
                )
            }
            if candidate_ids
            else {}
        )
        # A receipt can invalidate an individual roll while the age of the
        # response is still acceptable. Use the same evidence as allocation.
        current_spools = frozenset(
            roll.spool_id for roll in balance_rows if roll.observed_g is not None
        )
        observation_read = _observed(
            observation,
            ObservationState.DISABLED
            if target is None
            else ObservationState.NOT_REQUIRED,
        )

        def assess(job: PrintJob) -> ReservationAssessment:
            assert job.id is not None
            decision = decisions.get(job.id)
            plan = plans.get(job.id, print_spools.EMPTY).planned
            if decision is not None:
                assert observation is not None
                is_legacy = (
                    decision.reason == StockReason.REVIEW_REQUIRED
                    and job.id not in held_ids
                )
                status = _assessment(
                    decision,
                    None if is_legacy else observation,
                    plan,
                    job.printer_id,
                    {
                        item.filament_index: item.slot_key
                        for item in feeds.get(job.id, ())
                    },
                )
                if is_legacy:
                    status.reason = ReservationReason.PLAN_UNVERIFIED
                return status
            if job.spool_selection_target is not None:
                reason = (
                    ReservationReason.INTEGRATION_DISABLED
                    if target is None
                    else ReservationReason.SELECTION_CHANGED
                    if job.spool_selection_target != target
                    else ReservationReason.INVENTORY_UNAVAILABLE
                )
                return _without_stock(reason)
            return _without_stock(ReservationReason.PLAN_UNVERIFIED if plan else None)

        authorized = stock.eligible_requesters(
            session,
            {
                row.requested_by
                for row in page
                if row.id in held_ids and row.requested_by is not None
            },
        )
        # The overview only opens focused review. Validate one saved setup
        # from persisted observations after the existing access checks.
        release_blocker = None
        if focused:
            (job,) = focused
            assert job.id is not None
            proof = saved_proofs.get(job.id)
            if (
                job.id in held_ids
                and job.requested_by in authorized
                and job.spool_selection_target == target
                and proof is not None
                and proof.identities
            ):
                release_blocker = _saved_release_blocker(
                    session, job, feeds.get(job.id, ())
                )

        result = []
        for job in page:
            identity = _identity(job)
            status = assess(job)
            plan = plans.get(identity.job_id, print_spools.EMPTY).planned
            proof = saved_proofs.get(identity.job_id)
            saved_hold = job.id in held_ids
            held = saved_hold or (
                job.spool_selection_target is not None
                and (
                    job.spool_selection_target != target
                    or status.reason == ReservationReason.PLAN_UNVERIFIED
                )
            )
            actions: list[Literal["reselect", "release"]] = []
            if _can_reselect(
                job,
                held=saved_hold,
                target=target,
                observation=observation,
                decision=decisions.get(identity.job_id),
            ):
                actions.append("reselect")
                if (
                    saved_hold
                    and proof is not None
                    and proof.identities
                    and (
                        status.state == ReservationState.FITS
                        or status.reason == ReservationReason.OPERATOR_REVIEW
                    )
                ):
                    if job.requested_by in authorized:
                        if release_blocker is None:
                            actions.append("release")
                    else:
                        status.state = ReservationState.NEEDS_REVIEW
                        status.reason = ReservationReason.REQUESTER_ACCESS_REVOKED
            result.append(
                QueueRow(
                    **identity.model_dump(),
                    **status.model_dump(),
                    held=held,
                    actions=actions,
                    planned=_planned_read(
                        plan,
                        status.rolls,
                        local=target is not None
                        and inventory_source.is_local_target(target),
                    ),
                    plan_requirements=(
                        _plan_requirements(
                            evidence.get((job.file_id, job.plate_index)),
                            plan,
                            saved=proof,
                            current_spools=current_spools,
                            observation=(
                                observation
                                if job.spool_selection_target == target
                                and observation_read.state is ObservationState.FRESH
                                else None
                            ),
                        )
                        if job.spool_selection_target is not None
                        else None
                    ),
                    selection_target=job.spool_selection_target,
                    etag=_tag(
                        _job_aggregate(identity.job_id),
                        edit.edit_epoch,
                        _job_version(job, held=saved_hold),
                    ),
                    release_blocker=release_blocker,
                )
            )
        margin = stock.read_margin(session)
        return QueueReview(
            observation=observation_read,
            margin=MarginRead(
                margin_g=margin.grams,
                etag=_tag(MARGIN_AGGREGATE, edit.edit_epoch, margin.version),
            ),
            total_jobs=len(rows),
            held_jobs=sum(row.id in held_ids for row in rows),
            first_shortage=QueueShortage(
                **_identity(shortlist).model_dump(), rolls=assess(shortlist).rolls
            )
            if shortlist is not None
            else None,
            jobs=result,
            spools=[_stock_read(balance, observation) for balance in balance_rows],
            accounting=accounting[:limit]
            if focused is not None
            else accounting[offset : offset + limit],
            next_offset=offset + limit
            if focused is None and offset + limit < max(len(rows), len(accounting))
            else None,
        )


def save_margin(
    session: Session,
    actor: stock.StockActor,
    body: SaveMargin,
    precondition: EditPrecondition,
) -> MarginRead:
    base = _required_base(MARGIN_AGGREGATE, precondition)
    session.rollback()
    with rollback_on_failure(session):
        stock.lock_stock(session)
        _require_admin(session, actor, lock=True)
        edit, _ = spoolman_editing.read(session)
        margin = stock.read_margin(session)
        _check_base(base, edit.edit_epoch, margin.version)
        result = stock.stage_margin(
            session, actor, body.margin_g, expected_version=base.edit_version
        )
        receipt = MarginRead(
            margin_g=result.grams,
            etag=_tag(MARGIN_AGGREGATE, edit.edit_epoch, result.version),
        )
        session.commit()
        return receipt


def _queue_job(session: Session, job_id: int, *, lock: bool = False) -> PrintJob:
    query = select(PrintJob).where(col(PrintJob.id) == job_id, live(PrintJob))
    if lock:
        query = query.with_for_update(key_share=True)
    job = session.exec(query.execution_options(populate_existing=True)).one_or_none()
    if job is None:
        raise OperationError("queue_job_not_found", kind=ErrorKind.NOT_FOUND)
    if job.state != PrintJobState.QUEUED or job.dispatch_claimed_at is not None:
        raise OperationError("reservation_job_not_held", kind=ErrorKind.CONFLICT)
    return job


def _check_job_scope(session: Session, user: User, job: PrintJob) -> None:
    _file_for_print(session, user, job.file_id, CollectionRole.EDIT)
    if job.printer_id is not None:
        printer_rbac.require_printer_role(
            session, user, job.printer_id, PrinterRole.PRINT
        )


def _lock_lease(session: Session, job_id: int) -> None:
    lease = session.exec(
        select(col(PrinterDispatchLease.job_id))
        .where(col(PrinterDispatchLease.job_id) == job_id)
        .with_for_update(key_share=True)
    ).one_or_none()
    if lease is not None:
        raise OperationError("reservation_job_not_held", kind=ErrorKind.CONFLICT)


def _require_decision(decision: stock.StockDecision) -> None:
    reason = decision.reason
    if reason is None:
        return
    kind = (
        ErrorKind.UNAVAILABLE
        if reason in (StockReason.UNAVAILABLE, StockReason.OBSERVATION_STALE)
        else ErrorKind.CONFLICT
    )
    raise OperationError(reason.value, kind=kind)


def _stage_reselection(
    session: Session,
    actor: stock.StockActor,
    job: PrintJob,
    body: ReselectHeldPlan,
    observation: stock.StockObservation,
) -> None:
    assert job.id is not None
    plan = body.requested_plan()
    print_spools.check_plan(session, job.file_id, plan, job.plate_index)
    old_plan = (
        print_spools.spools_for_jobs(session, [job.id])
        .get(job.id, print_spools.EMPTY)
        .planned
    )
    old_candidate = stock.candidate_for_job(job, old_plan)
    key = (job.file_id, job.plate_index)
    requirements = _plan_requirements(
        stock.load_evidence(session, (old_candidate,)).get(key),
        old_plan,
        saved=session.get(SpoolReservationPlan, job.id),
        observation=None,
    )
    roles = {None} if requirements.kind == "whole" else set(requirements.tool_indexes)
    if not requirements.demand_ready or {entry.tool_index for entry in plan} != roles:
        raise OperationError(StockReason.DEMAND_UNKNOWN.value, kind=ErrorKind.CONFLICT)

    target = body.spool_selection_target
    print_spools.replace_plan(
        session, job, plan, selection_target=print_spools.VerifiedSpoolTarget(target)
    )
    decision = stock.stage_admission(
        session,
        actor,
        job,
        stock.candidate_for_job(job, plan),
        observation,
        require_review=True,
    )
    # A shortage can be saved as held. Other refusals roll back the plan.
    if decision.reason not in {StockReason.SHORTAGE, StockReason.REVIEW_REQUIRED}:
        _require_decision(decision)
    # Admission has checked current identities and the observation's freshness.
    # Compare against the old role's material before committing the new proof.
    by_role = {entry.tool_index: entry.spool.spool_id for entry in plan}
    if any(
        observation.spools[by_role[role.tool_index]].material != role.material
        for role in requirements.required_materials
    ):
        raise OperationError(
            ReservationReason.MATERIAL_CHANGED.value, kind=ErrorKind.CONFLICT
        )


async def decide_held_plan(
    session: Session,
    actor: stock.StockActor,
    job_id: int,
    body: HeldPlanDecision,
    precondition: EditPrecondition,
) -> HeldPlanReceipt:
    aggregate = _job_aggregate(job_id)
    base = _required_base(aggregate, precondition)
    user = _require_admin(session, actor)
    job = _queue_job(session, job_id)
    _check_job_scope(session, user, job)
    edit, _ = spoolman_editing.read(session)
    held = stock.is_held(session, job_id)
    _check_base(base, edit.edit_epoch, _job_version(job, held=held))
    if job.spool_selection_target is None or (
        not held and not isinstance(body, ReselectHeldPlan)
    ):
        raise OperationError("reservation_job_not_held", kind=ErrorKind.CONFLICT)
    printer_id = job.printer_id
    target = (
        body.spool_selection_target
        if isinstance(body, ReselectHeldPlan)
        else job.spool_selection_target
    )
    observation = await _observe(session, actor, target)

    with rollback_on_failure(session):
        begin_write(session, immediate=True)
        if printer_id is not None:
            production_attempts.lock_printer(session, printer_id)
        job = _queue_job(session, job_id, lock=True)
        if job.printer_id != printer_id:
            raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)
        _lock_lease(session, job_id)
        stock.lock_stock(session)
        user = _require_admin(session, actor, lock=True)
        _check_job_scope(session, user, job)
        edit, _ = spoolman_editing.read(session)
        held = stock.is_held(session, job_id)
        _check_base(base, edit.edit_epoch, _job_version(job, held=held))
        if isinstance(body, ReselectHeldPlan):
            # The edit tag protects the job. A competitor or the inventory can
            # change its stock decision without changing that tag.
            decision = (
                stock.read_queue(session, actor, observation, job_ids={job_id}).get(
                    job_id
                )
                if not held and job.spool_selection_target == target
                else None
            )
            if not _can_reselect(
                job,
                held=held,
                target=target,
                observation=observation,
                decision=decision,
            ):
                raise OperationError(
                    "reservation_job_not_held", kind=ErrorKind.CONFLICT
                )
            _stage_reselection(session, actor, job, body, observation)
        else:
            if not held or job.spool_selection_target is None:
                raise OperationError(
                    "reservation_job_not_held", kind=ErrorKind.CONFLICT
                )
            if job.spool_selection_target != target:
                raise OperationError(
                    "edit_conflict", kind=ErrorKind.PRECONDITION_FAILED
                )
            # The operator's approval cannot restore the original requester's
            # authority. Fence the owner after the remote check until commit.
            if job.requested_by is None or not stock.eligible_requesters(
                session, [job.requested_by], lock=True
            ):
                raise OperationError(
                    "requester_access_revoked", kind=ErrorKind.CONFLICT
                )
            rows = feed_assignments.selections_for_jobs(session, {job_id}).get(
                job_id, ()
            )
            _require_saved_release_setup(session, job, rows)
            _require_decision(stock.stage_release(session, actor, job, observation))
            if job.blocked_reason == materials.CONFIRMATION_REQUIRED:
                job.blocked_reason = None
        job.updated_at = max(
            utcnow().replace(tzinfo=None), job.updated_at + timedelta(microseconds=1)
        )
        job.updated_by = actor.user_id
        session.add(job)
        held = isinstance(body, ReselectHeldPlan)
        receipt = HeldPlanReceipt(
            job_id=job_id,
            held=held,
            etag=_tag(aggregate, edit.edit_epoch, _job_version(job, held=held)),
        )
        session.commit()
        return receipt


def _require_saved_release_setup(
    session: Session, job: PrintJob, rows: Sequence[PrintJobFeedAssignment]
) -> None:
    printer = (
        session.get(Printer, job.printer_id) if job.printer_id is not None else None
    )
    selections = [
        FeedSelection.model_validate(row, from_attributes=True) for row in rows
    ]
    feed_assignments.validate(
        session, printer, job.file_id, job.plate_index, selections, job.routing_strategy
    )
    if job.routing_strategy == RoutingStrategy.MANUAL and job.printer_id is not None:
        stock.require_saved_compatibility(session, job, job.printer_id)


_FEED_SLOT_BLOCKERS = {
    FeedHoldReason.SLOT_EMPTY,
    FeedHoldReason.STATE_UNKNOWN,
    FeedHoldReason.UNIT_MISSING,
    FeedHoldReason.COLOR_CHANGED,
}


def _saved_release_blocker(
    session: Session, job: PrintJob, rows: Sequence[PrintJobFeedAssignment]
) -> ReleaseBlocker | None:
    try:
        _require_saved_release_setup(session, job, rows)
    except OperationError as exc:
        if exc.kind != ErrorKind.CONFLICT:
            raise
        if exc.code == "feed_assignment_incomplete":
            return ReleaseBlocker(code="feed_assignment_incomplete", slot_key=None)
        if exc.code == materials.CONFIRMATION_REQUIRED:
            return ReleaseBlocker(
                code="material_mismatch_confirmation_required", slot_key=None
            )
        if exc.code not in FeedHoldReason:
            raise
        code = FeedHoldReason(exc.code)
        slot_key = None
        if rows and job.printer_id is not None and code in _FEED_SLOT_BLOCKERS:
            state = materials.read_material_state(session, job.printer_id)
            slots = {
                row.slot_key: row
                for row in state.slots
                if row.source == MaterialSource.BAMBU_AMS and not row.stale
            }
            slot_key = next(
                (
                    row.slot_key
                    for row in rows
                    if feed_assignments.selection_reason(row, slots) == code
                ),
                None,
            )
        return ReleaseBlocker(code=code, slot_key=slot_key)
    return None


def account_attempt(
    session: Session,
    actor: stock.StockActor,
    attempt_id: int,
    body: AttemptAccountingDecision | MeasuredTools,
    precondition: EditPrecondition,
) -> AttemptAccountingReceipt:
    aggregate = _attempt_aggregate(attempt_id)
    base = _required_base(aggregate, precondition)
    _require_admin(session, actor)
    pending = next(
        (
            item
            for item in stock.read_accounting(session, actor)
            if item.attempt_id == attempt_id
        ),
        None,
    )
    edit, _ = spoolman_editing.read(session)
    if pending is None:
        # A reviewed attempt retires from the pending resource, including after
        # a response is lost. A formerly issued edit base cannot apply there.
        raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)
    _check_base(base, edit.edit_epoch, pending.version)
    session.rollback()

    with rollback_on_failure(session):
        begin_write(session, immediate=True)
        if pending.printer_id is not None:
            production_attempts.lock_printer(session, pending.printer_id)
        if pending.job_id is not None:
            production_attempts.lock_job(session, pending.job_id)
        stock.lock_stock(session)
        _require_admin(session, actor, lock=True)
        edit, _ = spoolman_editing.read(session)
        if base.edit_epoch != edit.edit_epoch:
            raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)
        if isinstance(body, MeasuredTools):
            body = tool_usage.decision(session, pending, body)
        resolutions = {
            item.spool_id: SpoolConsumptionResolution.ALREADY_ACCOUNTED
            if isinstance(item, DeductRoll)
            else item.resolution
            for item in body.spools
        }
        deductions = {
            item.spool_id: (item.revision, item.grams)
            for item in body.spools
            if isinstance(item, DeductRoll)
        }
        # The domain fences old observations and PRI-86 receipt races in the
        # transaction. The next fresh stock read is required to free capacity.
        stock.stage_accounting_review(
            session,
            actor,
            attempt_id,
            expected_version=base.edit_version,
            resolutions=resolutions,
            deductions=deductions,
        )
        receipt = AttemptAccountingReceipt(
            attempt_id=attempt_id,
            etag=_tag(aggregate, edit.edit_epoch, base.edit_version + 1),
        )
        session.commit()
        return receipt
