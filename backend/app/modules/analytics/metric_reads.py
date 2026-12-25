"""Statistics catalog read port and authorization.

The caller supplies the authenticated user. Readers apply the resolved scope
before aggregation and return the shared result shapes. Statistics keeps its
transactional read path until projection parity is verified.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import IntEnum
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlmodel import Session, col

from app.db import integer_range
from app.db.models import AnalyticsFactKind, CollectionRole, File, Model, User
from app.modules.analytics.metric_catalog import (
    METRICS,
    CalendarGrain,
    MetricDefinition,
    MetricFilter,
    MetricKind,
    MetricPermission,
    MetricSource,
    MetricValueKind,
    RankingSort,
    SortDirection,
    supports_calendar,
)
from app.modules.analytics.print_facts import live_terminal_prints
from app.modules.analytics.statistics_facts import STATISTICS_TABLES
from app.modules.identity.printer_rbac import accessible_printer_ids
from app.modules.identity.rbac import accessible_collection_ids_stmt
from app.modules.library.model_views.access import accessible_live_model_ids_stmt


class WeekStart(IntEnum):
    MONDAY = 0
    TUESDAY = 1
    WEDNESDAY = 2
    THURSDAY = 3
    FRIDAY = 4
    SATURDAY = 5
    SUNDAY = 6


@dataclass(frozen=True)
class Calendar:
    grain: CalendarGrain
    timezone: str = "UTC"
    week_start: WeekStart = WeekStart.MONDAY

    def __post_init__(self):
        try:
            ZoneInfo(self.timezone)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError(f"Unknown IANA timezone {self.timezone!r}") from exc


@dataclass(frozen=True)
class MetricFilters:
    start_at: datetime | None = None
    end_at: datetime | None = None
    printer_id: int | None = None
    collection_id: int | None = None
    material_type: str | None = None
    model_id: int | None = None
    spool_filament_id: int | None = None
    slicer_name: str | None = None

    def __post_init__(self):
        for bound in (self.start_at, self.end_at):
            if bound is not None and bound.utcoffset() is None:
                raise ValueError("Period bounds must include a timezone")
        if (
            self.start_at is not None
            and self.end_at is not None
            and self.start_at.astimezone(UTC) >= self.end_at.astimezone(UTC)
        ):
            raise ValueError("Period start must precede its end")
        for reference in (
            self.printer_id,
            self.collection_id,
            self.model_id,
            self.spool_filament_id,
        ):
            if reference is not None and not integer_range.fits(reference):
                raise ValueError("Filter ids must fit a 64-bit integer")


@dataclass(frozen=True)
class Measurement:
    """A missing measurement is null and has no contributing samples."""

    value: int | float | None
    n: int


@dataclass(frozen=True)
class Rate:
    """Return components in domain units, with no quotient for zero denominator."""

    numerator: int | float
    denominator: int | float
    n: int

    @property
    def value(self) -> float | None:
        return self.numerator / self.denominator if self.denominator else None


@dataclass(frozen=True)
class MetricRow:
    """One result group with its population size and per-measure coverage."""

    keys: dict[str, date | int | str | None]
    n: int
    values: dict[str, Measurement | Rate]


@dataclass(frozen=True)
class RankingTotals:
    """The whole ranking a cut was taken from.

    *total* and *largest* describe the measure the metric ranks by, whatever
    column ordered the cut. A metric that only names its groups has neither.
    """

    groups: int
    total: int | float | None
    largest: int | float | None


@dataclass(frozen=True)
class RankedRows:
    rows: list[MetricRow]
    totals: RankingTotals


@dataclass(frozen=True)
class RankedSubjects:
    """Every ranked group's subject, in catalog order; None is the group without one."""

    ids: list[int | None]
    totals: RankingTotals


@dataclass(frozen=True)
class MeasureOrder:
    """The first *limit* groups by one measure.

    Groups without a reading come last either way and ties keep catalog order.
    """

    measure: RankingSort
    direction: SortDirection
    limit: int


class MetricStoreUnavailable(RuntimeError):
    """The selected projection cannot be opened or read."""


@dataclass(frozen=True)
class MetricProjectionObservation:
    # These are observed in the source before the read. They are advisory,
    # since projection commits and source acknowledgments are separate.
    generation: int
    pending_fact_changes: bool


@dataclass(frozen=True)
class MetricReport:
    projection: MetricProjectionObservation
    rows: list[MetricRow]


@dataclass(frozen=True)
class RankingReport:
    projection: MetricProjectionObservation
    rows: list[MetricRow]
    totals: RankingTotals


@dataclass(frozen=True)
class MetricRequest:
    kind: MetricKind
    filters: MetricFilters
    calendar: Calendar | None


@dataclass(frozen=True)
class AllFacts:
    """The authenticated superuser may read the entire projection."""


@dataclass(frozen=True)
class VisibleModel:
    id: int
    collection_id: int | None


@dataclass(frozen=True)
class VisiblePrint:
    id: int
    model_id: int
    file_id: int
    printer_id: int | None


@dataclass(frozen=True)
class VisiblePrints:
    models: tuple[VisibleModel, ...]
    jobs: tuple[VisiblePrint, ...]


@dataclass(frozen=True)
class VisibleArtifacts:
    models: tuple[VisibleModel, ...]
    ids: tuple[int, ...]


@dataclass(frozen=True)
class VisiblePrinters:
    ids: tuple[int, ...]


@dataclass(frozen=True)
class SettledCollections:
    """Current grants over a projection with no pending source changes.

    A settled projection already tombstones trashed rows and records each
    Model's current collection, so the caller's live collections, and its
    printers where the metric needs them, select exactly the visible facts.
    """

    collection_ids: tuple[int, ...]
    printer_ids: tuple[int, ...] | None


type MetricScope = (
    AllFacts | VisiblePrints | VisibleArtifacts | VisiblePrinters | SettledCollections
)


class MetricReader(Protocol):
    def read(self, request: MetricRequest, scope: MetricScope) -> list[MetricRow]:
        """Read a committed projection snapshot with scope applied before aggregation.

        Implementations may expose committed facts ahead of their source
        acknowledgment. Grant checks and the observed source generation do not
        advance the projection or wait for a particular revision.
        """
        ...

    def read_first(
        self, request: MetricRequest, scope: MetricScope, order: MeasureOrder
    ) -> RankedRows:
        """Read the first ranked groups, sorted by the store before the cut."""
        ...

    def read_subjects(
        self, request: MetricRequest, scope: MetricScope
    ) -> RankedSubjects:
        """Read which groups are ranked, without their measures."""
        ...

    def read_only(
        self, request: MetricRequest, scope: MetricScope, ids: Sequence[int | None]
    ) -> list[MetricRow]:
        """Read just the groups of *ids*, in catalog order."""
        ...


_ARTIFACT_SOURCE = next(
    table for table in STATISTICS_TABLES if table.kind is AnalyticsFactKind.ARTIFACT
)


def _utc(value: datetime) -> datetime:
    # Transactional source date columns store naive UTC.
    return value.astimezone(UTC).replace(tzinfo=None)


def _scope(
    session: Session,
    user: User,
    definition: MetricDefinition,
    filters: MetricFilters,
    settled: bool,
) -> MetricScope:
    if definition.permission is MetricPermission.PRINTER_VIEW:
        ids = accessible_printer_ids(session, user)
        if filters.printer_id is not None:
            ids.intersection_update((filters.printer_id,))
        return VisiblePrinters(tuple(sorted(ids)))
    if user.is_superuser:
        return AllFacts()
    if definition.permission is MetricPermission.SUPERUSER:
        raise PermissionError("This metric requires a superuser")
    if settled:
        printers = (
            tuple(sorted(accessible_printer_ids(session, user)))
            if definition.permission is MetricPermission.COLLECTION_AND_PRINTER_VIEW
            else None
        )
        return SettledCollections(
            tuple(
                session.exec(
                    accessible_collection_ids_stmt(session, user, CollectionRole.VIEW)
                ).all()
            ),
            printers,
        )

    # Use current Collection membership. An old generation can still contain
    # a Model's previous collection or a job/Artifact that was just trashed.
    visible = accessible_live_model_ids_stmt(session, user).add_columns(
        col(Model.collection_id)
    )
    if filters.collection_id is not None:
        visible = visible.where(col(Model.collection_id) == filters.collection_id)
    if filters.model_id is not None:
        visible = visible.where(col(Model.id) == filters.model_id)
    scopes = visible.subquery()
    models = tuple(VisibleModel(*row) for row in session.execute(visible))
    if definition.source is MetricSource.ARTIFACT:
        eligible = _ARTIFACT_SOURCE.rows().join(
            scopes, scopes.c.id == col(File.model_id)
        )
        columns = eligible.selected_columns
        if filters.start_at is not None:
            eligible = eligible.where(columns.uploaded_at >= _utc(filters.start_at))
        if filters.end_at is not None:
            eligible = eligible.where(columns.uploaded_at < _utc(filters.end_at))
        ids = tuple(session.execute(eligible.with_only_columns(columns.id)).scalars())
        return VisibleArtifacts(models, ids)

    eligible = live_terminal_prints().join(scopes, scopes.c.id == col(Model.id))
    columns = eligible.selected_columns
    if filters.printer_id is not None:
        eligible = eligible.where(columns.printer_id == filters.printer_id)
    if definition.permission is MetricPermission.COLLECTION_AND_PRINTER_VIEW:
        eligible = eligible.where(
            columns.printer_id.in_(accessible_printer_ids(session, user))
        )
    # Raw telemetry uses sample time, which can precede the terminal job's
    # occurrence. Prune on the job anchor for other print metrics only.
    if definition.source is not MetricSource.THERMAL_SAMPLES:
        if filters.start_at is not None:
            eligible = eligible.where(columns.occurred_at >= _utc(filters.start_at))
        if filters.end_at is not None:
            eligible = eligible.where(columns.occurred_at < _utc(filters.end_at))

    eligible = eligible.with_only_columns(
        columns.id,
        col(Model.id).label("model_id"),
        col(File.id).label("file_id"),
        columns.printer_id,
    )
    jobs = tuple(VisiblePrint(*row) for row in session.execute(eligible))
    return VisiblePrints(models, jobs)


def authorized_request(
    session: Session,
    user: User,
    kind: MetricKind,
    filters: MetricFilters,
    calendar: Calendar | None,
    settled: bool,
) -> tuple[MetricRequest, MetricScope]:
    """Validate one catalog request and resolve current permissions for it."""
    definition = METRICS[kind]
    if calendar is not None and not supports_calendar(kind):
        raise ValueError("This metric has no calendar series")
    if calendar is None and definition.default_grain is not None:
        calendar = Calendar(definition.default_grain)
    if kind is MetricKind.SINCE_MAINTENANCE and filters.end_at is None:
        raise ValueError("Maintenance requires an explicit period end")
    if kind is MetricKind.PRINTER_UTILIZATION and (
        filters.start_at is None or filters.end_at is None
    ):
        raise ValueError("Printer utilization requires both period bounds")

    for kind_filter in MetricFilter:
        if kind_filter is MetricFilter.PERIOD:
            continue
        if (
            getattr(filters, kind_filter.value) is not None
            and kind_filter not in definition.filters
        ):
            raise ValueError(f"This metric does not support {kind_filter.value}")
    scope = _scope(session, user, definition, filters, settled)
    return MetricRequest(kind, filters, calendar), scope


def read_metric(
    reader: MetricReader,
    session: Session,
    user: User,
    kind: MetricKind,
    filters: MetricFilters = MetricFilters(),
    *,
    calendar: Calendar | None = None,
    settled: bool = False,
) -> list[MetricRow]:
    """Validate one catalog request and resolve current permissions before reading.

    Pass *settled* only when the projection had no pending source changes; the
    caller must read again unsettled if that stops being true during the read.
    """
    request, scope = authorized_request(session, user, kind, filters, calendar, settled)
    return checked_rows(request, reader.read(request, scope))


def checked_rows(request: MetricRequest, rows: list[MetricRow]) -> list[MetricRow]:
    """Refuse rows whose keys or measures differ from the catalog's declaration."""
    kind = request.kind
    definition = METRICS[kind]
    keys = set(definition.keys)
    if request.calendar is not None:
        keys.add("bucket")
    for row in rows:
        if row.keys.keys() != keys or row.values.keys() != definition.outputs.keys():
            raise ValueError(f"{kind} reader returned unexpected keys or measures")
        for name, value in row.values.items():
            value_kind = (
                MetricValueKind.RATE
                if isinstance(value, Rate)
                else MetricValueKind.MEASUREMENT
            )
            if value_kind is not definition.outputs[name]:
                raise ValueError(
                    f"{kind} reader returned the wrong value shape for {name}"
                )
    return rows
