"""Exact plate demand and ordered allocation over current SQL facts."""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from itertools import batched

from sqlalchemy import or_
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    ArtifactMaterialRequirement,
    File,
    FilePlate,
    FilePlateMaterialRequirement,
    FileType,
    JobPriority,
    Metadata,
    Printer,
    PrintJob,
    PrintJobSpool,
    PrintJobState,
    PrintSpoolRole,
    SpoolConsumptionReceipt,
    SpoolReservationAttempt,
    SpoolReservationFence,
    SpoolReservationPlan,
    SpoolReservationSettings,
    StockAttemptState,
    StockReason,
)
from app.db.models.spool_consumption import SpoolConsumptionState
from app.db.models.types import DISPATCH_OUTCOME_UNKNOWN
from app.db.scopes import live
from app.modules.derivatives import gcode_demand
from app.modules.media.sliced_gcode import is_container
from app.modules.printing import feed_assignments, print_spools
from app.modules.printing.spool_inventory.source import is_local_target

from .feed_mapping import feed_mapping_conflicts, feed_slots, has_explicit_feed_context
from .inventory import normalize_color, normalize_material
from .types import (
    StockAlternative,
    StockBalance,
    StockCandidate,
    StockDecision,
    StockObservation,
    StockShortage,
)

_ZERO = Decimal(0)
_PRIORITY = {JobPriority.RUSH: 0, JobPriority.NORMAL: 1, JobPriority.LOW: 2}


def priority_rank(priority: JobPriority) -> int:
    return _PRIORITY[priority]


type Identities = dict[str, list[int | str | None]]
type Requirements = dict[int, tuple[str | None, str | None]]


@dataclass(frozen=True)
class PlateDemand:
    grams: dict[int, Decimal]
    requirements: dict[int, tuple[tuple[str | None, str | None], ...]]
    has_unknown_grams: bool = False


@dataclass(frozen=True)
class PlateEvidence:
    is_container: bool
    tools: Requirements
    tool_grams: dict[int, Decimal]
    plain_grams: Decimal | None
    plain_requirement: tuple[str | None, str | None] = (None, None)


@dataclass(frozen=True)
class QueuedPlan:
    job: PrintJob
    candidate: StockCandidate
    stored: SpoolReservationPlan | None


def _grams(value: float | None) -> Decimal | None:
    if value is None:
        return None
    grams = Decimal(str(value))
    return grams if grams.is_finite() and grams > 0 else None


def resolve_demand(
    plate: PlateEvidence, plan: Sequence[print_spools.PlannedSpool]
) -> PlateDemand | StockReason:
    if not plan:
        return StockReason.DEMAND_UNKNOWN
    assignments = {entry.tool_index: entry.spool.spool_id for entry in plan}
    if len(assignments) != len(plan):
        return StockReason.DEMAND_UNKNOWN
    if plate.is_container:
        if not plate.tools:
            return StockReason.DEMAND_UNKNOWN
        if None in assignments:
            if len(assignments) != 1 or len(plate.tools) != 1:
                return StockReason.DEMAND_UNKNOWN
            assignments = {next(iter(plate.tools)): assignments[None]}
        if assignments.keys() != plate.tools.keys():
            return StockReason.DEMAND_UNKNOWN
        groups: dict[int, Decimal] = defaultdict(Decimal)
        requirements: dict[int, list[tuple[str | None, str | None]]] = defaultdict(list)
        unknown_spools = set()
        for tool, spool_id in assignments.items():
            assert tool is not None
            requirements[spool_id].append(plate.tools[tool])
            grams = plate.tool_grams.get(tool)
            if grams is None or not grams.is_finite() or grams <= 0:
                unknown_spools.add(spool_id)
            else:
                groups[spool_id] += grams
        return PlateDemand(
            {key: grams for key, grams in groups.items() if key not in unknown_spools},
            {key: tuple(value) for key, value in requirements.items()},
            has_unknown_grams=bool(unknown_spools),
        )
    if len(assignments) != 1 or plate.plain_grams is None:
        return StockReason.DEMAND_UNKNOWN
    tool, spool_id = next(iter(assignments.items()))
    if tool is not None and tool not in plate.tools:
        return StockReason.DEMAND_UNKNOWN
    return PlateDemand(
        {spool_id: plate.plain_grams}, {spool_id: (plate.plain_requirement,)}
    )


def _need(material: str | None, color: str | None) -> tuple[str | None, str | None]:
    return normalize_material(material), normalize_color(color)


def load_evidence(
    session: Session, candidates: Iterable[StockCandidate]
) -> dict[tuple[int, int | None], PlateEvidence]:
    requested = {(item.file_id, item.plate_index) for item in candidates}
    files: dict[int, tuple[File, str | None]] = {}
    plain: dict[int, Requirements] = defaultdict(dict)
    plain_weights: dict[int, Decimal] = {}
    containers: dict[tuple[int, int], list[FilePlateMaterialRequirement]] = defaultdict(
        list
    )
    for ids in batched(
        sorted({file_id for file_id, _ in requested}), 500, strict=False
    ):
        plain_ids: list[int] = []
        proof_hashes: dict[int, str] = {}
        for file, material in session.exec(
            select(File, Metadata.material_type)
            .outerjoin(Metadata, col(Metadata.file_id) == col(File.id))
            .where(col(File.id).in_(ids), live(File))
        ):
            assert file.id is not None
            files[file.id] = (file, material)
            if (
                (file.id, None) in requested
                and file.file_type is FileType.GCODE
                and not is_container(file)
            ):
                plain_ids.append(file.id)
                if gcode_demand.plain_gcode(file):
                    proof_hashes[file.id] = file.sha256
        if plain_ids:
            for row in session.exec(
                select(ArtifactMaterialRequirement).where(
                    col(ArtifactMaterialRequirement.file_id).in_(plain_ids)
                )
            ):
                plain[row.file_id][row.tool_index] = _need(
                    row.material_type, row.color_hex
                )
            for file_id, proof in gcode_demand.published_demand(
                session, proof_hashes
            ).items():
                tools = plain.get(file_id, {})
                if len(tools) <= 1 and (
                    proof.tool_index is None or not tools or proof.tool_index in tools
                ):
                    plain_weights[file_id] = proof.grams
        for file_id, number, requirement in session.exec(
            select(FilePlate.file_id, FilePlate.number, FilePlateMaterialRequirement)
            .join(
                FilePlateMaterialRequirement,
                col(FilePlateMaterialRequirement.plate_id) == col(FilePlate.id),
            )
            .where(col(FilePlate.file_id).in_(ids))
        ):
            containers[(file_id, number)].append(requirement)
    result = {}
    for file_id, plate_index in requested:
        if file_id not in files:
            continue
        file, material = files[file_id]
        if is_container(file):
            rows = (
                containers.get((file_id, plate_index), [])
                if plate_index is not None
                else []
            )
            result[(file_id, plate_index)] = PlateEvidence(
                True,
                {
                    row.tool_index: _need(row.material_type, row.color_hex)
                    for row in rows
                },
                {
                    row.tool_index: grams
                    for row in rows
                    if (grams := _grams(row.used_g)) is not None
                },
                None,
            )
        elif plate_index is None and file.file_type is FileType.GCODE:
            tools = plain.get(file_id, {})
            tool_material, color = next(iter(tools.values()), (None, None))
            requirement = tool_material or normalize_material(material), color
            result[(file_id, None)] = PlateEvidence(
                False, tools, {}, plain_weights.get(file_id), requirement
            )
    return result


def candidate_for_job(
    job: PrintJob,
    plan: tuple[print_spools.PlannedSpool, ...],
    *,
    slots: Mapping[int, str] | None = None,
) -> StockCandidate:
    assert job.spool_selection_target is not None
    return StockCandidate(
        job.file_id,
        job.plate_index,
        plan,
        job.spool_selection_target,
        job.printer_id,
        job.printer_name,
        job.id,
        job.priority,
        feed_slots=slots if slots is not None else {},
    )


def queue_plans(session: Session, target: str) -> list[QueuedPlan]:
    rows = session.exec(
        select(PrintJob, SpoolReservationPlan, col(Printer.provider))
        .outerjoin(Printer, col(Printer.id) == col(PrintJob.printer_id))
        .outerjoin(
            SpoolReservationPlan, col(SpoolReservationPlan.job_id) == col(PrintJob.id)
        )
        .where(
            PrintJob.spool_selection_target == target,
            PrintJob.state == PrintJobState.QUEUED,
            live(PrintJob),
            col(PrintJob.dedupe_absorbed_at).is_(None),
        )
        .execution_options(populate_existing=True)
    ).all()
    ids = sorted(job.id for job, _, _ in rows if job.id is not None)
    plans = {
        job_id: spools.planned
        for group in batched(ids, 500, strict=False)
        for job_id, spools in print_spools.spools_for_jobs(session, group).items()
    }
    explicit_ids = sorted(
        job.id
        for job, _, provider in rows
        if job.id is not None and has_explicit_feed_context(job, provider)
    )
    feeds = {
        job_id: feed_slots(assignments)
        for group in batched(explicit_ids, 500, strict=False)
        for job_id, assignments in feed_assignments.selections_for_jobs(
            session, set(group)
        ).items()
    }
    return sorted(
        (
            QueuedPlan(
                job,
                candidate_for_job(job, plans.get(job.id, ()), slots=feeds.get(job.id)),
                stored,
            )
            for job, stored, _ in rows
            if job.id is not None
        ),
        key=lambda plan: (
            priority_rank(plan.job.priority),
            plan.job.queue_position,
            plan.job.created_at,
            plan.job.id,
        ),
    )


def verified_identities(
    plan: Sequence[print_spools.PlannedSpool], observation: StockObservation
) -> Identities:
    identities: Identities = {}
    for entry in plan:
        submitted = entry.spool
        roll = observation.spools.get(submitted.spool_id)
        if (
            roll is None
            or (
                roll.filament_id is None
                and not is_local_target(observation.selection_target)
            )
            or roll.material is None
            or (
                submitted.spool_filament_id is not None
                and submitted.spool_filament_id != roll.filament_id
            )
        ):
            return {}
        identities[str(roll.spool_id)] = [
            roll.filament_id,
            roll.material,
            roll.color_hex,
        ]
    return identities


def _accounted(
    receipt: SpoolConsumptionReceipt | None, attempt: SpoolReservationAttempt
) -> bool:
    return (
        receipt is not None
        and receipt.state
        in {SpoolConsumptionState.APPLIED, SpoolConsumptionState.RECONCILED}
        and receipt.spool_selection_target == attempt.selection_target
        and set(attempt.demands_g) == {str(receipt.spool_id)}
    )


def attempt_rows(
    session: Session, target: str
) -> list[tuple[SpoolReservationAttempt, SpoolConsumptionReceipt | None]]:
    return list(
        session.exec(
            select(SpoolReservationAttempt, SpoolConsumptionReceipt)
            .outerjoin(
                SpoolConsumptionReceipt,
                col(SpoolReservationAttempt.receipt_id)
                == col(SpoolConsumptionReceipt.id),
            )
            .where(
                SpoolReservationAttempt.selection_target == target,
                SpoolReservationAttempt.state != StockAttemptState.SETTLED,
                # The link is established only for an exact, single-roll receipt.
                # Avoid loading settled receipt history into every allocation.
                or_(
                    col(SpoolReservationAttempt.state) != StockAttemptState.TERMINAL,
                    col(SpoolConsumptionReceipt.id).is_(None),
                    col(SpoolConsumptionReceipt.state).not_in(
                        (
                            SpoolConsumptionState.APPLIED,
                            SpoolConsumptionState.RECONCILED,
                        )
                    ),
                ),
            )
            .execution_options(populate_existing=True)
        ).all()
    )


def receipt_accounted(
    receipt: SpoolConsumptionReceipt | None, attempt: SpoolReservationAttempt
) -> bool:
    return attempt.state == StockAttemptState.TERMINAL and _accounted(receipt, attempt)


def legacy_active(session: Session, target: str) -> set[int]:
    """Pre-upgrade physical runs have identity at most, never invented grams."""
    covered = select(SpoolReservationAttempt.job_id).where(
        SpoolReservationAttempt.selection_target == target,
        col(SpoolReservationAttempt.job_id).is_not(None),
        col(SpoolReservationAttempt.state).in_(
            (
                StockAttemptState.CLAIMED,
                StockAttemptState.COMMAND_PENDING,
            )
        ),
    )
    return set(
        session.exec(
            select(PrintJobSpool.spool_id)
            .join(PrintJob, col(PrintJob.id) == col(PrintJobSpool.print_job_id))
            .where(
                PrintJob.spool_selection_target == target,
                PrintJobSpool.role == PrintSpoolRole.PLANNED,
                col(PrintJob.id).not_in(covered),
                (
                    col(PrintJob.state).in_(
                        (
                            PrintJobState.STARTED,
                            PrintJobState.PRINTING,
                            PrintJobState.PAUSED,
                        )
                    )
                    | (PrintJob.error == DISPATCH_OUTCOME_UNKNOWN)
                    | (
                        (col(PrintJob.state) == PrintJobState.UPLOADING)
                        & col(PrintJob.start_requested_at).is_not(None)
                    )
                ),
            )
        ).all()
    )


@dataclass(frozen=True)
class AttemptHolds:
    """What unsettled attempts still claim from each spool of one inventory."""

    grams: dict[int, Decimal]
    uncertain: set[int]
    involved: set[int]


def attempt_holds(
    session: Session, target: str, *, exclude_attempt: int | None = None
) -> AttemptHolds:
    grams: dict[int, Decimal] = defaultdict(Decimal)
    uncertain = legacy_active(session, target)
    involved = set(uncertain)
    for attempt, receipt in attempt_rows(session, target):
        if (
            exclude_attempt is not None and attempt.id == exclude_attempt
        ) or receipt_accounted(receipt, attempt):
            continue
        for key, demand in attempt.demands_g.items():
            spool_id = int(key)
            involved.add(spool_id)
            if demand is not None:
                grams[spool_id] += Decimal(demand)
            if attempt.state != StockAttemptState.CLAIMED or demand is None:
                uncertain.add(spool_id)
    return AttemptHolds(grams, uncertain, involved)


@dataclass(frozen=True)
class CommittedStock:
    """Grams a new print cannot count on, without contacting the inventory.

    ``uncertain`` spools carry a claim whose size or outcome is not known, so
    no amount can be promised from them.
    """

    grams: dict[int, Decimal]
    uncertain: frozenset[int]
    margin: Decimal

    def free(self, spool_id: int, remaining: Decimal) -> Decimal | None:
        if spool_id in self.uncertain:
            return None
        return max(_ZERO, remaining - self.grams.get(spool_id, _ZERO) - self.margin)


def committed_stock(session: Session, target: str, margin: Decimal) -> CommittedStock:
    """Every queued plan counts, whether or not its reservation was granted."""
    holds = attempt_holds(session, target)
    grams, uncertain = holds.grams, holds.uncertain
    candidates = [plan.candidate for plan in queue_plans(session, target)]
    evidence = load_evidence(session, candidates)
    for candidate in candidates:
        plate = evidence.get((candidate.file_id, candidate.plate_index))
        demand = resolve_demand(plate, candidate.plan) if plate else None
        planned = {entry.spool.spool_id for entry in candidate.plan}
        if not isinstance(demand, PlateDemand):
            uncertain |= planned
            continue
        for spool_id, needed in demand.grams.items():
            grams[spool_id] += needed
        uncertain |= planned - demand.grams.keys()
    return CommittedStock(grams, frozenset(uncertain), margin)


@dataclass
class Allocation:
    observation: StockObservation
    margin: Decimal
    pending: dict[int, Decimal]
    uncertain: set[int]
    stale: set[int]
    current: bool
    involved: set[int]

    @classmethod
    def load(
        cls,
        session: Session,
        observation: StockObservation,
        row: SpoolReservationSettings,
        *,
        exclude_attempt: int | None = None,
    ) -> Allocation:
        current = (
            observation.fresh_until is not None
            and utcnow() <= observation.fresh_until
            and (
                observation.ticket == row.last_observation
                or (
                    observation.digest is not None
                    and observation.digest == row.observation_digest
                )
            )
        )
        target = observation.selection_target
        holds = attempt_holds(session, target, exclude_attempt=exclude_attempt)
        stale = set(
            session.exec(
                select(SpoolReservationFence.spool_id).where(
                    SpoolReservationFence.selection_target == target,
                    SpoolReservationFence.invalidated >= observation.ticket,
                )
            ).all()
        )
        return cls(
            observation,
            Decimal(row.margin_g),
            holds.grams,
            holds.uncertain,
            stale,
            current,
            holds.involved,
        )

    def balance(self, spool_id: int) -> StockBalance:
        roll = self.observation.spools.get(spool_id)
        observed = (
            roll.observed_g
            if roll and self.current and spool_id not in self.stale
            else None
        )
        reserved = self.pending.get(spool_id, _ZERO)
        free = (
            max(_ZERO, observed - reserved - self.margin)
            if observed is not None
            and self.current
            and spool_id not in self.stale
            and spool_id not in self.uncertain
            else None
        )
        return StockBalance(
            self.observation.selection_target,
            spool_id,
            observed,
            reserved,
            self.margin,
            free,
        )

    def decide(
        self,
        candidate: StockCandidate,
        evidence: PlateEvidence | None,
        identities: Identities,
    ) -> StockDecision:
        spool_ids = sorted({entry.spool.spool_id for entry in candidate.plan})
        self.involved.update(spool_ids)
        balances = tuple(self.balance(spool_id) for spool_id in spool_ids)
        if feed_mapping_conflicts(candidate.plan, candidate.feed_slots):
            return StockDecision(StockReason.SELECTION_CHANGED, balances)
        demand = (
            resolve_demand(evidence, candidate.plan)
            if evidence
            else StockReason.DEMAND_UNKNOWN
        )
        if isinstance(demand, StockReason):
            return StockDecision(demand, balances)
        known = demand.grams
        if demand.has_unknown_grams:
            reason = StockReason.DEMAND_UNKNOWN
        elif not self.observation.available:
            reason = StockReason.UNAVAILABLE
        elif not self.current or any(spool_id in self.stale for spool_id in spool_ids):
            reason = StockReason.OBSERVATION_STALE
        elif any(spool_id in self.uncertain for spool_id in spool_ids):
            reason = StockReason.ACCOUNTING_PENDING
        elif (
            not identities
            or verified_identities(candidate.plan, self.observation) != identities
        ):
            reason = StockReason.SELECTION_CHANGED
        elif any(
            material is not None
            and material != self.observation.spools[spool_id].material
            or color is not None
            and color != self.observation.spools[spool_id].color_hex
            for spool_id, needs in demand.requirements.items()
            for material, color in needs
        ):
            reason = StockReason.SELECTION_CHANGED
        elif any(balance.free_g is None for balance in balances):
            reason = StockReason.UNAVAILABLE
        else:
            shortages = tuple(
                StockShortage(
                    balance,
                    known[balance.spool_id],
                    known[balance.spool_id] - balance.free_g,
                )
                for balance in balances
                if balance.free_g is not None
                and known[balance.spool_id] > balance.free_g
            )
            return StockDecision(
                StockReason.SHORTAGE if shortages else None,
                balances,
                shortages,
                required_g=known,
            )
        return StockDecision(reason, balances, required_g=known)

    def grant(self, decision: StockDecision) -> None:
        for spool_id, grams in decision.required_g.items():
            self.pending[spool_id] += grams

    def alternatives(
        self, candidate: StockCandidate, decision: StockDecision
    ) -> StockDecision:
        if len(decision.shortages) != 1:
            return decision
        shortage = decision.shortages[0]
        original_id = shortage.balance.spool_id
        original = self.observation.spools.get(original_id)
        if original is None:
            return decision
        matches: list[StockAlternative] = []
        for spool_id, roll in sorted(self.observation.spools.items()):
            if (
                spool_id == original_id
                or roll.location is None
                or roll.material is None
                or roll.filament_id is None
                or roll.material != original.material
                or (
                    roll.color_hex != original.color_hex
                    or (
                        original.color_hex is None
                        and roll.filament_id != original.filament_id
                    )
                )
            ):
                continue
            if feed_mapping_conflicts(
                candidate.plan,
                candidate.feed_slots,
                replacement=(original_id, spool_id),
            ):
                continue
            needs = {
                key: grams
                for key, grams in decision.required_g.items()
                if key != original_id
            }
            needs[spool_id] = needs.get(spool_id, _ZERO) + shortage.required_g
            if all(
                (balance := self.balance(key)).free_g is not None
                and balance.free_g >= grams
                for key, grams in needs.items()
            ):
                matches.append(
                    StockAlternative(
                        self.observation.selection_target,
                        spool_id,
                        roll.filament_id,
                        roll.material,
                        roll.color_hex,
                        roll.name,
                        roll.location,
                        self.balance(spool_id),
                    )
                )
        return (
            replace(decision, alternatives={original_id: tuple(matches)})
            if matches
            else decision
        )
