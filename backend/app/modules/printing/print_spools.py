"""The spools of each print attempt: the operator's plan and the printer's report.

This module is the only writer of ``print_job_spools`` and of the legacy
``PrintJob.spool_*`` columns.

A plan is what the operator chose when starting or logging an attempt: one
spool for the whole print, or one spool per G-code tool. A report is what a
printer's own history says it tracked during the run, with the provider that
tracked it. They stay separate records: a flat report does not say which tool
used which spool, and reimporting a run must never rewrite the plan.

``PrintJob.spool_*`` is the attempt's single consumption spool, read by cost,
Spoolman write-back and Statistics. It is derived from the plan here, at the
same write: a plan with exactly one distinct spool sets it, any other plan
clears it, so the measured total of a multi-spool print is never charged to
one spool. Reported spools never feed it.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy import delete
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import ArtifactMaterialRequirement, PrintJob, PrintJobSpool, User
from app.db.models import PrintSpoolRole as Role
from app.modules.media.sliced_gcode import plate_requirements
from app.modules.printing import spoolman_editing
from app.modules.printing.spool_inventory import source as inventory_source

# One spool per G-code tool, and printers report a short flat list. The bound
# keeps a malformed request or history entry from writing unbounded rows.
MAX_SPOOLS = 64
_SPOOLMAN_PROVIDER = "spoolman"


class SpoolPlanError(OperationError):
    """A requested plan that cannot describe this attempt."""

    def __init__(self, code: str) -> None:
        super().__init__(code, kind=ErrorKind.UNPROCESSABLE)


@dataclass(frozen=True)
class SpoolSnapshot:
    """A spool as the inventory described it when it was recorded."""

    spool_id: int
    spool_name: str | None
    spool_filament_id: int | None

    def __post_init__(self) -> None:
        if self.spool_id <= 0:
            raise ValueError("spool_id must be positive")


@dataclass(frozen=True)
class PlannedSpool:
    """A planned spool for one G-code tool, or for the whole print (``None``)."""

    tool_index: int | None
    spool: SpoolSnapshot


@dataclass(frozen=True)
class ReportedSpool:
    """A spool a printer-side provider tracked during a run."""

    provider: str
    spool: SpoolSnapshot


def _reported_snapshot(provider: str, spool: SpoolSnapshot) -> SpoolSnapshot:
    # Spoolman history carries no inventory identity. Legacy labels may
    # describe a different spool with the same number on another server.
    if provider == _SPOOLMAN_PROVIDER:
        return SpoolSnapshot(spool.spool_id, None, None)
    return spool


@dataclass(frozen=True)
class AttemptSpools:
    """Both records of one attempt, in their promised order.

    ``planned`` is ordered whole-print first, then by tool. ``reported`` keeps
    the order each provider reported, grouped by provider.
    """

    planned: tuple[PlannedSpool, ...]
    reported: tuple[ReportedSpool, ...]


EMPTY = AttemptSpools(planned=(), reported=())


def plan_from_legacy(
    spool_id: int | None, spool_name: str | None, spool_filament_id: int | None
) -> tuple[PlannedSpool, ...]:
    """The plan a single-spool request describes: one spool, whole print."""
    if spool_id is None:
        return ()
    if spool_id <= 0:
        raise SpoolPlanError("spool_id_invalid")
    return (
        PlannedSpool(
            tool_index=None,
            spool=SpoolSnapshot(spool_id, spool_name, spool_filament_id),
        ),
    )


def artifact_tools(
    session: Session, file_id: int, plate_index: int | None = None
) -> frozenset[int]:
    """The G-code tools the Artifact's slicer metadata declares."""
    if plate_index is not None:
        return frozenset(
            row.tool_index
            for row in plate_requirements(session, file_id, plate_index)[1]
        )
    return frozenset(
        session.exec(
            select(ArtifactMaterialRequirement.tool_index).where(
                ArtifactMaterialRequirement.file_id == file_id
            )
        ).all()
    )


def validate_plan(plan: Sequence[PlannedSpool], tools: Collection[int]) -> None:
    """Refuse a plan that does not describe one attempt of this Artifact.

    A whole-print spool stands alone. Each tool appears once and must be a
    tool the G-code declares, so a repeat cannot carry a mapping to a tool
    this revision does not have. Two tools may share a spool: slicers can map
    several filaments to one loaded spool.
    """
    if len(plan) > MAX_SPOOLS:
        raise SpoolPlanError("spool_plan_too_large")
    indexes = [entry.tool_index for entry in plan]
    if None in indexes and len(plan) > 1:
        raise SpoolPlanError("spool_plan_mixes_whole_print_and_tools")
    tool_indexes = [index for index in indexes if index is not None]
    if len(set(tool_indexes)) != len(tool_indexes):
        raise SpoolPlanError("spool_plan_duplicate_tool")
    if any(index not in tools for index in tool_indexes):
        raise SpoolPlanError("spool_plan_unknown_tool")


def check_plan(
    session: Session,
    file_id: int,
    plan: Sequence[PlannedSpool],
    plate_index: int | None = None,
) -> None:
    """Validate ``plan`` against the tools of the Artifact it will print."""
    tools = (
        artifact_tools(session, file_id, plate_index)
        if any(entry.tool_index is not None for entry in plan)
        else frozenset()
    )
    validate_plan(plan, tools)


def consumption_spool(plan: Sequence[PlannedSpool]) -> SpoolSnapshot | None:
    """The one spool a plan consumes from, when it names exactly one."""
    distinct = {entry.spool.spool_id: entry.spool for entry in plan}
    if len(distinct) != 1:
        return None
    return next(iter(distinct.values()))


@dataclass(frozen=True)
class VerifiedSpoolTarget:
    token: str


def verify_selection_target(
    session: Session,
    actor: User,
    supplied: str | None,
) -> VerifiedSpoolTarget | None:
    if supplied is None or actor.id is None:
        return None
    # Fence authority changes while allowing foreign keys to reference the actor.
    authority = session.execute(
        select(
            col(User.is_active),
            col(User.is_superuser),
            col(User.auth_version),
            col(User.deleted_at),
        )
        .where(col(User.id) == actor.id)
        .with_for_update(read=True)
    ).one_or_none()
    if (
        authority is None
        or not authority.is_active
        or not authority.is_superuser
        or authority.auth_version != actor.auth_version
        or authority.deleted_at is not None
    ):
        return None
    edit, config = spoolman_editing.read(session)
    if config is None or supplied != inventory_source.stock_target(edit, config):
        raise OperationError(
            "spool_selection_target_changed", kind=ErrorKind.PRECONDITION_FAILED
        )
    return VerifiedSpoolTarget(supplied)


def stage_plan(
    session: Session,
    job: PrintJob,
    plan: Sequence[PlannedSpool],
    *,
    selection_target: VerifiedSpoolTarget | None = None,
) -> None:
    """Record a new attempt's validated plan and its consumption spool.

    The caller validated ``plan`` for the attempt's Artifact and owns the
    transaction. ``job`` must already have an ID (flush first).
    """
    assert job.id is not None
    spool = consumption_spool(plan)
    # A repeat can reuse verified assignments for several spools. Only the
    # single-spool projection below can authorize charging the measured total.
    job.spool_selection_target = (
        selection_target.token if plan and selection_target is not None else None
    )
    job.spool_id = spool.spool_id if spool else None
    job.spool_name = spool.spool_name if spool else None
    job.spool_filament_id = spool.spool_filament_id if spool else None
    session.add(job)
    session.add_all(
        PrintJobSpool(
            print_job_id=job.id,
            role=Role.PLANNED,
            tool_index=entry.tool_index,
            spool_id=entry.spool.spool_id,
            spool_name=entry.spool.spool_name,
            spool_filament_id=entry.spool.spool_filament_id,
        )
        for entry in plan
    )


def replace_plan(
    session: Session,
    job: PrintJob,
    plan: Sequence[PlannedSpool],
    *,
    selection_target: VerifiedSpoolTarget,
) -> None:
    """Replace only the operator plan, retaining independent printer reports."""
    assert job.id is not None
    session.flush()
    session.exec(
        delete(PrintJobSpool).where(
            col(PrintJobSpool.print_job_id) == job.id,
            col(PrintJobSpool.role) == Role.PLANNED,
        )
    )
    stage_plan(session, job, plan, selection_target=selection_target)


def bind_verified_identity(
    session: Session,
    job: PrintJob,
    plan: Sequence[PlannedSpool],
    snapshots: Mapping[int, SpoolSnapshot],
) -> None:
    """Replace submitted inventory labels and filament IDs with resolved facts."""
    assert job.spool_selection_target is not None
    bound = tuple(
        PlannedSpool(entry.tool_index, snapshots[entry.spool.spool_id])
        for entry in plan
    )
    if tuple(plan) != bound:
        replace_plan(
            session,
            job,
            bound,
            selection_target=VerifiedSpoolTarget(job.spool_selection_target),
        )


def stage_reports(
    session: Session, reports: dict[int, Sequence[ReportedSpool]]
) -> None:
    """Make each attempt's stored report match what its printer reported.

    ``reports`` maps an attempt ID to its full current report. A provider
    absent from it keeps its stored rows: a history entry that no longer
    carries a provider's field is not evidence those spools were not used.
    For each provider present, rows not reported any more are removed and new
    ones added. Metadata from other providers may fill a missing label.
    Existing Spoolman metadata stays on disk and is omitted from the read.
    """
    if not reports:
        return
    stored: dict[tuple[int, str], dict[int, PrintJobSpool]] = defaultdict(dict)
    for row in session.exec(
        select(PrintJobSpool)
        .where(col(PrintJobSpool.print_job_id).in_(reports))
        .where(PrintJobSpool.role == Role.REPORTED)
    ):
        assert row.provider is not None
        stored[(row.print_job_id, row.provider)][row.spool_id] = row
    for job_id, report in reports.items():
        by_provider: dict[str, list[ReportedSpool]] = defaultdict(list)
        for entry in report:
            by_provider[entry.provider].append(entry)
        for provider, entries in by_provider.items():
            current = stored.get((job_id, provider), {})
            wanted = {
                entry.spool.spool_id: _reported_snapshot(provider, entry.spool)
                for entry in entries
            }
            for spool_id, row in current.items():
                if spool_id not in wanted:
                    session.delete(row)
            for spool_id, spool in wanted.items():
                row = current.get(spool_id)
                if row is None:
                    session.add(
                        PrintJobSpool(
                            print_job_id=job_id,
                            role=Role.REPORTED,
                            provider=provider,
                            spool_id=spool_id,
                            spool_name=spool.spool_name,
                            spool_filament_id=spool.spool_filament_id,
                        )
                    )
                elif row.spool_name is None and spool.spool_name is not None:
                    row.spool_name = spool.spool_name
                    row.spool_filament_id = spool.spool_filament_id
                    session.add(row)


def spools_for_jobs(
    session: Session, job_ids: Iterable[int]
) -> dict[int, AttemptSpools]:
    """Both records for a page of attempts, in one statement.

    An attempt with no rows is absent from the result; callers use ``EMPTY``.
    """
    ids = set(job_ids)
    if not ids:
        return {}
    planned: dict[int, list[PlannedSpool]] = defaultdict(list)
    reported: dict[int, list[ReportedSpool]] = defaultdict(list)
    rows = session.exec(
        select(PrintJobSpool)
        .where(col(PrintJobSpool.print_job_id).in_(ids))
        .order_by(
            col(PrintJobSpool.print_job_id),
            col(PrintJobSpool.role),
            col(PrintJobSpool.provider),
            col(PrintJobSpool.tool_index).is_not(None),
            col(PrintJobSpool.tool_index),
            col(PrintJobSpool.id),
        )
    )
    for row in rows:
        spool = SpoolSnapshot(row.spool_id, row.spool_name, row.spool_filament_id)
        if row.role == Role.PLANNED:
            planned[row.print_job_id].append(PlannedSpool(row.tool_index, spool))
        else:
            assert row.provider is not None
            reported[row.print_job_id].append(
                ReportedSpool(row.provider, _reported_snapshot(row.provider, spool))
            )
    return {
        job_id: AttemptSpools(
            planned=tuple(planned.get(job_id, ())),
            reported=tuple(reported.get(job_id, ())),
        )
        for job_id in planned.keys() | reported.keys()
    }
