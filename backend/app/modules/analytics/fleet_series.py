"""Read utilization and state history for the administrative fleet dashboard."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlmodel import Session, col, select

from app.db.models import Printer
from app.db.scopes import live
from app.modules.analytics.configuration import (
    AnalyticsUnavailableReason,
    analytics_configuration,
)
from app.modules.analytics.duckdb_state_intervals import (
    PrinterStateInterval,
    StateIntervalRange,
    read_bucketed_utilization,
    read_fleet_state_intervals,
)
from app.modules.analytics.generation import needs_rebuild
from app.modules.analytics.reads import MonthlyAnalyticsUnavailable
from app.modules.analytics.series_window import SeriesStep, SeriesWindow


class FleetPeriod(StrEnum):
    DAY = "24h"
    WEEK = "7d"


@dataclass(frozen=True)
class UtilizationCell:
    printing_seconds: float
    available_seconds: float
    rate: float | None


@dataclass(frozen=True)
class FleetPrinterHistory:
    printer_id: int
    name: str
    utilization: list[UtilizationCell]
    state: list[PrinterStateInterval]


@dataclass(frozen=True)
class FleetHistory:
    starts_at: datetime
    ends_at: datetime
    t: list[datetime]
    rows: list[FleetPrinterHistory]


def read_fleet_history(
    session: Session, start: datetime, end: datetime, timezone: str, period: FleetPeriod
) -> FleetHistory | MonthlyAnalyticsUnavailable:
    config = analytics_configuration()
    if isinstance(config, AnalyticsUnavailableReason):
        return MonthlyAnalyticsUnavailable(reason=config)
    if needs_rebuild(session, config):
        return MonthlyAnalyticsUnavailable(reason=AnalyticsUnavailableReason.REBUILDING)

    from app.modules.analytics.duckdb_projection import connect

    step = SeriesStep.HOUR if period is FleetPeriod.DAY else SeriesStep.DAY
    window = SeriesWindow.plan(start, end, timezone, step, manual_limits=False)
    bounds = tuple((point.starts_at, point.ends_at) for point in window.buckets)
    printers = [
        (id_, name)
        for id_, name in session.exec(
            select(Printer.id, Printer.name)
            .where(live(Printer))
            .order_by(col(Printer.name), col(Printer.id))
        )
        if id_ is not None
    ]
    printer_ids = tuple(id_ for id_, _ in printers)
    with connect(config.path) as engine:
        engine.begin()
        values = read_bucketed_utilization(engine, printer_ids, bounds)
        states = read_fleet_state_intervals(
            engine, printer_ids, StateIntervalRange(start, end)
        )
        engine.commit()

    by_printer: dict[int, list[PrinterStateInterval]] = {}
    for state in states:
        by_printer.setdefault(state.printer_id, []).append(state)
    rows = []
    for id_, name in printers:
        cells = []
        for lower, _ in bounds:
            printing, available = values.get((id_, lower), (0, 0))
            cells.append(
                UtilizationCell(
                    printing / 1e6,
                    available / 1e6,
                    printing / available if available else None,
                )
            )
        rows.append(FleetPrinterHistory(id_, name, cells, by_printer.get(id_, [])))
    return FleetHistory(start, end, [point.at for point in window.buckets], rows)
