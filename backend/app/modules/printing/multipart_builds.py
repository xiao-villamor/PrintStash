"""Manufacturing snapshots and confirmed physical output, separate from job state.

A completed job suggests output; only an explicit result confirmation counts it.
All enqueue mutations hold the build's optimistic database version until the
jobs and their immutable links commit together.
"""

from __future__ import annotations

import json
import math
from collections.abc import Collection, Iterable

from sqlalchemy import update
from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.affected import affected
from app.db.models import (
    CollectionRole,
    File,
    FileType,
    Model,
    MultipartBuild,
    MultipartBuildAttempt,
    MultipartBuildConfirmation,
    MultipartBuildPart,
    MultipartBuildPartPlan,
    MultipartModelChoice,
    MultipartPart,
    Printer,
    PrinterRole,
    PrintJob,
    PrintJobState,
    RoutingStrategy,
    User,
)
from app.db.scopes import live
from app.modules.identity import printer_rbac, rbac
from app.modules.printing import fleet, plate_reading, print_reviews, print_spools
from app.modules.printing.printer_provider import (
    CapabilityLookup,
    capabilities_for_provider,
)
from app.schemas.fleet import BatchCreate
from app.schemas.multipart_builds import (
    BuildAttemptRead,
    BuildChoiceRead,
    BuildConfirm,
    BuildCreate,
    BuildJobRead,
    BuildPartRead,
    BuildPlanChange,
    BuildPlanRead,
    BuildPlanWrite,
    BuildQueue,
    BuildRead,
    BuildSelection,
)

TERMINAL = {PrintJobState.COMPLETED, PrintJobState.FAILED, PrintJobState.CANCELLED}


def require(
    session: Session, user: User, build_id: int, role=CollectionRole.VIEW
) -> MultipartBuild:
    build = session.get(MultipartBuild, build_id)
    if build is None:
        raise OperationError("build_not_found", kind=ErrorKind.NOT_FOUND)
    rbac.require_collection_role(session, user, build.collection_id, role)
    return build


def _claim(session: Session, build: MultipartBuild, version: int) -> None:
    if build.archived_at is not None:
        raise OperationError("build_archived", kind=ErrorKind.CONFLICT)
    changed = affected(
        session,
        update(MultipartBuild)
        .where(
            col(MultipartBuild.id) == build.id,
            col(MultipartBuild.version) == version,
        )
        .values(version=version + 1, updated_at=utcnow()),
    )
    if changed != 1:
        raise OperationError("build_version_conflict", kind=ErrorKind.CONFLICT)
    session.refresh(build)


def _model(session: Session, user: User, model_id: int | None) -> Model | None:
    model = session.exec(select(Model).where(Model.id == model_id, live(Model))).first()
    if model is None or not rbac.role_allows(
        rbac.effective_collection_role(session, user, model.collection_id),
        CollectionRole.VIEW,
    ):
        return None
    return model


def _revision(
    session: Session, model: Model | None, revision_id: int | None
) -> File | None:
    if model is None or revision_id is None:
        return None
    return session.exec(
        select(File).where(
            File.id == revision_id,
            File.model_id == model.id,
            File.file_type == FileType.GCODE,
            live(File),
        )
    ).first()


def _part(session: Session, build: MultipartBuild, part_id: int) -> MultipartBuildPart:
    part = session.get(MultipartBuildPart, part_id)
    if part is None or part.build_id != build.id:
        raise OperationError("build_part_not_found", kind=ErrorKind.NOT_FOUND)
    return part


def _parts(session: Session, build: MultipartBuild) -> list[MultipartBuildPart]:
    return list(
        session.exec(
            select(MultipartBuildPart)
            .where(MultipartBuildPart.build_id == build.id)
            .order_by(col(MultipartBuildPart.sort_order), col(MultipartBuildPart.id))
        ).all()
    )


def _printer_available(session: Session, user: User, printer_id: int | None) -> bool:
    if printer_id is None:
        return False
    printer = session.exec(
        select(Printer.id).where(Printer.id == printer_id, live(Printer))
    ).first()
    return printer is not None and printer_rbac.role_allows(
        printer_rbac.effective_printer_role(session, user, printer_id),
        PrinterRole.PRINT,
    )


def _group_available(session: Session, group: str) -> bool:
    return (
        session.exec(
            select(Printer.id).where(Printer.group == group, live(Printer)).limit(1)
        ).first()
        is not None
    )


def _read_plan(
    session: Session, user: User, part: MultipartBuildPart, unreserved: int
) -> BuildPlanRead | None:
    plan = session.get(MultipartBuildPartPlan, part.id)
    if plan is None:
        return None
    changes = []
    if plan.remaining_units != unreserved:
        changes.append(BuildPlanChange.REMAINING)
    if plan.revision_id != part.revision_id:
        changes.append(BuildPlanChange.REVISION)
    if plan.routing_strategy == RoutingStrategy.MANUAL and not _printer_available(
        session, user, plan.printer_id
    ):
        changes.append(BuildPlanChange.PRINTER)
    if plan.target_group is not None and not _group_available(
        session, plan.target_group
    ):
        changes.append(BuildPlanChange.GROUP)
    return BuildPlanRead(
        units_per_job=plan.units_per_job,
        job_count=plan.job_count,
        remaining_units=plan.remaining_units,
        revision_id=plan.revision_id,
        strategy=plan.routing_strategy,
        printer_id=plan.printer_id,
        target_group=plan.target_group,
        changes=changes,
    )


def _store_plan(
    session: Session,
    part: MultipartBuildPart,
    *,
    units_per_job: int,
    job_count: int,
    remaining_units: int,
    revision_id: int,
    strategy: RoutingStrategy,
    printer_id: int | None,
    target_group: str | None,
) -> None:
    assert part.id is not None
    plan = session.get(MultipartBuildPartPlan, part.id)
    if plan is None:
        plan = MultipartBuildPartPlan(
            part_id=part.id,
            units_per_job=units_per_job,
            job_count=job_count,
            remaining_units=remaining_units,
            revision_id=revision_id,
            routing_strategy=strategy,
            printer_id=printer_id,
            target_group=target_group,
        )
    plan.units_per_job = units_per_job
    plan.job_count = job_count
    plan.remaining_units = remaining_units
    plan.revision_id = revision_id
    plan.routing_strategy = strategy
    plan.printer_id = printer_id
    plan.target_group = target_group
    plan.updated_at = utcnow()
    session.add(plan)
    session.flush()


def _read_job(
    user: User, job: PrintJob | None, printer_ids: Collection[int]
) -> BuildJobRead | None:
    if job is None or job.deleted_at is not None or job.dedupe_absorbed_at is not None:
        return None
    if not user.is_superuser and job.printer_id not in printer_ids:
        return None
    return BuildJobRead(
        printer_id=job.printer_id,
        printer_name=job.printer_name,
        target_group=job.target_group,
        blocked_reason=job.blocked_reason,
        hold_reason=job.hold_reason,
        error=job.error,
    )


def read_part(
    session: Session,
    user: User,
    part: MultipartBuildPart,
    printer_ids: Collection[int],
) -> BuildPartRead:
    """*printer_ids* are the printers whose jobs *user* may see."""
    model = _model(session, user, part.selected_model_id)
    revision = _revision(session, model, part.revision_id)
    attempts = []
    valid = active = unreviewed = 0
    for attempt in session.exec(
        select(MultipartBuildAttempt)
        .where(MultipartBuildAttempt.part_id == part.id)
        .order_by(col(MultipartBuildAttempt.id))
    ).all():
        job = session.get(PrintJob, attempt.job_id) if attempt.job_id else None
        state = job.state.value if job is not None else "unavailable"
        pending = job is not None and job.state not in TERMINAL
        valid += attempt.valid_units or 0
        if attempt.valid_units is None:
            if pending:
                active += attempt.planned_units
            else:
                unreviewed += attempt.planned_units
        readable = _revision(
            session, _model(session, user, attempt.model_id), attempt.revision_id
        )
        assert attempt.id is not None
        attempts.append(
            BuildAttemptRead(
                id=attempt.id,
                job_id=attempt.job_id,
                historical_job_id=attempt.historical_job_id,
                revision_id=attempt.revision_id if readable else None,
                planned_units=attempt.planned_units,
                valid_units=attempt.valid_units,
                suggested_valid_units=attempt.planned_units
                if job and job.state == PrintJobState.COMPLETED
                else 0,
                state=state,
                version=attempt.version,
                job=_read_job(user, job, printer_ids),
            )
        )
    choices = []
    for choice in json.loads(part.choices_json):
        member = _model(session, user, choice["model_id"])
        choices.append(
            BuildChoiceRead(
                choice_id=choice.get("choice_id"),
                model_id=choice["model_id"],
                name=choice["name"] if member else None,
                available=member is not None,
            )
        )
    missing = max(part.required_units - valid, 0)
    unreserved = max(missing - active - unreviewed, 0)
    assert part.id is not None
    return BuildPartRead(
        id=part.id,
        name=part.name,
        quantity=part.quantity,
        required_units=part.required_units,
        valid_units=valid,
        missing_units=missing,
        active_units=active,
        unreviewed_units=unreviewed,
        unreserved_units=unreserved,
        selected_model_id=part.selected_model_id,
        selected_choice_id=part.selected_choice_id,
        revision_id=part.revision_id if revision else None,
        queueable=revision is not None,
        choices=choices,
        attempts=attempts,
        plan=_read_plan(session, user, part, unreserved),
    )


def read(session: Session, user: User, build: MultipartBuild) -> BuildRead:
    return read_all(session, user, [build])[0]


def read_all(
    session: Session, user: User, builds: Iterable[MultipartBuild]
) -> list[BuildRead]:
    printer_ids = printer_rbac.accessible_printer_ids(session, user)
    return [_read(session, user, build, printer_ids) for build in builds]


def _read(
    session: Session, user: User, build: MultipartBuild, printer_ids: Collection[int]
) -> BuildRead:
    parts = [
        read_part(session, user, part, printer_ids) for part in _parts(session, build)
    ]
    assert build.id is not None
    return BuildRead(
        effective_role=rbac.effective_collection_role(
            session, user, build.collection_id
        ),
        id=build.id,
        name=build.name,
        multipart_model_id=build.multipart_model_id,
        composition_name=build.composition_name,
        object_quantity=build.object_quantity,
        version=build.version,
        archived_at=build.archived_at,
        created_at=build.created_at,
        completed=bool(parts) and all(part.missing_units == 0 for part in parts),
        parts=parts,
    )


def create(session: Session, user: User, payload: BuildCreate) -> MultipartBuild:
    composition = rbac.require_multipart_model(
        session, user, payload.multipart_model_id, CollectionRole.EDIT
    )
    parts = session.exec(
        select(MultipartPart)
        .where(MultipartPart.multipart_model_id == composition.id)
        .order_by(col(MultipartPart.sort_order))
    ).all()
    if not parts:
        raise OperationError("build_composition_empty", kind=ErrorKind.INVALID)
    build = MultipartBuild(
        name=payload.name.strip(),
        multipart_model_id=composition.id,
        composition_name=composition.name,
        collection_id=composition.collection_id,
        object_quantity=payload.object_quantity,
        created_by=user.id,
    )
    if not build.name:
        raise OperationError("build_name_empty", kind=ErrorKind.INVALID)
    session.add(build)
    session.flush()
    assert build.id is not None
    for part in parts:
        choices = []
        for choice in session.exec(
            select(MultipartModelChoice)
            .where(MultipartModelChoice.multipart_part_id == part.id)
            .order_by(col(MultipartModelChoice.sort_order))
        ).all():
            member = _model(session, user, choice.model_id)
            choices.append(
                {
                    "model_id": choice.model_id,
                    "choice_id": choice.id,
                    "name": member.name if member else None,
                }
            )
        selected_id = next(
            (choice["model_id"] for choice in choices if choice["name"] is not None),
            None,
        )
        recommended = (
            session.exec(
                select(File)
                .join(Model, col(Model.id) == File.model_id)
                .where(
                    File.model_id == selected_id,
                    File.design_version_id == Model.active_design_version_id,
                    File.file_type == FileType.GCODE,
                    File.is_recommended,
                    live(File),
                )
                .order_by(col(File.id))
            ).first()
            if selected_id
            else None
        )
        session.add(
            MultipartBuildPart(
                build_id=build.id,
                name=part.name,
                sort_order=part.sort_order,
                quantity=part.quantity,
                required_units=part.quantity * payload.object_quantity,
                choices_json=json.dumps(choices),
                selected_model_id=selected_id,
                selected_choice_id=next(
                    (
                        choice["choice_id"]
                        for choice in choices
                        if choice["model_id"] == selected_id
                    ),
                    None,
                ),
                revision_id=recommended.id if recommended else None,
            )
        )
    session.commit()
    session.refresh(build)
    return build


def select_revision(
    session: Session,
    user: User,
    build: MultipartBuild,
    part_id: int,
    payload: BuildSelection,
) -> MultipartBuild:
    part = _part(session, build, part_id)
    choices = json.loads(part.choices_json)
    if payload.choice_id is not None:
        selected = next(
            (
                choice
                for choice in choices
                if choice.get("choice_id") == payload.choice_id
            ),
            None,
        )
    elif payload.model_id is not None:
        selected = next(
            (choice for choice in choices if choice["model_id"] == payload.model_id),
            None,
        )
    else:
        selected = next(
            (
                choice
                for choice in choices
                if choice.get("choice_id") == part.selected_choice_id
                and choice["model_id"] == part.selected_model_id
            ),
            None,
        )
    if selected is None or (
        payload.model_id is not None and payload.model_id != selected["model_id"]
    ):
        raise OperationError("build_choice_invalid", kind=ErrorKind.INVALID)
    model_id = selected["model_id"]
    model = _model(session, user, model_id)
    if model is None:
        raise OperationError("build_model_unavailable", kind=ErrorKind.INVALID)
    if (
        payload.revision_id is not None
        and _revision(session, model, payload.revision_id) is None
    ):
        raise OperationError("build_revision_invalid", kind=ErrorKind.INVALID)
    _claim(session, build, payload.version)
    part.selected_model_id = model_id
    part.selected_choice_id = selected.get("choice_id")
    part.revision_id = payload.revision_id
    part.updated_at = utcnow()
    session.add(part)
    session.commit()
    return build


def _printable_target(
    session: Session,
    user: User,
    build: MultipartBuild,
    part_id: int,
    strategy: RoutingStrategy,
    printer_id: int | None,
) -> tuple[MultipartBuildPart, File]:
    part = _part(session, build, part_id)
    model = _model(session, user, part.selected_model_id)
    revision = _revision(session, model, part.revision_id)
    if model is None or revision is None:
        raise OperationError("build_revision_required", kind=ErrorKind.CONFLICT)
    rbac.require_model_collection_role(
        session, user, model.collection_id, CollectionRole.EDIT
    )
    if not user.is_superuser and (
        strategy != RoutingStrategy.MANUAL or printer_id is None
    ):
        raise OperationError("printer_permission_denied", kind=ErrorKind.FORBIDDEN)
    if printer_id is not None:
        printer_rbac.require_printer_role(session, user, printer_id, PrinterRole.PRINT)
    return part, revision


def _enqueue_target(
    session: Session,
    user: User,
    build: MultipartBuild,
    part_id: int,
    payload: BuildQueue,
) -> tuple[MultipartBuildPart, File]:
    routing = payload.routing
    return _printable_target(
        session, user, build, part_id, routing.strategy, routing.printer_id
    )


def save_plan(
    session: Session,
    user: User,
    build: MultipartBuild,
    part_id: int,
    payload: BuildPlanWrite,
) -> MultipartBuild:
    """Keep how a person chose to print a part, against today's balance."""
    part, revision = _printable_target(
        session, user, build, part_id, payload.strategy, payload.printer_id
    )
    _claim(session, build, payload.version)
    assert revision.id is not None
    _store_plan(
        session,
        part,
        units_per_job=payload.units_per_job,
        job_count=payload.job_count,
        remaining_units=read_part(session, user, part, ()).unreserved_units,
        revision_id=revision.id,
        strategy=payload.strategy,
        printer_id=payload.printer_id,
        target_group=payload.target_group,
    )
    session.commit()
    return build


async def observe_enqueue_stock(
    session: Session,
    user: User,
    build: MultipartBuild,
    part_id: int,
    payload: BuildQueue,
) -> fleet.StockAdmission | None:
    routing = payload.routing
    if routing.spool_selection_target is None or routing.spool_id is None:
        return None
    _, revision = _enqueue_target(session, user, build, part_id, payload)
    assert revision.id is not None
    return await fleet.observe_admission(
        session,
        user,
        file_id=revision.id,
        plate_index=None,
        plan=print_spools.plan_from_legacy(
            routing.spool_id, routing.spool_name, routing.spool_filament_id
        ),
        selection_target=routing.spool_selection_target,
    )


async def read_enqueue_plate(
    session: Session,
    user: User,
    build: MultipartBuild,
    part_id: int,
    payload: BuildQueue,
) -> plate_reading.PlateReading | None:
    _, revision = _enqueue_target(session, user, build, part_id, payload)
    assert revision.id is not None
    return await plate_reading.read_plate(
        session, file_id=revision.id, plate_index=None
    )


def enqueue(
    session: Session,
    user: User,
    build: MultipartBuild,
    part_id: int,
    payload: BuildQueue,
    *,
    stock: fleet.StockAdmission | None = None,
    capabilities: CapabilityLookup = capabilities_for_provider,
    plate: plate_reading.PlateReading | None = None,
) -> list[PrintJob]:
    part, revision = _enqueue_target(session, user, build, part_id, payload)
    routing = payload.routing
    _claim(session, build, payload.version)
    available = read_part(session, user, part, ()).unreserved_units
    if payload.expected_remaining_units not in (None, available):
        raise OperationError("build_balance_changed", kind=ErrorKind.CONFLICT)
    if available == 0:
        raise OperationError("build_no_unreserved_units", kind=ErrorKind.CONFLICT)
    count = payload.job_count or math.ceil(available / payload.units_per_job)
    if count > settings.fleet_batch_max_quantity:
        raise OperationError("batch_quantity_exceeds_limit", kind=ErrorKind.INVALID)
    if count * payload.units_per_job > available and not payload.confirm_excess:
        raise OperationError(
            "build_excess_confirmation_required", kind=ErrorKind.CONFLICT
        )
    assert part.id is not None and revision.id is not None
    _, jobs = fleet.create_batch(
        session,
        BatchCreate(file_id=revision.id, quantity=count, **routing.model_dump()),
        user,
        commit=False,
        capabilities=capabilities,
        stock=stock,
        plate=plate,
    )
    for job in jobs:
        assert job.id is not None
        session.add(
            MultipartBuildAttempt(
                part_id=part.id,
                job_id=job.id,
                historical_job_id=job.id,
                model_id=revision.model_id,
                revision_id=revision.id,
                planned_units=payload.units_per_job,
            )
        )
    session.flush()
    left = max(available - count * payload.units_per_job, 0)
    _store_plan(
        session,
        part,
        units_per_job=payload.units_per_job,
        job_count=math.ceil(left / payload.units_per_job) or count,
        remaining_units=left,
        revision_id=revision.id,
        strategy=routing.strategy,
        printer_id=(
            routing.printer_id if routing.strategy == RoutingStrategy.MANUAL else None
        ),
        target_group=routing.target_group,
    )
    session.commit()
    return jobs


def _receipt_matches(
    receipt: MultipartBuildConfirmation | None, payload: BuildConfirm
) -> bool:
    if receipt is None:
        return False
    if (
        receipt.valid_units != payload.valid_units
        or receipt.requested_version != payload.version
    ):
        raise OperationError("build_idempotency_conflict", kind=ErrorKind.CONFLICT)
    return True


def confirm(
    session: Session,
    user: User,
    build: MultipartBuild,
    attempt_id: int,
    payload: BuildConfirm,
) -> MultipartBuild:
    # Take the same database write lock as enqueue/archive, without consuming a
    # version for a repeated confirmation. Read the receipt only after the lock.
    session.execute(
        update(MultipartBuild)
        .where(col(MultipartBuild.id) == build.id)
        .values(version=MultipartBuild.version)
    )
    session.refresh(build)
    attempt = session.get(MultipartBuildAttempt, attempt_id)
    if attempt is None:
        raise OperationError("build_attempt_not_found", kind=ErrorKind.NOT_FOUND)
    assert attempt.id is not None
    _part(session, build, attempt.part_id)
    receipt_query = select(MultipartBuildConfirmation).where(
        MultipartBuildConfirmation.attempt_id == attempt.id,
        MultipartBuildConfirmation.idempotency_key == payload.idempotency_key,
    )
    if _receipt_matches(session.exec(receipt_query).first(), payload):
        return build
    if build.archived_at is not None:
        raise OperationError("build_archived", kind=ErrorKind.CONFLICT)
    if payload.valid_units > attempt.planned_units:
        raise OperationError("build_valid_units_exceed_planned", kind=ErrorKind.INVALID)
    job = session.get(PrintJob, attempt.job_id) if attempt.job_id else None
    if job and job.error == "dispatch_outcome_unknown":
        raise OperationError("dispatch_outcome_unknown", kind=ErrorKind.CONFLICT)
    if job and job.state not in TERMINAL:
        raise OperationError("build_job_not_finished", kind=ErrorKind.CONFLICT)
    changed = affected(
        session,
        update(MultipartBuildAttempt)
        .where(
            col(MultipartBuildAttempt.id) == attempt.id,
            col(MultipartBuildAttempt.version) == payload.version,
        )
        .values(
            valid_units=payload.valid_units,
            version=payload.version + 1,
            confirmed_at=utcnow(),
            confirmed_by=user.id,
            updated_at=utcnow(),
        ),
    )
    if changed != 1:
        if _receipt_matches(session.exec(receipt_query).first(), payload):
            return build
        raise OperationError("build_result_version_conflict", kind=ErrorKind.CONFLICT)
    session.add(
        MultipartBuildConfirmation(
            attempt_id=attempt.id,
            idempotency_key=payload.idempotency_key,
            requested_version=payload.version,
            valid_units=payload.valid_units,
        )
    )
    if job is not None:
        print_reviews.record_build_result(session, user, job, payload.valid_units)
    session.execute(
        update(MultipartBuild)
        .where(col(MultipartBuild.id) == build.id)
        .values(version=MultipartBuild.version + 1, updated_at=utcnow())
    )
    session.commit()
    print_reviews.published(attempt.model_id)
    session.refresh(build)
    return build


def duplicate(
    session: Session, user: User, original: MultipartBuild, name: str
) -> MultipartBuild:
    name = name.strip()
    if not name:
        raise OperationError("build_name_empty", kind=ErrorKind.INVALID)
    copy = MultipartBuild(
        name=name,
        multipart_model_id=original.multipart_model_id,
        composition_name=original.composition_name,
        collection_id=original.collection_id,
        object_quantity=original.object_quantity,
        created_by=user.id,
    )
    session.add(copy)
    session.flush()
    assert copy.id is not None
    for part in _parts(session, original):
        copied = MultipartBuildPart(
            **part.model_dump(exclude={"id", "build_id", "created_at", "updated_at"}),
            build_id=copy.id,
        )
        session.add(copied)
        session.flush()
        plan = session.get(MultipartBuildPartPlan, part.id)
        if plan is not None:
            _store_plan(
                session,
                copied,
                units_per_job=plan.units_per_job,
                job_count=plan.job_count,
                remaining_units=plan.remaining_units,
                revision_id=plan.revision_id,
                strategy=plan.routing_strategy,
                printer_id=plan.printer_id,
                target_group=plan.target_group,
            )
    session.commit()
    session.refresh(copy)
    return copy


def archive(
    session: Session, build: MultipartBuild, version: int, archived: bool
) -> MultipartBuild:
    changed = affected(
        session,
        update(MultipartBuild)
        .where(
            col(MultipartBuild.id) == build.id,
            col(MultipartBuild.version) == version,
        )
        .values(
            version=version + 1,
            archived_at=utcnow() if archived else None,
            updated_at=utcnow(),
        ),
    )
    if changed != 1:
        raise OperationError("build_version_conflict", kind=ErrorKind.CONFLICT)
    session.commit()
    session.refresh(build)
    return build
