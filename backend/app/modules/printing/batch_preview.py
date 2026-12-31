"""Work out what a batch would do if it were queued now, without queueing it.

Every time comes from the slicer's estimate. A fact nobody recorded stays null, and
no finish is promised for copies that wait for a person to clear the bed.
"""

from datetime import datetime, timedelta
from math import isfinite

from sqlmodel import Session

from app.db.models import RoutingStrategy, User
from app.db.stored_ids import stored_id
from app.modules.printing import fleet, start_schedule
from app.modules.printing.costing import sliced_metadata
from app.modules.printing.dispatch_leases import needs_bed_release
from app.modules.printing.plate_reading import PlateReading
from app.modules.printing.printer_provider import CapabilityLookup
from app.schemas.batch_preview import (
    BatchPreviewPrinter,
    BatchPreviewRead,
    BatchPreviewRequest,
)
from app.schemas.fleet import BatchCreate


def _finish(start: datetime, seconds: int) -> datetime | None:
    """No date for an estimate the calendar cannot hold: the slicer's was absurd."""
    try:
        return start + timedelta(seconds=seconds)
    except OverflowError:
        return None


def preview_batch(
    session: Session,
    request: BatchPreviewRequest,
    user: User,
    *,
    capabilities: CapabilityLookup,
    plate: PlateReading | None,
) -> BatchPreviewRead:
    batch = BatchCreate(**dict(request))
    fleet.require_batch_quantity(batch)
    artifact = fleet.batch_artifact(session, batch.file_id)
    artifact_id = stored_id(artifact)
    plate_index = fleet.plate_to_queue(session, user, artifact, batch, plate)
    start = start_schedule.plan(
        session,
        batch.start,
        fleet.start_target(batch, plate_index),
        capabilities=capabilities,
    )
    snapshot = fleet.build_routing_snapshot(session, {artifact_id})
    chosen, blocked = fleet.choose_printer(
        session,
        batch.strategy,
        batch.printer_id,
        capabilities=capabilities,
        snapshot=snapshot,
        file_id=artifact_id,
        plate_index=plate_index,
        target_group=batch.target_group,
        compatibility_policy=batch.compatibility_policy,
    )
    fleet.refuse_admission(blocked)
    fleet.check_feeds(session, chosen, artifact_id, plate_index, batch)
    metadata = sliced_metadata(session, artifact, plate_index)
    seconds = metadata.estimated_time_s if metadata is not None else None
    if seconds is not None and seconds <= 0:
        seconds = None
    grams = metadata.filament_weight_g if metadata is not None else None
    if grams is not None and not (isfinite(grams) and grams > 0):
        grams = None
    printer = (
        BatchPreviewPrinter(
            id=stored_id(chosen),
            name=chosen.name,
            status=chosen.status,
            waiting_jobs=snapshot.active_counts.get(stored_id(chosen), 0),
            bed_release_between_copies=needs_bed_release(chosen),
        )
        if chosen is not None and request.strategy is RoutingStrategy.MANUAL
        else None
    )
    start_at = start.at if start is not None else None
    first_finish = last_finish = None
    if start_at is not None and seconds is not None:
        first_finish = _finish(start_at, seconds)
        if printer is not None and (
            request.quantity == 1 or not printer.bed_release_between_copies
        ):
            last_finish = _finish(start_at, seconds * request.quantity)
    return BatchPreviewRead(
        file_id=request.file_id,
        plate_index=plate_index,
        quantity=request.quantity,
        printer=printer,
        blocked_reason=blocked,
        start_at=start_at,
        latest_start_at=start.latest if start is not None else None,
        copy_time_s=seconds,
        total_print_time_s=seconds * request.quantity if seconds is not None else None,
        copy_filament_g=grams,
        total_filament_g=grams * request.quantity if grams is not None else None,
        first_copy_finishes_at=first_finish,
        all_copies_finish_at=last_finish,
    )
