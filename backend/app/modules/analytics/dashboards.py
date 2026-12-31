"""Personal Statistics dashboards: named arrangements of panels, one owner each.

A panel only describes what to read. The Statistics catalog and cost reports
authorize their own reads at view time. A dashboard stores only the layout and
its read configuration.
"""

from __future__ import annotations

import json
from enum import StrEnum
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import StatisticsDashboard, StatisticsOverview
from app.modules.analytics.metric_catalog import (
    METRICS,
    CalendarGrain,
    MetricFilter,
    MetricKind,
    SortDirection,
)
from app.schemas.cost_reports import MAX_DAYS
from app.schemas.expenses import CurrencyCode
from app.schemas.instants import UtcInstant, VersionInstant

# The Overview renders every panel at once, so it stays small. A dashboard
# pages its panels on screen, so only one page reads at a time and it can
# hold the whole catalog.
MAX_PANELS = 24
MAX_DASHBOARD_PANELS = 60


class DashboardMeasure(StrEnum):
    """What a trend or a figure counts."""

    COMPLETED_PRINTS = "completed_prints"
    FAILED_PRINTS = "failed_prints"
    SUCCESS_RATE = "success_rate"
    PRINT_HOURS = "print_hours"
    FILAMENT_KG = "filament_kg"
    PRINT_COST = "print_cost"


class PrinterMeasure(StrEnum):
    """The measures the catalog totals per printer; print hours are not among them."""

    COMPLETED_PRINTS = "completed_prints"
    FAILED_PRINTS = "failed_prints"
    SUCCESS_RATE = "success_rate"
    FILAMENT_KG = "filament_kg"
    PRINT_COST = "print_cost"


class TrendChart(StrEnum):
    LINE = "line"
    BARS = "bars"


PanelId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")]
PrinterScope = Annotated[int | None, Field(default=None, gt=0)]
CollectionScope = Annotated[int | None, Field(default=None, gt=0)]
MaterialScope = Annotated[str | None, Field(default=None, min_length=1, max_length=64)]

# Metrics the dedicated panel kinds already draw; every other catalog metric is
# a catalog panel.
_DEDICATED = frozenset(
    (
        MetricKind.PRINT_OUTCOMES,
        MetricKind.SUCCESS_RATE,
        MetricKind.PRINT_HOURS,
        MetricKind.PRINT_FILAMENT_KG,
        MetricKind.PRINT_COST,
        MetricKind.FAILURES_BY_CATEGORY,
        MetricKind.FAILURES_BY_PRINTER,
        MetricKind.MATERIAL_CONSUMPTION,
        MetricKind.MONTHLY_PRINTER_TOTALS,
    )
)
CATALOG_PANEL_METRICS = frozenset(MetricKind) - _DEDICATED


class ListSort(StrEnum):
    VALUE = "value"
    NAME = "name"


class _PanelLayout(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: PanelId
    # Columns of the three-column dashboard grid.
    width: Literal[1, 2, 3] = 1


class _Panel(_PanelLayout):
    # Every print panel can be narrowed to one collection or material.
    collection_id: CollectionScope
    material_type: MaterialScope


class TrendPanel(_Panel):
    """One measure per calendar bucket, on every printer or on one."""

    kind: Literal["trend"]
    measure: DashboardMeasure
    step: CalendarGrain
    chart: TrendChart
    printer_id: PrinterScope


class FigurePanel(_Panel):
    """One measure over the whole period, against the period before."""

    kind: Literal["figure"]
    measure: DashboardMeasure
    printer_id: PrinterScope


class _Ranked(BaseModel):
    """A panel drawn as a ranked list, in the order its owner chose."""

    sort_by: ListSort = ListSort.VALUE
    direction: SortDirection = SortDirection.DESCENDING


class PrinterPanel(_Panel, _Ranked):
    """One measure for each printer, side by side."""

    kind: Literal["by_printer"]
    measure: PrinterMeasure


class FailureCausesPanel(_Panel, _Ranked):
    kind: Literal["failure_causes"]
    printer_id: PrinterScope


class MaterialsPanel(_Panel, _Ranked):
    kind: Literal["materials"]
    printer_id: PrinterScope


class SummaryPanel(_Panel):
    """The period's headline figures in one strip, each against the period before."""

    kind: Literal["summary"]
    printer_id: PrinterScope


class FleetPanel(_Panel):
    """Every printer against the fleet's success rate, with its daily rate."""

    kind: Literal["printers"]


class CatalogPanel(_Panel, _Ranked):
    """Any other catalog metric, read with the filters that metric supports."""

    kind: Literal["catalog"]
    metric: MetricKind
    printer_id: PrinterScope

    @model_validator(mode="after")
    def _readable(self) -> CatalogPanel:
        if self.metric not in CATALOG_PANEL_METRICS:
            raise ValueError(f"{self.metric} has its own panel kind")
        supported = METRICS[self.metric].filters
        for value, name in (
            (self.printer_id, MetricFilter.PRINTER),
            (self.collection_id, MetricFilter.COLLECTION),
            (self.material_type, MetricFilter.MATERIAL),
        ):
            if value is not None and name not in supported:
                raise ValueError(f"{self.metric} cannot be narrowed by {name}")
        return self


class CostReportMetric(StrEnum):
    ATTEMPT_ENERGY = "attempt_energy"
    MANUFACTURING = "manufacturing"
    LOSS = "loss"
    DELIVERY = "delivery"
    PERIOD_EXPENSES = "period_expenses"


class CostReportPanel(_PanelLayout):
    """A rolling, single-currency view of the administrative cost report."""

    kind: Literal["cost_report"]
    metric: CostReportMetric
    scope: Literal["global"]
    days: Annotated[int, Field(strict=True, ge=1, le=MAX_DAYS)]
    currency: CurrencyCode
    timezone: Annotated[str, Field(min_length=1, max_length=128)]

    @model_validator(mode="after")
    def _valid_timezone(self) -> CostReportPanel:
        try:
            ZoneInfo(self.timezone)
        except (ValueError, ZoneInfoNotFoundError) as error:
            raise ValueError("Invalid report timezone") from error
        return self


DashboardPanel = Annotated[
    TrendPanel
    | FigurePanel
    | SummaryPanel
    | FleetPanel
    | PrinterPanel
    | FailureCausesPanel
    | MaterialsPanel
    | CatalogPanel
    | CostReportPanel,
    Field(discriminator="kind"),
]
_PANELS = TypeAdapter(list[DashboardPanel])
DashboardName = Annotated[str, Field(min_length=1, max_length=80)]


def _distinct(panels: list[DashboardPanel]) -> list[DashboardPanel]:
    ids = [panel.id for panel in panels]
    if len(set(ids)) != len(ids):
        raise ValueError("Panel ids must be distinct")
    return panels


class DashboardCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: DashboardName
    panels: list[DashboardPanel] = Field(
        default_factory=list, max_length=MAX_DASHBOARD_PANELS
    )

    @model_validator(mode="after")
    def _panels_distinct(self) -> DashboardCreate:
        _distinct(self.panels)
        return self


class DashboardUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: DashboardName | None = None
    panels: list[DashboardPanel] | None = Field(
        default=None, max_length=MAX_DASHBOARD_PANELS
    )
    expected_updated_at: VersionInstant | None = None

    @model_validator(mode="after")
    def _panels_distinct(self) -> DashboardUpdate:
        if self.panels is not None:
            _distinct(self.panels)
        return self


class DashboardRead(BaseModel):
    id: int
    name: str
    panels: list[DashboardPanel]
    created_at: UtcInstant
    updated_at: UtcInstant


class OverviewRead(BaseModel):
    panels: list[DashboardPanel]
    # False while the user still sees the default arrangement.
    customized: bool


class OverviewUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    panels: list[DashboardPanel] = Field(max_length=MAX_PANELS)

    @model_validator(mode="after")
    def _panels_distinct(self) -> OverviewUpdate:
        _distinct(self.panels)
        return self


# The overview every user starts from: the period's figures, daily completed
# prints, why prints failed and how each printer compares with the fleet.
DEFAULT_OVERVIEW: list[DashboardPanel] = _PANELS.validate_python(
    [
        {"id": "summary", "kind": "summary", "width": 3},
        {
            "id": "completed",
            "kind": "trend",
            "measure": "completed_prints",
            "step": "day",
            "chart": "line",
            "width": 2,
        },
        {"id": "causes", "kind": "failure_causes", "width": 1},
        {"id": "printers", "kind": "printers", "width": 3},
    ]
)


class DashboardNameTaken(Exception):
    """The owner already has a dashboard with this name."""


class DashboardChanged(Exception):
    """The dashboard was saved again after the version this change started from."""


def _name(value: str) -> str:
    name = value.strip()
    if not name:
        raise ValueError("A dashboard needs a name")
    return name


def _read(row: StatisticsDashboard) -> DashboardRead:
    assert row.id is not None
    return DashboardRead(
        id=row.id,
        name=row.name,
        panels=_PANELS.validate_python(json.loads(row.panels_json)),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _dump(panels: list[DashboardPanel]) -> str:
    return _PANELS.dump_json(panels).decode()


def _owned(
    session: Session, user_id: int, dashboard_id: int
) -> StatisticsDashboard | None:
    return session.exec(
        select(StatisticsDashboard).where(
            StatisticsDashboard.id == dashboard_id,
            StatisticsDashboard.user_id == user_id,
        )
    ).first()


def _save(session: Session, row: StatisticsDashboard) -> DashboardRead:
    session.add(row)
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise DashboardNameTaken from error
    session.refresh(row)
    return _read(row)


def list_dashboards(session: Session, user_id: int) -> list[DashboardRead]:
    """The owner's dashboards in the order they made them."""
    rows = session.exec(
        select(StatisticsDashboard)
        .where(StatisticsDashboard.user_id == user_id)
        .order_by(col(StatisticsDashboard.created_at), col(StatisticsDashboard.id))
    ).all()
    return [_read(row) for row in rows]


def create_dashboard(
    session: Session, user_id: int, payload: DashboardCreate
) -> DashboardRead:
    return _save(
        session,
        StatisticsDashboard(
            user_id=user_id, name=_name(payload.name), panels_json=_dump(payload.panels)
        ),
    )


def update_dashboard(
    session: Session, user_id: int, dashboard_id: int, payload: DashboardUpdate
) -> DashboardRead | None:
    values: dict[str, object] = {"updated_at": utcnow()}
    if payload.name is not None:
        values["name"] = _name(payload.name)
    if payload.panels is not None:
        values["panels_json"] = _dump(payload.panels)
    change = update(StatisticsDashboard).where(
        col(StatisticsDashboard.id) == dashboard_id,
        col(StatisticsDashboard.user_id) == user_id,
    )
    if payload.expected_updated_at is not None:
        change = change.where(
            col(StatisticsDashboard.updated_at)
            == payload.expected_updated_at.replace(tzinfo=None)
        )
    try:
        changed = session.exec(change.values(values)).rowcount
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise DashboardNameTaken from error
    row = _owned(session, user_id, dashboard_id)
    if row is None:
        return None
    if not changed:
        raise DashboardChanged
    return _read(row)


def delete_dashboard(session: Session, user_id: int, dashboard_id: int) -> bool:
    row = _owned(session, user_id, dashboard_id)
    if row is None:
        return False
    session.delete(row)
    session.commit()
    return True


def read_overview(session: Session, user_id: int) -> OverviewRead:
    """The user's overview, or the default one when they have not changed it."""
    row = session.get(StatisticsOverview, user_id)
    if row is None:
        return OverviewRead(panels=DEFAULT_OVERVIEW, customized=False)
    return OverviewRead(
        panels=_PANELS.validate_python(json.loads(row.panels_json)), customized=True
    )


def save_overview(
    session: Session, user_id: int, payload: OverviewUpdate
) -> OverviewRead:
    row = session.get(StatisticsOverview, user_id) or StatisticsOverview(
        user_id=user_id, panels_json="[]"
    )
    row.panels_json = _dump(payload.panels)
    row.updated_at = utcnow()
    session.add(row)
    session.commit()
    return read_overview(session, user_id)


def reset_overview(session: Session, user_id: int) -> OverviewRead:
    """Forget the user's arrangement; the overview is the default again."""
    row = session.get(StatisticsOverview, user_id)
    if row is not None:
        session.delete(row)
        session.commit()
    return read_overview(session, user_id)
