"""The catalog of lanes and job definitions, and the process-wide binding.

Definitions live with the module that owns their work (``<module>/jobs.py``)
and are collected here by composition at startup. Nothing registers itself at
import time: the catalog a process runs is exactly the one bootstrap built.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import datetime

from sqlmodel import Session, col, select

from app.core.config import settings
from app.db.models import (
    Job,
    JobKind,
    JobState,
    LaneName,
    WorkLaneOverride,
    WorkPriority,
)

from .contracts import (
    DuringAdditions,
    InteractiveBacklogSource,
    JobDefinition,
    JobEngine,
    Lane,
    LaneOrder,
    LanePace,
)
from .jobs import active_job_predicate, jobs

# How many reconcile passes run at once, deployment-wide.
RECONCILE_CONCURRENCY = 4
# The upper bound ``jobs_similarity_concurrency`` accepts.
MAX_SIMILARITY_CONCURRENCY = 16


def _native_default() -> int:
    """One native process per render slot unless configured on its own."""
    if settings.jobs_derive_native_concurrency is not None:
        return settings.jobs_derive_native_concurrency
    return max(1, settings.max_render_jobs)


def _similarity_default() -> int:
    """One slot per render slot: pair verifications are native processes too.

    The lane's ceiling bounds a large host; a serial render budget (zero) still
    leaves the one slot a run's analysis needs.
    """
    if settings.jobs_similarity_concurrency is not None:
        return settings.jobs_similarity_concurrency
    return min(MAX_SIMILARITY_CONCURRENCY, max(1, settings.max_render_jobs))


def default_lanes() -> dict[LaneName, Lane]:
    """Every lane with its configured (environment) concurrency."""
    lanes = (
        Lane(
            LaneName.INGEST,
            settings.jobs_ingest_concurrency,
            pace=LanePace.INTERACTIVE,
        ),
        Lane(LaneName.DERIVE_NATIVE, _native_default(), queue_order=LaneOrder.FIFO),
        Lane(
            LaneName.DERIVE_LIGHT,
            settings.jobs_derive_light_concurrency,
            queue_order=LaneOrder.FIFO,
        ),
        Lane(
            LaneName.SIMILARITY,
            _similarity_default(),
            scope="global",
            pace=LanePace.RELAXED,
        ),
        Lane(LaneName.NETWORK, settings.jobs_network_concurrency),
        Lane(
            LaneName.NOTIFY,
            settings.jobs_notify_concurrency,
            partitioned=True,
            rate_limit=(settings.jobs_notify_rate_per_minute, 60.0),
            pace=LanePace.RELAXED,
        ),
        # Fleet routing is one fleet-wide decision: one dispatcher, anywhere.
        Lane(LaneName.PRINTING, settings.jobs_printing_concurrency, scope="global"),
        Lane(
            LaneName.MAINTENANCE,
            settings.jobs_maintenance_concurrency,
            scope="global",
            pace=LanePace.RELAXED,
        ),
        # Short scheduled upkeep, apart from the long maintenance Jobs (scans,
        # backups, audits, projection) that would otherwise hold its one slot
        # for an hour.
        Lane(
            LaneName.PERIODIC,
            settings.jobs_periodic_concurrency,
            scope="global",
            pace=LanePace.RELAXED,
        ),
        Lane(
            LaneName.SEARCH,
            settings.jobs_search_concurrency,
            scope="global",
            pace=LanePace.RELAXED,
        ),
        Lane(
            LaneName.CAPTIONS,
            settings.jobs_captions_concurrency,
            scope="global",
            pace=LanePace.RELAXED,
        ),
        Lane(
            LaneName.EXPANSION,
            settings.jobs_expansion_concurrency,
            scope="global",
            pace=LanePace.RELAXED,
        ),
        Lane(LaneName.RECONCILE, RECONCILE_CONCURRENCY, scope="global"),
    )
    return {lane.name: lane for lane in lanes}


class WorkCatalog:
    """Lanes and definitions one process knows how to run."""

    def __init__(
        self,
        definitions: Iterable[JobDefinition] = (),
        *,
        lanes: Mapping[LaneName, Lane] | None = None,
    ) -> None:
        self.lanes: dict[LaneName, Lane] = dict(
            default_lanes() if lanes is None else lanes
        )
        missing = set(LaneName) - set(self.lanes)
        if missing:
            raise ValueError(f"lanes_missing:{','.join(sorted(missing))}")
        self.definitions: dict[JobKind, JobDefinition] = {}
        for definition in definitions:
            self.add(definition)

    def add(self, definition: JobDefinition) -> None:
        if definition.lane is LaneName.RECONCILE:
            raise ValueError(f"reserved_lane:{definition.name.value}")
        if definition.name in self.definitions:
            raise ValueError(f"duplicate_job_definition:{definition.name.value}")
        if self.lanes[definition.lane].partitioned != (
            definition.partition is not None
        ):
            # A partitioned lane routes by partition and nothing else can.
            raise ValueError(f"partition_mismatch:{definition.name.value}")
        self.definitions[definition.name] = definition

    def definition(self, name: JobKind) -> JobDefinition:
        """The definition behind ``name``; a process that lacks it cannot run it."""
        try:
            return self.definitions[name]
        except KeyError:
            raise LookupError(f"unknown_job_definition:{name.value}") from None

    @property
    def additions(self) -> tuple[JobKind, ...]:
        """Definitions whose Jobs bring Models into the library."""
        return tuple(
            name for name, item in self.definitions.items() if item.adds_to_library
        )

    @property
    def held_by_additions(self) -> tuple[JobKind, ...]:
        """Definitions not nudged per change while additions are active."""
        return tuple(
            name
            for name, item in self.definitions.items()
            if item.during_additions is not DuringAdditions.RUNS
        )

    def yielding_to(self, name: JobKind) -> tuple[JobKind, ...]:
        """Definitions whose discovery waits for interactive work of ``name`` to start."""
        return tuple(
            other for other, item in self.definitions.items() if name in item.yields_to
        )

    def interactive_reserve_covers(self, session: Session, name: JobKind) -> bool:
        """Whether accepted successors cover a claim or arrival wakeup."""
        definition = self.definition(name)
        if not definition.batch_interactive_discovery:
            return False
        return jobs.has_submitted_interactive_queue(
            session, name, minimum=self.lanes[definition.lane].concurrency + 1
        )

    def interactive_waiting(
        self,
        session: Session,
        name: JobKind,
        *,
        now: datetime,
        queue_locked: bool = False,
    ) -> bool:
        """Whether interactive work still needs a lane slot or a Job."""
        waiting = (
            select(Job.id)
            .where(
                col(Job.kind) == name,
                active_job_predicate(),
                col(Job.priority) == WorkPriority.INTERACTIVE,
                col(Job.state).in_((JobState.QUEUED, JobState.INTERRUPTED)),
            )
            .limit(1)
        )
        if session.exec(waiting).first() is not None:
            return True
        source = self.definition(name).source
        if not isinstance(source, InteractiveBacklogSource):
            return False
        if source.owes_interactive(session, now=now):
            return True
        # Discovery can turn owed intent into a queued Job between the two
        # reads. A claim holding SQLite's writer already excludes that race.
        return not queue_locked and session.exec(waiting).first() is not None

    @property
    def paced_during_additions(self) -> tuple[JobKind, ...]:
        """Definitions that look for work at a pace while additions are active."""
        return tuple(
            name
            for name, item in self.definitions.items()
            if item.during_additions is DuringAdditions.PACED
        )

    def lane_for(self, definition: JobKind) -> Lane:
        return self.lanes[self.definition(definition).lane]

    def apply_overrides(self, session: Session) -> None:
        """Replace configured concurrency with administrators' runtime values."""
        defaults = default_lanes()
        overrides = {
            row.lane: row.concurrency
            for row in session.exec(select(WorkLaneOverride)).all()
        }
        for name, lane in list(self.lanes.items()):
            self.lanes[name] = replace(
                lane, concurrency=overrides.get(name, defaults[name].concurrency)
            )


_catalog: WorkCatalog | None = None
_engine: JobEngine | None = None


def bind(engine: JobEngine | None, catalog: WorkCatalog | None) -> None:
    """Bind this process's engine and catalog; ``None`` unbinds."""
    global _catalog, _engine
    _engine = engine
    _catalog = catalog


def get_catalog() -> WorkCatalog:
    if _catalog is None:
        raise RuntimeError("work_catalog_unbound")
    return _catalog


def get_engine() -> JobEngine:
    if _engine is None:
        raise RuntimeError("job_engine_unbound")
    return _engine


def bound() -> bool:
    return _engine is not None and _catalog is not None
