"""Match a bound inventory plan to the explicit feeds for one Bambu attempt."""

from collections.abc import Mapping, Sequence

from printstash_core.printers.bambu_feeds import FeedAssignment

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    PrinterProvider,
    PrintJob,
    PrintJobFeedAssignment,
    RoutingStrategy,
)
from app.modules.printing.print_spools import PlannedSpool
from app.schemas.feed_assignments import FeedSelection

FEED_MAPPING_CONFLICT = "feed_spool_mapping_conflict"


def feed_slots(
    assignments: Sequence[FeedSelection | PrintJobFeedAssignment | FeedAssignment],
) -> dict[int, str]:
    return {entry.filament_index: entry.slot_key for entry in assignments}


def has_explicit_feed_context(job: PrintJob, provider: PrinterProvider | None) -> bool:
    return (
        provider is PrinterProvider.BAMBU_LAN
        and job.routing_strategy is RoutingStrategy.MANUAL
        and job.plate_index is not None
    )


def feed_mapping_conflicts(
    plan: Sequence[PlannedSpool],
    slots: Mapping[int, str],
    *,
    replacement: tuple[int, int] | None = None,
) -> bool:
    # Each call is scoped to one verified inventory target. A whole-print
    # selection supplies no explicit tool pair, and missing roles add no edges.
    if len(plan) < 2 or not slots:
        return False
    rolls_by_slot: dict[str, int] = {}
    slots_by_roll: dict[int, str] = {}
    for entry in plan:
        if entry.tool_index is None or (slot := slots.get(entry.tool_index)) is None:
            continue
        roll = entry.spool.spool_id
        if replacement is not None and roll == replacement[0]:
            roll = replacement[1]
        if rolls_by_slot.setdefault(slot, roll) != roll:
            return True
        if slots_by_roll.setdefault(roll, slot) != slot:
            return True
    return False


def require_feed_mapping(
    plan: Sequence[PlannedSpool], slots: Mapping[int, str]
) -> None:
    if feed_mapping_conflicts(plan, slots):
        raise OperationError(FEED_MAPPING_CONFLICT, kind=ErrorKind.CONFLICT)
