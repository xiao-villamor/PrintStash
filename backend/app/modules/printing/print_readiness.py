"""Which sliced toolpaths a free printer can start with what it has loaded.

Compatibility itself belongs to ``materials`` and ``feed_fit``; reserved grams
belong to ``spool_reservations``. This module adds the facts a start also needs
(machine, print time, filament left) and says which of them are unknown.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from math import isfinite

from printstash_core.gcode import declared_print_artifact_format
from printstash_core.printers import PrintArtifactFormat
from sqlmodel import Session, col, select

from app.core.time import utcnow
from app.db.models import (
    ArtifactMaterialRequirement,
    File,
    FilePlate,
    FilePlateMaterialRequirement,
    FileRevisionStatus,
    FileType,
    MaterialSlotState,
    Metadata,
    Printer,
    PrinterProfile,
)
from app.db.scopes import live
from app.modules.derivatives.sliced_reads import plate_metadata_for
from app.modules.media.sliced_gcode import is_container
from app.modules.printing import (
    feed_assignments,
    fleet,
    kept_printers,
    materials,
    spool_reservations,
    spoolman_editing,
)
from app.modules.printing.feed_fit import normalise
from app.modules.printing.native_dispatch import effective_capabilities
from app.modules.printing.printer_names import machine_key, machine_keys
from app.modules.printing.printer_provider import (
    CapabilityLookup,
    capabilities_for_provider,
    routing_capabilities,
)
from app.schemas.fleet import FleetSpoolLevels
from app.schemas.materials import PrinterMaterialStateRead
from app.schemas.plates import GcodePlateMetadata
from app.schemas.printable import CheckReason, RevisionChoice

type Requirement = ArtifactMaterialRequirement | FilePlateMaterialRequirement

NOT_PRINTABLE = (FileRevisionStatus.FAILED, FileRevisionStatus.ARCHIVED)

_COMPATIBILITY_REASONS = {
    "job_material_unknown": CheckReason.MATERIAL_UNKNOWN,
    "printer_material_unknown": CheckReason.FEED_UNKNOWN,
    "printer_material_incomplete": CheckReason.FEED_UNKNOWN,
    "tool_feed_mapping_unknown": CheckReason.FEED_CHOICE,
    "printer_nozzle_unknown": CheckReason.PRINTER_NOZZLE_UNKNOWN,
}
_FEED_REASONS = frozenset({CheckReason.FEED_UNKNOWN, CheckReason.FEED_CHOICE})


@dataclass(frozen=True)
class FeedStock:
    """One loaded feed. ``free_g`` is None when no amount limits it."""

    material: str
    tool_key: str | None
    free_g: Decimal | None
    uncertain: bool = False


@dataclass(frozen=True)
class ReadyPrinter:
    id: int
    name: str
    formats: frozenset[PrintArtifactFormat]
    machines: frozenset[str]
    other_machines: frozenset[str]
    """Names only another printer of this workshop goes by."""
    state: PrinterMaterialStateRead
    feeds: tuple[FeedStock, ...]
    feeds_complete: bool
    """Whether a material that is not listed is known to be missing."""
    nozzles: frozenset[float]
    free_for_s: int | None
    """How long until a print scheduled on this printer needs it."""
    one_filament: bool = False
    """Whether PrintStash can start only prints of one filament here."""


@dataclass(frozen=True)
class Toolpath:
    """One thing a printer can be asked to run: a G-code, or a plate of one."""

    plate_index: int | None
    printer_model: str | None
    nozzle_mm: float | None
    seconds: int | None
    grams: float | None
    needs: tuple[Requirement, ...]


@dataclass(frozen=True)
class Revision:
    file_id: int
    filename: str
    number: int
    label: str | None
    choice: RevisionChoice
    toolpaths: tuple[Toolpath, ...]


@dataclass(frozen=True)
class Match:
    printer: ReadyPrinter
    revision: Revision
    toolpath: Toolpath
    reasons: tuple[CheckReason, ...]


_CHOICE_ORDER = {choice: order for order, choice in enumerate(RevisionChoice)}


def shortest(*limits: int | None) -> int | None:
    return min((limit for limit in limits if limit is not None), default=None)


def _grams(value: float | None) -> Decimal | None:
    if value is None or not isfinite(value) or value <= 0:
        return None
    return Decimal(str(value))


def _committed(session: Session) -> spool_reservations.CommittedStock | None:
    target = spoolman_editing.inventory_target(*spoolman_editing.read(session))
    if target is None:
        return None
    return spool_reservations.read_committed(session, target)


def _feeds(
    state: PrinterMaterialStateRead,
    remaining: dict[str, tuple[int, Decimal]],
    committed: spool_reservations.CommittedStock | None,
) -> tuple[FeedStock, ...]:
    feeds = []
    for slot in materials.physical_slots(state):
        if (
            slot.state != MaterialSlotState.LOADED
            or not (slot.material_type or "").strip()
        ):
            continue
        assert slot.material_type is not None
        level = remaining.get(slot.slot_key)
        free = None
        uncertain = False
        if level is not None and committed is not None:
            free = committed.free(*level)
            uncertain = free is None
        feeds.append(
            FeedStock(normalise(slot.material_type), slot.tool_key, free, uncertain)
        )
    return tuple(feeds)


def ready_printers(
    session: Session,
    printer_ids: Collection[int],
    levels: FleetSpoolLevels,
    *,
    capabilities: CapabilityLookup = capabilities_for_provider,
) -> list[ReadyPrinter]:
    """The printers of ``printer_ids`` that could start something this moment."""
    now = utcnow().replace(tzinfo=None)
    free_for = {
        printer_id: int((start - now).total_seconds())
        for printer_id, start in kept_printers.starts(session, now).items()
    }
    free = [
        printer
        for printer in fleet.printers_ready_for_work(
            session, printer_ids, capabilities=capabilities
        )
        if free_for.get(printer.id or 0, 1) > 0
    ]
    if not free:
        return []
    machines = {
        int(printer.id): machine_keys(printer, profile)
        for printer, profile in session.exec(
            select(Printer, PrinterProfile)
            .outerjoin(
                PrinterProfile, col(PrinterProfile.id) == col(Printer.cost_profile_id)
            )
            .where(live(Printer))
        )
        if printer.id is not None
    }
    remaining: dict[int, dict[str, tuple[int, Decimal]]] = defaultdict(dict)
    for level in levels.levels:
        if level.remaining_weight is not None:
            remaining[level.printer_id][level.slot_key] = (
                level.spool_id,
                Decimal(str(level.remaining_weight)),
            )
    committed = _committed(session) if remaining else None
    states = materials.read_material_states(
        session, [printer.id for printer in free if printer.id is not None]
    )
    result = []
    for printer in free:
        assert printer.id is not None
        provider = routing_capabilities(capabilities, printer.provider)
        assert provider is not None
        state = states[printer.id]
        own = machines[printer.id]
        result.append(
            ReadyPrinter(
                id=printer.id,
                name=printer.name,
                formats=effective_capabilities(
                    printer, provider
                ).accepted_print_formats,
                machines=own,
                other_machines=frozenset().union(*machines.values()) - own,
                state=state,
                feeds=_feeds(state, remaining[printer.id], committed),
                feeds_complete=materials.feeds_are_complete(state),
                nozzles=materials.known_nozzles(state),
                free_for_s=free_for.get(printer.id),
                one_filament=feed_assignments.starts_one_filament_only(printer, state),
            )
        )
    return result


def _machine_reason(toolpath: Toolpath, printer: ReadyPrinter) -> CheckReason | None:
    key = machine_key(toolpath.printer_model or "")
    if not key:
        return CheckReason.SLICED_FOR_UNKNOWN
    if key in printer.machines:
        return None
    if not printer.machines:
        return CheckReason.PRINTER_MODEL_UNKNOWN
    return CheckReason.SLICED_FOR_OTHER


def _demands(toolpath: Toolpath) -> list[tuple[Requirement, Decimal | None]]:
    """Grams per filament. A total with no split bounds each of them."""
    total = _grams(toolpath.grams)
    return [
        (
            need,
            _grams(need.used_g)
            if isinstance(need, FilePlateMaterialRequirement)
            else total,
        )
        for need in toolpath.needs
    ]


def _enough(
    demands: Sequence[tuple[Requirement, Decimal | None]],
    feeds: Sequence[FeedStock],
    *,
    trust_uncertain: bool,
) -> bool:
    """Whether distinct feeds of the right material can hold every demand.

    Any feed of a material suits any filament of it, so pairing both in
    descending order finds an assignment whenever one exists.
    """
    by_tool = len({feed.tool_key for feed in feeds if feed.tool_key}) > 1
    needed: dict[tuple[str, str | None], list[Decimal]] = defaultdict(list)
    held: dict[tuple[str, str | None], list[Decimal]] = defaultdict(list)
    for need, grams in demands:
        tool = f"tool{need.tool_index}" if by_tool else None
        needed[(normalise(need.material_type or ""), tool)].append(grams or Decimal(0))
    for feed in feeds:
        if feed.uncertain:
            amount = Decimal("Infinity") if trust_uncertain else Decimal(-1)
        else:
            amount = Decimal("Infinity") if feed.free_g is None else feed.free_g
        held[(feed.material, feed.tool_key if by_tool else None)].append(amount)
    for key, grams in needed.items():
        amounts = sorted(held.get(key, ()), reverse=True)
        if len(amounts) < len(grams) or any(
            demand > amount
            for demand, amount in zip(
                sorted(grams, reverse=True), amounts, strict=False
            )
        ):
            return False
    return True


def _stock_reasons(
    toolpath: Toolpath, printer: ReadyPrinter
) -> tuple[CheckReason, ...] | None:
    """Empty when enough is loaded, None when it certainly is not."""
    demands = _demands(toolpath)
    if any(grams is None for _, grams in demands):
        return (CheckReason.WEIGHT_UNKNOWN,)
    if _enough(demands, printer.feeds, trust_uncertain=False):
        return ()
    if _enough(demands, printer.feeds, trust_uncertain=True):
        return (CheckReason.SPOOL_UNCERTAIN,)
    total = _grams(toolpath.grams)
    split_known = len(demands) == 1 or isinstance(
        demands[0][0], FilePlateMaterialRequirement
    )
    if split_known or total is None:
        return None
    wanted = {normalise(need.material_type or "") for need, _ in demands}
    amounts = [feed for feed in printer.feeds if feed.material in wanted]
    if any(feed.uncertain or feed.free_g is None for feed in amounts):
        return (CheckReason.WEIGHT_UNKNOWN,)
    loaded = sum((feed.free_g or Decimal(0) for feed in amounts), Decimal(0))
    return (CheckReason.WEIGHT_UNKNOWN,) if loaded >= total else None


def assess(
    toolpath: Toolpath,
    artifact_format: PrintArtifactFormat,
    printer: ReadyPrinter,
    within_s: int | None,
) -> tuple[CheckReason, ...] | None:
    """What must be checked before starting here, or None when it cannot start."""
    if artifact_format not in printer.formats:
        return None
    within_s = shortest(within_s, printer.free_for_s)
    if printer.one_filament and len(toolpath.needs) > 1:
        return None
    machine = machine_key(toolpath.printer_model or "")
    if machine in printer.other_machines:
        return None
    if (
        within_s is not None
        and toolpath.seconds is not None
        and toolpath.seconds > within_s
    ):
        return None
    fit = materials.compatibility_for_material_state(
        toolpath.needs, toolpath.nozzle_mm, printer.state
    )
    if fit.verdict == "mismatch":
        return None
    reasons = [_COMPATIBILITY_REASONS[reason] for reason in fit.reasons]
    material_known = bool(toolpath.needs) and all(
        (need.material_type or "").strip() for need in toolpath.needs
    )
    if not material_known:
        reasons.append(CheckReason.MATERIAL_UNKNOWN)
    elif not _FEED_REASONS.intersection(reasons):
        stock = _stock_reasons(toolpath, printer)
        if stock is None:
            return None
        reasons.extend(stock)
    if (reason := _machine_reason(toolpath, printer)) is not None:
        reasons.append(reason)
    if toolpath.nozzle_mm is None:
        reasons.append(CheckReason.NOZZLE_UNKNOWN)
    if within_s is not None and toolpath.seconds is None:
        reasons.append(CheckReason.TIME_UNKNOWN)
    return tuple(reason for reason in CheckReason if reason in reasons)


def best_match(
    revisions: Iterable[Revision],
    printers: Sequence[ReadyPrinter],
    within_s: int | None,
) -> Match | None:
    """The first Revision to offer: ready before unsure, then the tested one."""
    matches = [
        (
            (
                bool(reasons),
                _CHOICE_ORDER[revision.choice],
                -revision.number,
                len(reasons),
                toolpath.plate_index or 0,
                position,
            ),
            Match(printer, revision, toolpath, reasons),
        )
        for revision in revisions
        for toolpath in revision.toolpaths
        for position, printer in enumerate(printers)
        if (
            reasons := assess(
                toolpath,
                declared_print_artifact_format(revision.filename),
                printer,
                within_s,
            )
        )
        is not None
    ]
    return min(matches, key=lambda entry: entry[0])[1] if matches else None


def _choice(file: File) -> RevisionChoice:
    if file.is_recommended:
        return RevisionChoice.RECOMMENDED
    if file.revision_status is FileRevisionStatus.KNOWN_GOOD:
        return RevisionChoice.KNOWN_GOOD
    return RevisionChoice.UNTESTED


def _toolpath(
    metadata: Metadata | GcodePlateMetadata | None,
    needs: Sequence[Requirement],
    *,
    plate: FilePlate | None = None,
) -> Toolpath:
    return Toolpath(
        plate_index=plate.number if plate is not None else None,
        printer_model=metadata.printer_model if metadata else None,
        nozzle_mm=metadata.nozzle_diameter_mm if metadata else None,
        seconds=metadata.estimated_time_s if metadata else None,
        grams=metadata.filament_weight_g if metadata else None,
        needs=tuple(needs),
    )


def printable_revisions(
    session: Session, version_ids: Collection[int]
) -> dict[int, list[Revision]]:
    """Every Revision of these Design Versions a person may still print."""
    if not version_ids:
        return {}
    rows = session.exec(
        select(File, Metadata)
        .outerjoin(Metadata, col(Metadata.file_id) == col(File.id))
        .where(
            col(File.design_version_id).in_(version_ids),
            File.file_type == FileType.GCODE,
            live(File),
        )
        .order_by(col(File.version))
    ).all()
    kept = [
        (file, metadata)
        for file, metadata in rows
        if file.revision_status not in NOT_PRINTABLE
    ]
    file_ids = [file.id for file, _ in kept if file.id is not None]
    containers = [file for file, _ in kept if is_container(file)]
    own_needs: dict[int, list[Requirement]] = defaultdict(list)
    for need in session.exec(
        select(ArtifactMaterialRequirement)
        .where(col(ArtifactMaterialRequirement.file_id).in_(file_ids))
        .order_by(col(ArtifactMaterialRequirement.tool_index))
    ):
        own_needs[need.file_id].append(need)
    plates, plate_needs = _plates(session, containers)
    estimates = {
        (file_id, item.number): item.metadata
        for file_id, items in plate_metadata_for(session, containers).items()
        for item in items
    }
    numbers: dict[int, int] = defaultdict(int)
    position: dict[int, int] = {}
    for file, _ in rows:
        assert file.id is not None and file.design_version_id is not None
        numbers[file.design_version_id] += 1
        position[file.id] = numbers[file.design_version_id]
    result: dict[int, list[Revision]] = defaultdict(list)
    for file, metadata in kept:
        assert file.id is not None and file.design_version_id is not None
        toolpaths = (
            tuple(
                _toolpath(
                    estimates.get((file.id, plate.number)),
                    plate_needs[plate.id or 0],
                    plate=plate,
                )
                for plate in plates[file.id]
            )
            if plates[file.id]
            else (_toolpath(metadata, own_needs[file.id]),)
        )
        result[file.design_version_id].append(
            Revision(
                file_id=file.id,
                filename=file.original_filename,
                number=position[file.id],
                label=file.revision_label,
                choice=_choice(file),
                toolpaths=toolpaths,
            )
        )
    return result


def _plates(
    session: Session, containers: Collection[File]
) -> tuple[dict[int, list[FilePlate]], dict[int, list[Requirement]]]:
    plates: dict[int, list[FilePlate]] = defaultdict(list)
    needs: dict[int, list[Requirement]] = defaultdict(list)
    if not containers:
        return plates, needs
    file_ids = [file.id for file in containers]
    for plate, need in session.exec(
        select(FilePlate, FilePlateMaterialRequirement)
        .outerjoin(
            FilePlateMaterialRequirement,
            col(FilePlateMaterialRequirement.plate_id) == col(FilePlate.id),
        )
        .where(col(FilePlate.file_id).in_(file_ids))
        .order_by(col(FilePlate.number), col(FilePlateMaterialRequirement.tool_index))
    ):
        assert plate.id is not None
        if not plates[plate.file_id] or plates[plate.file_id][-1].id != plate.id:
            plates[plate.file_id].append(plate)
        if need is not None:
            needs[plate.id].append(need)
    return plates, needs
