"""Spoolman stock decisions shared by queue commands and execution."""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from decimal import Decimal

from sqlmodel import Session, col, select

from app.core.config import settings
from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    CompatibilityPolicy,
    Printer,
    PrintJob,
    RoutingStrategy,
    SpoolReservationAttempt,
    SpoolReservationPlan,
    StockAttemptState,
    StockReason,
)
from app.modules.printing import feed_assignments, materials, print_spools

from .accounting import (
    accounting_resolved,
    open_attempt,
    read_accounting,
    settle_estimates,
    stage_accounting_review,
    stage_no_start,
    stage_terminal,
    unsettled_demands,
)
from .allocation import (
    Allocation,
    CommittedStock,
    PlateDemand,
    PlateEvidence,
    QueuedPlan,
    candidate_for_job,
    committed_stock,
    load_evidence,
    priority_rank,
    queue_plans,
    resolve_demand,
    verified_identities,
)
from .feed_mapping import (
    FEED_MAPPING_CONFLICT,
    feed_slots,
    has_explicit_feed_context,
    require_feed_mapping,
)
from .inventory import (
    eligible_requesters,
    invalidate_spools,
    lock_stock,
    observe,
    require_actor,
    require_observation,
    settings_row,
    stage_accounting_change,
)
from .types import (
    ObservedSpool,
    StockAccounting,
    StockActor,
    StockAlternative,
    StockBalance,
    StockCandidate,
    StockDecision,
    StockMargin,
    StockObservation,
    StockShortage,
)

__all__ = [
    "FEED_MAPPING_CONFLICT",
    "CommittedStock",
    "ObservedSpool",
    "PlateDemand",
    "PlateEvidence",
    "StockAccounting",
    "StockActor",
    "StockAlternative",
    "StockBalance",
    "StockCandidate",
    "StockDecision",
    "StockMargin",
    "StockObservation",
    "StockReason",
    "StockShortage",
    "accounting_resolved",
    "evaluate",
    "evaluate_batch",
    "feed_slots",
    "held_jobs",
    "is_held",
    "eligible_requesters",
    "has_unstarted_claim",
    "lock_stock",
    "observe",
    "queue_balances",
    "read_accounting",
    "read_committed",
    "read_margin",
    "require_feed_mapping",
    "read_queue",
    "read_queue_projection",
    "require_saved_compatibility",
    "resolve_demand",
    "stage_accounting_change",
    "saved_confirmations",
    "set_compatibility_confirmation",
    "settle_estimates",
    "unsettled_demands",
    "stage_accounting_review",
    "stage_admission",
    "stage_batch_admission",
    "stage_claim",
    "stage_execution_hold",
    "stage_margin",
    "stage_no_start",
    "stage_release",
    "stage_start",
    "stage_terminal",
]


def _matches(candidate: StockCandidate, observation: StockObservation) -> None:
    if candidate.selection_target != observation.selection_target:
        raise OperationError(
            "spool_selection_target_changed", kind=ErrorKind.PRECONDITION_FAILED
        )


def held_jobs():
    return select(col(SpoolReservationPlan.job_id)).where(
        col(SpoolReservationPlan.hold_reason).is_not(None)
    )


def is_held(session: Session, job_id: int) -> bool:
    row = session.get(SpoolReservationPlan, job_id)
    return row is not None and row.hold_reason is not None


def _stored_decision(
    allocation: Allocation, plan: QueuedPlan, evidence: PlateEvidence | None
) -> StockDecision:
    result = allocation.decide(
        plan.candidate, evidence, plan.stored.identities if plan.stored else {}
    )
    if plan.stored is None or (
        not plan.stored.identities
        and plan.stored.hold_reason is StockReason.REVIEW_REQUIRED
    ):
        return replace(result, reason=StockReason.REVIEW_REQUIRED, shortages=())
    if result.granted and plan.stored.hold_reason is not None:
        return replace(result, reason=StockReason.REVIEW_REQUIRED)
    return result


def _key(candidate: StockCandidate) -> tuple[int, int | None]:
    return candidate.file_id, candidate.plate_index


def _projection_inputs(
    session: Session,
    actor: StockActor,
    observation: StockObservation,
    candidate: StockCandidate | None,
    *,
    lock: bool,
) -> tuple[Allocation, list[QueuedPlan], dict[tuple[int, int | None], PlateEvidence]]:
    if candidate is not None:
        _matches(candidate, observation)
    row = require_observation(session, actor, observation, lock=lock)
    plans = queue_plans(session, observation.selection_target)
    candidates = [plan.candidate for plan in plans]
    if candidate is not None:
        candidates.append(candidate)
    evidence = load_evidence(session, candidates)
    return Allocation.load(session, observation, row), plans, evidence


def _project(
    session: Session,
    actor: StockActor,
    observation: StockObservation,
    *,
    candidate: StockCandidate | None = None,
    quantity: int = 0,
    direct: bool = False,
    lock: bool = False,
    use_saved: bool = False,
) -> tuple[
    Allocation, dict[int, tuple[StockCandidate, StockDecision]], list[StockDecision]
]:
    allocation, plans, evidence = _projection_inputs(
        session, actor, observation, candidate, lock=lock
    )
    queue: dict[int, tuple[StockCandidate, StockDecision]] = {}
    copies: list[StockDecision] = []

    for plan in plans:
        job_id = plan.candidate.job_id
        assert job_id is not None
        if (
            candidate is not None
            and not copies
            and not direct
            and (
                candidate.job_id == job_id
                or (
                    candidate.job_id is None
                    and priority_rank(candidate.priority)
                    < priority_rank(plan.candidate.priority)
                )
            )
        ):
            copies = _allocate_copies(
                allocation,
                candidate,
                evidence.get(_key(candidate)),
                quantity,
                use_saved,
                plan.stored,
            )
        if candidate is not None and candidate.job_id == job_id:
            continue
        result = _stored_decision(allocation, plan, evidence.get(_key(plan.candidate)))
        queue[job_id] = (plan.candidate, result)
        if result.granted:
            allocation.grant(result)
    if candidate is not None and not copies:
        copies = _allocate_copies(
            allocation,
            candidate,
            evidence.get(_key(candidate)),
            quantity,
            use_saved,
            None,
        )
    return allocation, queue, copies


def _allocate_copies(
    allocation: Allocation,
    candidate: StockCandidate,
    evidence: PlateEvidence | None,
    quantity: int,
    use_saved: bool,
    stored: SpoolReservationPlan | None,
) -> list[StockDecision]:
    identities = (
        (stored.identities if stored else {})
        if use_saved
        else verified_identities(candidate.plan, allocation.observation)
    )
    results = []
    for _ in range(quantity):
        result = allocation.decide(candidate, evidence, identities)
        results.append(result)
        if result.granted:
            allocation.grant(result)
    return results


def evaluate(
    session: Session,
    actor: StockActor,
    candidate: StockCandidate,
    observation: StockObservation,
    *,
    direct: bool = False,
) -> StockDecision:
    allocation, _, decisions = _project(
        session, actor, observation, candidate=candidate, quantity=1, direct=direct
    )
    return allocation.alternatives(candidate, decisions[0])


def evaluate_batch(
    session: Session,
    actor: StockActor,
    candidate: StockCandidate,
    observation: StockObservation,
    *,
    quantity: int,
) -> tuple[StockDecision, ...]:
    if not 1 <= quantity <= settings.fleet_batch_max_quantity:
        raise OperationError("invalid_batch_quantity", kind=ErrorKind.UNPROCESSABLE)
    allocation, _, decisions = _project(
        session, actor, observation, candidate=candidate, quantity=quantity
    )
    return tuple(allocation.alternatives(candidate, decision) for decision in decisions)


def read_queue(
    session: Session,
    actor: StockActor,
    observation: StockObservation,
    *,
    job_ids: Collection[int],
) -> dict[int, StockDecision]:
    allocation, decisions, _ = _project(session, actor, observation)
    return {
        job_id: allocation.alternatives(*decisions[job_id])
        for job_id in job_ids
        if job_id in decisions
    }


def queue_balances(
    session: Session, actor: StockActor, observation: StockObservation
) -> tuple[StockBalance, ...]:
    allocation, _, _ = _project(session, actor, observation)
    return _balances(allocation)


def _balances(allocation: Allocation) -> tuple[StockBalance, ...]:
    return tuple(
        allocation.balance(spool_id) for spool_id in sorted(allocation.involved)
    )


def read_queue_projection(
    session: Session,
    actor: StockActor,
    observation: StockObservation,
    *,
    job_ids: Collection[int],
    detail_job_ids: Collection[int],
) -> tuple[dict[int, StockDecision], tuple[StockBalance, ...]]:
    """Return authorized queue decisions and the final balance from one pass."""
    allocation, decisions, _ = _project(session, actor, observation)
    visible = {
        job_id: decision
        for job_id, (_, decision) in decisions.items()
        if job_id in job_ids
    }
    detailed = set(detail_job_ids)
    # The summary can display the first shortage outside the requested page.
    first_shortage = next(
        (
            job_id
            for job_id, decision in visible.items()
            if decision.reason is StockReason.SHORTAGE
        ),
        None,
    )
    if first_shortage is not None:
        detailed.add(first_shortage)
    for job_id in visible.keys() & detailed:
        visible[job_id] = allocation.alternatives(*decisions[job_id])
    return visible, _balances(allocation)


def _hold(session: Session, job_id: int, reason: StockReason | None) -> None:
    row = session.get(SpoolReservationPlan, job_id)
    if row is None:
        row = SpoolReservationPlan(job_id=job_id, identities={}, hold_reason=reason)
    else:
        row.hold_reason = reason
    session.add(row)


def _matches_claim(job: PrintJob, attempt: SpoolReservationAttempt) -> bool:
    return (
        attempt.state == StockAttemptState.CLAIMED
        and attempt.dispatch_number is None
        and attempt.printer_id == job.printer_id
        and attempt.plate_index == job.plate_index
        and attempt.selection_target == job.spool_selection_target
    )


def has_unstarted_claim(session: Session, job: PrintJob) -> bool:
    """Verify the current commitment after the caller locked its job and lease."""
    assert job.id is not None
    lock_stock(session)
    attempt = open_attempt(session, job.id)
    return attempt is not None and _matches_claim(job, attempt)


def stage_execution_hold(
    session: Session, job: PrintJob, reason: StockReason, *, claimed: bool = False
) -> bool:
    """Stage a refusal for the queue row and lease already locked by execution."""
    assert job.id is not None and job.spool_selection_target is not None
    lock_stock(session)
    attempt = open_attempt(session, job.id)
    if claimed:
        if attempt is None or not _matches_claim(job, attempt):
            return False
        # A CLAIMED row has no command intent or accounting to carry forward.
        session.delete(attempt)
    elif attempt is not None or is_held(session, job.id):
        return False
    _hold(session, job.id, reason)
    return True


def _freeze(session: Session, job: PrintJob, decision: StockDecision) -> None:
    assert job.id is not None and job.spool_selection_target is not None
    session.add(
        SpoolReservationAttempt(
            job_id=job.id,
            printer_id=job.printer_id,
            plate_index=job.plate_index,
            selection_target=job.spool_selection_target,
            demands_g={
                str(key): str(grams) for key, grams in decision.required_g.items()
            },
            state=StockAttemptState.CLAIMED,
        )
    )


def _for_job(session: Session, job: PrintJob) -> StockCandidate:
    assert job.id is not None
    session.flush()
    plans = print_spools.spools_for_jobs(session, [job.id])
    slots = None
    if job.printer_id is not None and job.plate_index is not None:
        printer = session.get(Printer, job.printer_id)
        if printer is not None and has_explicit_feed_context(job, printer.provider):
            rows = feed_assignments.selections_for_jobs(session, {job.id})
            slots = feed_slots(rows.get(job.id, ()))
    return candidate_for_job(
        job, plans.get(job.id, print_spools.EMPTY).planned, slots=slots
    )


def stage_admission(
    session: Session,
    actor: StockActor,
    job: PrintJob,
    candidate: StockCandidate,
    observation: StockObservation,
    *,
    direct: bool = False,
    require_review: bool = False,
    compatibility_confirmation: str | None = None,
) -> StockDecision:
    lock_stock(session)
    current = _for_job(session, job)
    _require_staged_candidate(candidate, current)
    require_feed_mapping(current.plan, current.feed_slots)
    allocation, _, decisions = _project(
        session,
        actor,
        observation,
        candidate=current,
        quantity=1,
        direct=direct,
        lock=True,
    )
    decision = allocation.alternatives(current, decisions[0])
    if require_review and decision.granted:
        decision = replace(decision, reason=StockReason.REVIEW_REQUIRED)
    assert job.id is not None
    _store_admission(
        session,
        job,
        current,
        allocation,
        decision,
        session.get(SpoolReservationPlan, job.id),
        compatibility_confirmation,
    )
    if direct and decision.granted:
        _freeze(session, job, decision)
    return decision


def _require_staged_candidate(
    expected: StockCandidate, current: StockCandidate
) -> None:
    if (
        expected.selection_target != current.selection_target
        or expected.file_id != current.file_id
        or expected.plate_index != current.plate_index
        or expected.plan != current.plan
        or (expected.job_id is not None and expected.job_id != current.job_id)
    ):
        raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)


def _store_admission(
    session: Session,
    job: PrintJob,
    current: StockCandidate,
    allocation: Allocation,
    decision: StockDecision,
    stored: SpoolReservationPlan | None,
    compatibility_confirmation: str | None,
) -> None:
    observation = allocation.observation
    identities = verified_identities(current.plan, observation)
    # A stale inventory may be useful for explaining the hold, but it cannot
    # become authoritative material evidence for a new plan.
    if not allocation.current or any(
        int(key) in allocation.stale for key in identities
    ):
        identities = {}
    assert job.id is not None
    if stored is None:
        stored = SpoolReservationPlan(job_id=job.id, identities=identities)
    else:
        stored.identities = identities
    if identities:
        # Keep the existing consumption projection on the same server-verified
        # filament as the reservation, including clients that omit its ID.
        print_spools.bind_verified_identity(
            session,
            job,
            current.plan,
            {
                roll.spool_id: print_spools.SpoolSnapshot(
                    roll.spool_id,
                    roll.name[:256] if roll.name else None,
                    roll.filament_id,
                )
                for roll in observation.spools.values()
                if str(roll.spool_id) in identities
            },
        )
    # Reselecting a spool reuses the plan and its independent physical approval.
    if compatibility_confirmation is not None:
        stored.compatibility_confirmation = compatibility_confirmation
    stored.hold_reason = decision.reason
    session.add(stored)


def stage_batch_admission(
    session: Session,
    actor: StockActor,
    jobs: Sequence[PrintJob],
    candidate: StockCandidate,
    observation: StockObservation,
    *,
    compatibility_confirmation: str | None = None,
) -> None:
    """Admit identical new plans at their Fleet positions in the caller's transaction."""
    lock_stock(session)
    session.flush()
    allocation, plans, evidence = _projection_inputs(
        session, actor, observation, candidate, lock=True
    )
    job_ids = {job.id for job in jobs}
    staged = {plan.job.id: plan for plan in plans if plan.job.id in job_ids}
    if not jobs or len(staged) != len(jobs):
        raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)
    for plan in staged.values():
        _require_staged_candidate(candidate, plan.candidate)
        require_feed_mapping(plan.candidate.plan, plan.candidate.feed_slots)
        if plan.stored is not None or plan.candidate.priority != candidate.priority:
            raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)

    identities = verified_identities(candidate.plan, observation)
    admissions: list[tuple[QueuedPlan, StockDecision]] = []
    for plan in plans:
        current = plan.candidate
        plate = evidence.get(_key(current))
        if plan.job.id in staged:
            decision = allocation.decide(current, plate, identities)
            admissions.append((plan, decision))
        else:
            decision = _stored_decision(allocation, plan, plate)
        if decision.granted:
            allocation.grant(decision)
        if len(admissions) == len(staged):
            break

    for plan, decision in admissions:
        _store_admission(
            session,
            plan.job,
            plan.candidate,
            allocation,
            decision,
            None,
            compatibility_confirmation,
        )


def require_saved_compatibility(
    session: Session, job: PrintJob, printer_id: int
) -> None:
    assert job.id is not None and job.spool_selection_target is not None
    manual = job.routing_strategy == RoutingStrategy.MANUAL
    plan = session.get(SpoolReservationPlan, job.id) if manual else None
    materials.require_compatibility_confirmation(
        session,
        job.file_id,
        printer_id,
        job.plate_index,
        job.compatibility_policy if manual else CompatibilityPolicy.SAFE,
        plan.compatibility_confirmation if plan is not None else None,
    )


def saved_confirmations(session: Session, job_ids: Collection[int]) -> dict[int, str]:
    """The mismatch a person accepted for each job, with or without a spool plan."""
    if not job_ids:
        return {}
    plan = SpoolReservationPlan
    return {
        job_id: confirmation
        for job_id, confirmation in session.exec(
            select(plan.job_id, plan.compatibility_confirmation).where(
                col(plan.job_id).in_(job_ids),
                col(plan.compatibility_confirmation).is_not(None),
            )
        )
        if confirmation is not None
    }


def set_compatibility_confirmation(
    session: Session, job: PrintJob, confirmation: str | None
) -> None:
    """Stage confirmation on a job already protected by the caller's locks.

    A job without a verified spool plan keeps only the confirmation: it reserves
    nothing, so it has no stock to review.
    """
    assert job.id is not None
    plan = session.get(SpoolReservationPlan, job.id)
    if plan is None:
        if confirmation is None:
            return
        plan = SpoolReservationPlan(
            job_id=job.id,
            identities={},
            hold_reason=StockReason.REVIEW_REQUIRED
            if job.spool_selection_target is not None
            else None,
        )
    plan.compatibility_confirmation = confirmation
    session.add(plan)


def stage_claim(
    session: Session, actor: StockActor, job: PrintJob, observation: StockObservation
) -> StockDecision:
    lock_stock(session)
    candidate = _for_job(session, job)
    assert job.id is not None
    allocation, _, decisions = _project(
        session,
        actor,
        observation,
        candidate=candidate,
        quantity=1,
        lock=True,
        use_saved=True,
    )
    decision = allocation.alternatives(candidate, decisions[0])
    stored = session.get(SpoolReservationPlan, job.id)
    if (
        stored is None
        or stored.hold_reason is not None
        or open_attempt(session, job.id) is not None
    ):
        decision = replace(
            decision,
            reason=stored.hold_reason
            if stored and stored.hold_reason
            else StockReason.REVIEW_REQUIRED,
        )
    if decision.granted:
        _freeze(session, job, decision)
    else:
        _hold(session, job.id, decision.reason)
    return decision


def stage_start(
    session: Session,
    actor: StockActor,
    job: PrintJob,
    observation: StockObservation,
    *,
    command_feed_slots: Mapping[int, str] | None = None,
) -> StockDecision:
    lock_stock(session)
    candidate = _for_job(session, job)
    assert job.id is not None
    attempt = open_attempt(session, job.id)
    row = require_observation(session, actor, observation, lock=True)
    _matches(candidate, observation)
    require_feed_mapping(candidate.plan, candidate.feed_slots)
    # The provider has already prepared the command from its earlier snapshot.
    if command_feed_slots is not None and candidate.feed_slots != command_feed_slots:
        raise OperationError(FEED_MAPPING_CONFLICT, kind=ErrorKind.CONFLICT)
    identities = session.get(SpoolReservationPlan, job.id)
    if (
        attempt is None
        or not _matches_claim(job, attempt)
        or identities is None
        or identities.hold_reason is not None
    ):
        return StockDecision(StockReason.REVIEW_REQUIRED)
    allocation = Allocation.load(session, observation, row, exclude_attempt=attempt.id)
    evidence = load_evidence(session, [candidate]).get(_key(candidate))
    decision = allocation.decide(candidate, evidence, identities.identities)
    if decision.granted and decision.required_g != {
        int(key): Decimal(value)
        for key, value in attempt.demands_g.items()
        if value is not None
    }:
        decision = replace(decision, reason=StockReason.REVIEW_REQUIRED)
    if decision.granted:
        attempt.dispatch_number = job.dispatch_attempts
        attempt.state = StockAttemptState.COMMAND_PENDING
        attempt.version += 1
        session.add(attempt)
        invalidate_spools(
            session, candidate.selection_target, decision.required_g.keys()
        )
    return decision


def stage_release(
    session: Session, actor: StockActor, job: PrintJob, observation: StockObservation
) -> StockDecision:
    lock_stock(session)
    candidate = _for_job(session, job)
    require_feed_mapping(candidate.plan, candidate.feed_slots)
    assert job.id is not None
    allocation, _, decisions = _project(
        session,
        actor,
        observation,
        candidate=candidate,
        quantity=1,
        lock=True,
        use_saved=True,
    )
    decision = allocation.alternatives(candidate, decisions[0])
    stored = session.get(SpoolReservationPlan, job.id)
    if stored is None or not stored.identities:
        return replace(decision, reason=StockReason.REVIEW_REQUIRED)
    _hold(session, job.id, decision.reason)
    return decision


def read_committed(session: Session, target: str) -> CommittedStock:
    """What the queue and unsettled prints already claim from an inventory."""
    return committed_stock(session, target, read_margin(session).grams)


def read_margin(session: Session) -> StockMargin:
    row = settings_row(session)
    return StockMargin(Decimal(row.margin_g), row.margin_version)


def stage_margin(
    session: Session, actor: StockActor, grams: Decimal, *, expected_version: int
) -> StockMargin:
    lock_stock(session)
    require_actor(session, actor, lock=True)
    row = settings_row(session, mutable=True)
    if row.margin_version != expected_version:
        raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)
    normalized = grams.normalize() if grams.is_finite() else grams
    exponent = normalized.as_tuple().exponent
    if (
        not isinstance(exponent, int)
        or exponent < -12
        or not 0 <= normalized < Decimal("1e12")
    ):
        raise OperationError("invalid_stock_margin", kind=ErrorKind.UNPROCESSABLE)
    if Decimal(row.margin_g) != grams:
        row.margin_g = str(normalized)
        row.margin_version += 1
        session.add(row)
    return StockMargin(Decimal(row.margin_g), row.margin_version)
