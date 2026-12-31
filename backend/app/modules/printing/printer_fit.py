"""Whether one print fits one printer, from the facts routing has just read."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field

from printstash_core.printers import PrintArtifactFormat
from sqlmodel import Session

from app.db.models import (
    ArtifactMaterialRequirement,
    CompatibilityPolicy,
    FeedHoldReason,
    FilePlateMaterialRequirement,
    MaterialSlotState,
    MaterialSource,
    Printer,
    PrinterMaterialSlot,
    PrinterProvider,
    PrinterStatus,
    PrinterTool,
    PrintJob,
    PrintJobFeedAssignment,
    RoutingStrategy,
)
from app.modules.printing import feed_assignments, materials, spool_reservations
from app.modules.printing.feed_fit import Feed, FeedFit, Need, fit_requirements
from app.modules.printing.printer_names import FleetMachines, MachineFit


@dataclass(frozen=True)
class RoutingSnapshot:
    printers: tuple[Printer, ...]
    active_maintenance_ids: frozenset[int]
    active_counts: dict[int, int]
    pending_release_ids: frozenset[int]
    slots_by_printer: dict[int, tuple[PrinterMaterialSlot, ...]]
    tools_by_printer: dict[int, tuple[PrinterTool, ...]]
    requirements_by_file: dict[int, tuple[ArtifactMaterialRequirement, ...]]
    nozzle_by_file: dict[int, float | None]
    dispatching_printer_ids: frozenset[int] = frozenset()
    kept_ids: frozenset[int] = frozenset()
    requirements_by_plate: dict[tuple[int, int], list[FilePlateMaterialRequirement]] = (
        dataclass_field(default_factory=dict)
    )
    artifact_formats_by_file: dict[int, PrintArtifactFormat] = dataclass_field(
        default_factory=dict
    )
    machine_by_file: dict[int, str | None] = dataclass_field(default_factory=dict)
    machines: FleetMachines = dataclass_field(default_factory=FleetMachines)

    def machine_fit(self, printer_id: int | None, file_id: int | None) -> MachineFit:
        if file_id is None or printer_id is None:
            return MachineFit.UNKNOWN
        return self.machines.fit(self.machine_by_file.get(file_id), printer_id)

    def requirements(
        self, file_id: int, plate_index: int | None
    ) -> Sequence[ArtifactMaterialRequirement | FilePlateMaterialRequirement]:
        if plate_index is None:
            return self.requirements_by_file.get(file_id, ())
        return self.requirements_by_plate.get((file_id, plate_index), ())


def _reports_now(printer: Printer) -> bool:
    return printer.provider_material_sync_enabled and printer.status not in {
        PrinterStatus.UNKNOWN,
        PrinterStatus.OFFLINE,
    }


def effective_physical_slots(
    printer: Printer, rows: Iterable[PrinterMaterialSlot]
) -> list[PrinterMaterialSlot]:
    """The feeds to believe: a current AMS report replaces the manual entry.

    A Moonraker spool number describes external tracking. Even when a legacy
    row carries catalog fields, it cannot establish a physical feed. A QIDI
    Box slot proves occupancy only, and its spool_id holds FilaMan's number.
    """
    provider_current = _reports_now(printer)
    physical = [
        row
        for row in rows
        if row.source == MaterialSource.MANUAL
        or (
            row.source == MaterialSource.BAMBU_AMS
            and provider_current
            and row.observed_at is not None
        )
    ]
    provider_keys = {
        row.slot_key for row in physical if row.source == MaterialSource.BAMBU_AMS
    }
    return [
        row
        for row in physical
        if row.source != MaterialSource.MANUAL or row.slot_key not in provider_keys
    ]


def reported_station_slots(
    printer: Printer, rows: Iterable[PrinterMaterialSlot]
) -> list[PrinterMaterialSlot]:
    """What a station says it holds now: to show, never to match a print."""
    if not _reports_now(printer):
        return []
    return [
        row
        for row in rows
        if row.source in materials.STATION_SOURCES and row.observed_at is not None
    ]


def effective_tools(printer: Printer, rows: Iterable[PrinterTool]) -> list[PrinterTool]:
    """The tools to believe: a current provider report replaces the manual entry."""
    provider_current = _reports_now(printer)
    known = [
        row
        for row in rows
        if row.source == MaterialSource.MANUAL
        or (provider_current and row.observed_at is not None)
    ]
    provider_keys = {
        row.tool_key for row in known if row.source != MaterialSource.MANUAL
    }
    return [
        row
        for row in known
        if row.source != MaterialSource.MANUAL or row.tool_key not in provider_keys
    ]


def compatibility_rank(
    printer: Printer,
    file_id: int | None,
    snapshot: RoutingSnapshot | None,
    plate_index: int | None = None,
) -> int:
    """Return 0 compatible, 1 unknown, 2 known mismatch."""

    if file_id is None or snapshot is None or printer.id is None:
        return 1
    requirements = snapshot.requirements(file_id, plate_index)
    if plate_index is not None and not requirements:
        return 1
    required = {
        row.material_type.strip().casefold()
        for row in requirements
        if row.material_type and row.material_type.strip()
    }
    nozzle = snapshot.nozzle_by_file.get(file_id)
    if not required and nozzle is None:
        return 1
    rows = snapshot.slots_by_printer.get(int(printer.id), ())
    effective = effective_physical_slots(printer, rows)
    explicit = [row for row in effective if row.state != MaterialSlotState.UNKNOWN]
    has_unknown = any(row.state == MaterialSlotState.UNKNOWN for row in effective)
    has_incomplete_loaded = any(
        row.state == MaterialSlotState.LOADED and not row.material_type
        for row in effective
    )
    feed_fit = fit_requirements(
        [
            Need(row.tool_index, row.material_type, row.color_hex)
            for row in requirements
            if row.material_type and row.material_type.strip()
        ],
        [
            Feed(row.material_type, row.color_hex, row.tool_key)
            for row in effective
            if row.state == MaterialSlotState.LOADED
            and row.material_type
            and row.material_type.strip()
        ],
    )
    short = bool(feed_fit.short_types)
    if (
        required
        and explicit
        and not has_unknown
        and not has_incomplete_loaded
        and short
    ):
        return 2
    if required and (not explicit or short):
        return 1
    if feed_fit.fit == FeedFit.UNMAPPED:
        return 1
    if nozzle is not None:
        tool_rows = snapshot.tools_by_printer.get(int(printer.id), ())
        nozzles = [
            row.nozzle_diameter_mm
            for row in effective_tools(printer, tool_rows)
            if row.nozzle_diameter_mm is not None
        ]
        if not nozzles:
            return 1
        if not any(abs(value - nozzle) <= 0.01 for value in nozzles):
            return 2
    return 0


def accepted_mismatches(
    session: Session, candidates: Iterable[PrintJob]
) -> dict[int, str]:
    """What people confirmed for the printer they chose, by job."""
    return spool_reservations.saved_confirmations(
        session,
        {
            job.id
            for job in candidates
            if job.id is not None
            and job.routing_strategy == RoutingStrategy.MANUAL
            and job.compatibility_policy == CompatibilityPolicy.ALLOW_MISMATCH
        },
    )


@dataclass(frozen=True)
class PrintFit:
    """One print held against each printer routing considers.

    ``confirmation`` is the evidence of a mismatch a person accepted. Only it
    lets a file sliced for another machine through, and only to the printer it
    was given for.
    """

    session: Session
    snapshot: RoutingSnapshot | None
    file_id: int | None
    plate_index: int | None
    policy: CompatibilityPolicy
    confirmation: str | None = None
    assignments: Sequence[PrintJobFeedAssignment] = ()

    def rank(self, printer: Printer) -> int:
        return compatibility_rank(
            printer, self.file_id, self.snapshot, self.plate_index
        )

    def machine(self, printer: Printer) -> MachineFit:
        if self.snapshot is None:
            return MachineFit.UNKNOWN
        return self.snapshot.machine_fit(printer.id, self.file_id)

    def mismatched(self, printer: Printer) -> bool:
        """Whether a material or nozzle that differs rules the printer out."""
        return self.policy == CompatibilityPolicy.SAFE and self.rank(printer) == 2

    def needs_confirmation(self, printer: Printer) -> bool:
        return (
            self.machine(printer) is MachineFit.OTHER and not self._accepted(printer)
        ) or self.mismatched(printer)

    def _accepted(self, printer: Printer) -> bool:
        if (
            self.policy != CompatibilityPolicy.ALLOW_MISMATCH
            or self.confirmation is None
        ):
            return False
        assert self.snapshot is not None and self.file_id is not None
        assert printer.id is not None
        try:
            fit = materials.compatibility_for_printer(
                self.session,
                self.file_id,
                printer.id,
                self.plate_index,
                self.snapshot.machines,
            )
        except materials.MaterialStateError:
            return False
        return fit.compatibility_confirmation == self.confirmation

    def station_reason(self, printer: Printer) -> FeedHoldReason | None:
        """Why a station that picks its own slots cannot be sent this file."""
        if self.snapshot is None or self.file_id is None or printer.id is None:
            return None
        if not _reports_now(printer) or not any(
            row.source in feed_assignments.UNDIRECTED_SOURCES
            and row.observed_at is not None
            for row in self.snapshot.slots_by_printer.get(printer.id, ())
        ):
            return None
        return feed_assignments.undirected_station_reason(
            len(self.snapshot.requirements(self.file_id, self.plate_index))
        )

    def feed_reason(self, printer: Printer) -> FeedHoldReason | None:
        """Why the printer cannot be told which slot feeds each filament."""
        if reason := self.station_reason(printer):
            return reason
        if self.snapshot is None or self.plate_index is None or self.file_id is None:
            return None
        if printer.provider != PrinterProvider.BAMBU_LAN or printer.id is None:
            return None
        slots = {
            row.slot_key: row
            for row in self.snapshot.slots_by_printer.get(printer.id, ())
            if row.source == MaterialSource.BAMBU_AMS
            and row.observed_at is not None
            and printer.provider_material_sync_enabled
        }
        if self.assignments:
            if not slots:
                return FeedHoldReason.STATE_UNKNOWN
            for selection in self.assignments:
                if reason := feed_assignments.selection_reason(selection, slots):
                    return reason
            return None
        needs = self.snapshot.requirements(self.file_id, self.plate_index)
        return feed_assignments.unassigned_reason(slots, len(needs))
