"""The Statistics panels, computed from the terminal prints of one window.

Nothing here reads the database. Each panel is a grouping of the same rows, so
the transactional source and the analytics projection produce the same answer.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Hashable, Iterable
from dataclasses import dataclass

from app.core.time import ensure_utc
from app.db.models import PrintJobState
from app.modules.analytics.print_facts import DashboardPrint
from app.schemas.models import (
    CollectionStatRead,
    FilamentStatRead,
    ModelStatRead,
    PrintDataCoverageRead,
    PrinterFailuresRead,
    PrinterFilamentStatRead,
    PrinterStatRead,
    TimeBucketRead,
)

_RANKED = 10


@dataclass(slots=True)
class PrintTally:
    """What a set of completed prints used. An amount nobody recorded is None."""

    print_count: int = 0
    print_time_s: int = 0
    filament_prints: int = 0
    filament_sum: float = 0.0
    cost_prints: int = 0
    cost_sum: float = 0.0

    def add(self, item: DashboardPrint) -> None:
        self.print_count += 1
        duration = _print_time_s(item)
        if duration is not None:
            self.print_time_s += duration
        if item.filament_g is not None:
            self.filament_prints += 1
            self.filament_sum += item.filament_g
        if item.cost is not None:
            self.cost_prints += 1
            self.cost_sum += item.cost

    @property
    def filament_g(self) -> float | None:
        return round(self.filament_sum, 2) if self.filament_prints else None

    @property
    def avg_filament_g(self) -> float | None:
        if not self.filament_prints:
            return None
        return round(self.filament_sum / self.filament_prints, 2)

    @property
    def cost(self) -> float | None:
        return round(self.cost_sum, 4) if self.cost_prints else None


def _print_time_s(item: DashboardPrint) -> int | None:
    """The recorded duration, or the slicer's estimate when none was recorded."""
    if item.actual_duration_s is not None:
        return item.actual_duration_s
    return item.estimated_time_s


def _tallied[K: Hashable](
    keyed: Iterable[tuple[K, DashboardPrint]],
) -> dict[K, PrintTally]:
    """One tally per key, in the order each key first appears."""
    tallies: defaultdict[K, PrintTally] = defaultdict(PrintTally)
    for key, item in keyed:
        tallies[key].add(item)
    return tallies


def _ranked[K](
    tallies: dict[K, PrintTally], amount: Callable[[PrintTally], float]
) -> list[tuple[K, PrintTally]]:
    """The largest tallies. Equal ones keep the order they first appeared in."""
    return sorted(tallies.items(), key=lambda entry: amount(entry[1]), reverse=True)[
        :_RANKED
    ]


def _print_count(tally: PrintTally) -> int:
    return tally.print_count


def tally_prints(completed: Iterable[DashboardPrint]) -> PrintTally:
    tally = PrintTally()
    for item in completed:
        tally.add(item)
    return tally


def _collection(item: DashboardPrint) -> tuple[int | None, str, str | None]:
    if item.collection_id is None:
        return None, "Uncategorized", None
    assert item.collection_name is not None
    return item.collection_id, item.collection_name, item.collection_path


def top_collections(completed: Iterable[DashboardPrint]) -> list[CollectionStatRead]:
    """Collections by prints. Models outside every collection count as one."""
    tallies = _tallied((_collection(item), item) for item in completed)
    return [
        CollectionStatRead(
            collection_id=collection_id,
            name=name,
            path=path,
            print_count=tally.print_count,
            total_cost=tally.cost,
        )
        for (collection_id, name, path), tally in _ranked(tallies, _print_count)
    ]


def top_filaments(completed: Iterable[DashboardPrint]) -> list[FilamentStatRead]:
    tallies = _tallied(
        ((item.material_type, item.material_brand), item) for item in completed
    )
    return [
        FilamentStatRead(
            material_type=material,
            material_brand=brand,
            print_count=tally.print_count,
            total_g=tally.filament_g,
            total_cost=tally.cost,
        )
        for (material, brand), tally in _ranked(tallies, _print_count)
    ]


def top_models(completed: Iterable[DashboardPrint]) -> list[ModelStatRead]:
    """Models by prints. The internal Model of unattributed prints has no name."""
    tallies = _tallied(
        ((item.model_id, item.model_name), item)
        for item in completed
        if item.model_name is not None
    )
    return [
        ModelStatRead(
            model_id=model_id,
            name=name,
            print_count=tally.print_count,
            total_g=tally.filament_g,
        )
        for (model_id, name), tally in _ranked(tallies, _print_count)
    ]


def top_printers(completed: Iterable[DashboardPrint]) -> list[PrinterStatRead]:
    """Printers by time spent. Prints without a registered printer count as one."""
    tallies = _tallied(
        ((item.printer_id, item.registered_printer_name), item) for item in completed
    )
    return [
        PrinterStatRead(
            printer_id=printer_id,
            name=name or "Unassigned / manual",
            print_count=tally.print_count,
            print_time_s=tally.print_time_s,
        )
        for (printer_id, name), tally in _ranked(
            tallies, lambda tally: tally.print_time_s
        )
    ]


def printer_filaments(
    completed: Iterable[DashboardPrint],
) -> list[PrinterFilamentStatRead]:
    """Filament by printer and material, from the prints with a known amount."""
    tallies = _tallied(
        (
            (
                item.printer_id,
                item.printer_name,
                item.material_type,
                item.material_brand,
            ),
            item,
        )
        for item in completed
        if item.filament_g is not None
    )
    return [
        PrinterFilamentStatRead(
            printer_id=printer_id,
            printer_name=printer_name,
            material_type=material,
            material_brand=brand,
            print_count=tally.print_count,
            total_g=round(tally.filament_sum, 2),
        )
        for (printer_id, printer_name, material, brand), tally in _ranked(
            tallies, lambda tally: tally.filament_sum
        )
    ]


def cost_over_time(
    completed: Iterable[DashboardPrint], *, monthly: bool
) -> list[TimeBucketRead]:
    """Use per UTC day, or per UTC month, in calendar order."""
    pattern = "%Y-%m" if monthly else "%Y-%m-%d"
    tallies = _tallied(
        (ensure_utc(item.occurred_at).strftime(pattern), item) for item in completed
    )
    return [
        TimeBucketRead(
            bucket=bucket,
            cost=tallies[bucket].cost,
            filament_g=tallies[bucket].filament_g,
            print_count=tallies[bucket].print_count,
        )
        for bucket in sorted(tallies)
    ]


def printer_failures(terminal: Iterable[DashboardPrint]) -> list[PrinterFailuresRead]:
    """Printers with failed prints, worst first, beside what they completed."""
    outcomes: defaultdict[tuple[int | None, str | None], Counter[PrintJobState]] = (
        defaultdict(Counter)
    )
    for item in terminal:
        outcomes[item.printer_id, item.printer_name][item.state] += 1
    return sorted(
        (
            PrinterFailuresRead(
                printer_id=printer_id,
                name=name,
                failed=counts[PrintJobState.FAILED],
                completed=counts[PrintJobState.COMPLETED],
            )
            for (printer_id, name), counts in outcomes.items()
            if counts[PrintJobState.FAILED]
        ),
        key=lambda item: (
            -item.failed,
            item.printer_id if item.printer_id is not None else 0,
            item.name is None,
            item.name,
        ),
    )[:_RANKED]


def data_coverage(completed: Iterable[DashboardPrint]) -> PrintDataCoverageRead:
    """How many prints were measured, and how many only have the slicer's estimate."""
    counts: Counter[str] = Counter()
    for item in completed:
        if item.actual_duration_s is not None:
            counts["recorded_time"] += 1
        elif item.estimated_time_s is not None:
            counts["slicer_time"] += 1
        if item.filament_used_g is not None:
            counts["recorded_filament"] += 1
        elif item.filament_g is not None:
            counts["slicer_filament"] += 1
        if item.cost is not None:
            counts["known_cost"] += 1
    return PrintDataCoverageRead(
        recorded_time=counts["recorded_time"],
        slicer_time=counts["slicer_time"],
        recorded_filament=counts["recorded_filament"],
        slicer_filament=counts["slicer_filament"],
        known_cost=counts["known_cost"],
    )
