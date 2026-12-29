"""Persist physical feed choices for one attempt and prepare the provider input."""

from collections.abc import Iterable, Sequence

from printstash_core.printers.bambu_feeds import (
    FeedAssignment,
    ProjectFeeds,
    assignable_tray,
    feed_address,
    supported_printer,
)
from printstash_core.printers.models import ProviderError
from sqlalchemy import delete
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import (
    FeedHoldReason,
    MaterialSlotState,
    MaterialSource,
    Printer,
    PrinterProvider,
    PrintJob,
    PrintJobFeedAssignment,
    RestoreHoldReason,
    RoutingStrategy,
)
from app.db.session import get_session_factory
from app.modules.media.sliced_gcode import plate_requirements
from app.modules.printing import start_options
from app.modules.printing.materials import material_requirements, read_material_state
from app.schemas.feed_assignments import FeedSelection
from app.schemas.materials import PrinterMaterialStateRead

UNDIRECTED_SOURCES = frozenset({MaterialSource.CREALITY_CFS})
"""Material stations PrintStash reads but cannot tell which slot to feed from."""


def starts_one_filament_only(printer: Printer, state: PrinterMaterialStateRead) -> bool:
    """Whether a connected material station closes this printer to several filaments.

    Such a print needs a slot for each filament, and PrintStash cannot choose
    them on this printer.
    """
    if printer.provider is not PrinterProvider.BAMBU_LAN:
        return _has_undirected_station(state)
    trays = [key for slot in state.slots if (key := slot.slot_key).startswith("ams:")]
    return bool(trays) and not (
        supported_printer(printer.bambu_serial or "")
        and any(assignable_tray(key) for key in trays)
    )


def _has_undirected_station(state: PrinterMaterialStateRead) -> bool:
    return any(
        slot.source in UNDIRECTED_SOURCES and not slot.stale for slot in state.slots
    )


def undirected_station_reason(filaments: int) -> FeedHoldReason | None:
    """Why a printer that picks its own slot cannot be sent this print.

    It resolves a single filament by itself. For several it may reuse the slots
    of an earlier print.
    """
    if filaments == 0:
        return FeedHoldReason.STATE_UNKNOWN
    return FeedHoldReason.UNSUPPORTED if filaments > 1 else None


def unassigned_reason(
    slot_keys: Iterable[str], filaments: int
) -> FeedHoldReason | None:
    """Why a plate without chosen feeds waits on a printer that has these slots."""
    trays = [key for key in slot_keys if key.startswith("ams:")]
    if not trays:
        return None
    if not filaments:
        return FeedHoldReason.STATE_UNKNOWN
    if filaments == 1:
        return None
    if any(assignable_tray(key) for key in trays):
        return FeedHoldReason.REQUIRED
    return FeedHoldReason.UNSUPPORTED


def selections_for_jobs(
    session: Session, job_ids: set[int]
) -> dict[int, list[PrintJobFeedAssignment]]:
    result: dict[int, list[PrintJobFeedAssignment]] = {}
    if job_ids:
        for row in session.exec(
            select(PrintJobFeedAssignment)
            .where(col(PrintJobFeedAssignment.job_id).in_(job_ids))
            .order_by(col(PrintJobFeedAssignment.filament_index))
        ):
            result.setdefault(row.job_id, []).append(row)
    return result


def _conflict(code: FeedHoldReason | str) -> OperationError:
    return OperationError(str(code), kind=ErrorKind.CONFLICT)


def selection_reason(
    selection: FeedSelection | PrintJobFeedAssignment, slots: dict
) -> FeedHoldReason | None:
    slot = slots.get(selection.slot_key)
    if slot is None:
        parts = selection.slot_key.split(":")
        if parts[0] == "ams" and not any(
            key.startswith(f"ams:{parts[1]}:") for key in slots
        ):
            return FeedHoldReason.UNIT_MISSING
        return FeedHoldReason.STATE_UNKNOWN
    if slot.state == MaterialSlotState.EMPTY:
        return FeedHoldReason.SLOT_EMPTY
    if slot.state != MaterialSlotState.LOADED or not slot.material_type:
        return FeedHoldReason.STATE_UNKNOWN
    if slot.material_type.casefold() != selection.expected_material.casefold():
        return FeedHoldReason.MATERIAL_CHANGED
    if slot.color_hex is None:
        return FeedHoldReason.STATE_UNKNOWN
    if slot.color_hex.upper() != selection.expected_color.upper():
        return FeedHoldReason.COLOR_CHANGED
    return None


def validate(
    session: Session,
    printer: Printer | None,
    file_id: int | None,
    plate_index: int | None,
    selections: Sequence[FeedSelection],
    strategy: RoutingStrategy = RoutingStrategy.MANUAL,
) -> None:
    """Refuse feeds that do not fit; a file only the printer has takes none.

    Its filaments are unknown, so a printer with an undirected station refuses it.
    """
    if selections and (
        strategy != RoutingStrategy.MANUAL
        or printer is None
        or printer.provider != PrinterProvider.BAMBU_LAN
        or plate_index is None
        or not supported_printer(printer.bambu_serial or "")
    ):
        raise _conflict(FeedHoldReason.UNSUPPORTED)
    if printer is None or printer.id is None:
        return
    if printer.provider != PrinterProvider.BAMBU_LAN:
        if _has_undirected_station(read_material_state(session, printer.id)):
            filaments = (
                material_requirements(session, file_id, plate_index)
                if file_id is not None
                else ()
            )
            if refusal := undirected_station_reason(len(filaments)):
                raise _conflict(refusal)
        return
    if file_id is None or plate_index is None:
        return
    count, needs = plate_requirements(session, file_id, plate_index)
    state = read_material_state(session, printer.id)
    slots = {
        row.slot_key: row
        for row in state.slots
        if row.source == MaterialSource.BAMBU_AMS and not row.stale
    }
    if not selections:
        if reason := unassigned_reason(slots, len(needs)):
            raise _conflict(reason)
        return
    if len(needs) > 1 and starts_one_filament_only(printer, state):
        raise _conflict(FeedHoldReason.UNSUPPORTED)
    need_by_index = {need.tool_index: need for need in needs}
    indexes = {selection.filament_index for selection in selections}
    if not count or not needs:
        raise _conflict(FeedHoldReason.STATE_UNKNOWN)
    if (
        indexes != need_by_index.keys()
        or len(selections) != len(indexes)
        or max(indexes) >= count
    ):
        raise _conflict("feed_assignment_incomplete")
    for selection in selections:
        try:
            feed_address(selection.slot_key)
        except ProviderError as exc:
            raise _conflict(exc.code) from exc
        material = need_by_index[selection.filament_index].material_type
        if (
            material is None
            or material.casefold() != selection.expected_material.casefold()
        ):
            raise _conflict(FeedHoldReason.MATERIAL_CHANGED)
        reason = selection_reason(selection, slots)
        if reason is not None:
            raise _conflict(reason)


def set_hold(job: PrintJob, reason: FeedHoldReason | None) -> None:
    """Record a filament hold without lifting a restore hold that is on top."""
    if job.hold_reason is RestoreHoldReason.RESTORED:
        job.hold_reason_before_restore = reason
    else:
        job.hold_reason = reason


def replace(
    session: Session, job: PrintJob, selections: Sequence[FeedSelection], actor_id: int
) -> None:
    assert job.id is not None
    session.execute(
        delete(PrintJobFeedAssignment).where(
            col(PrintJobFeedAssignment.job_id) == job.id
        )
    )
    for selection in selections:
        session.add(
            PrintJobFeedAssignment(
                job_id=job.id,
                filament_index=selection.filament_index,
                slot_key=selection.slot_key,
                expected_material=selection.expected_material,
                expected_color=selection.expected_color.upper(),
                expected_tray_uuid=selection.expected_tray_uuid,
                assigned_by=actor_id,
            )
        )
    set_hold(job, None)


def project_feeds(session: Session, job: PrintJob) -> ProjectFeeds:
    assert job.id is not None and job.plate_index is not None
    count, needs = plate_requirements(session, job.file_id, job.plate_index)
    selections = selections_for_jobs(session, {job.id}).get(job.id, [])
    return ProjectFeeds(
        used_filament_count=len(needs) if needs else None,
        project_filament_count=count,
        assignments=tuple(
            FeedAssignment(
                row.filament_index,
                row.slot_key,
                row.expected_material,
                row.expected_color,
                row.expected_tray_uuid,
            )
            for row in selections
        ),
        options=start_options.chosen_for(session, job.id),
    )


def persist_start_evidence(job_id: int, reply: dict) -> None:
    """Save fresh assignments before the MQTT publish, even if its ack is lost."""
    with get_session_factory().scoped_session() as session:
        _record_start_evidence(session, job_id, reply)
        session.commit()


def _record_start_evidence(session: Session, job_id: int, reply: dict) -> None:
    replaced = reply.get("replaced_trays", {})
    rfid = reply.get("rfid_start", {})
    if not replaced and not rfid:
        return
    for row in selections_for_jobs(session, {job_id}).get(job_id, []):
        if row.slot_key in replaced:
            row.expected_tray_uuid = replaced[row.slot_key]
            row.spool_replaced = True
        if observed := rfid.get(row.slot_key):
            row.expected_tray_uuid = observed["tray_uuid"]
            row.initial_remain_percent = observed["remain_percent"]


def record_usage(session: Session, job_id: int, observed: dict) -> None:
    """Compare two RFID readings from one spool, once per physical feed."""
    if not observed:
        return
    accounted = set()
    for row in selections_for_jobs(session, {job_id}).get(job_id, []):
        if row.slot_key in accounted or row.initial_remain_percent is None:
            continue
        slot = observed.get(row.slot_key)
        if (
            not isinstance(slot, dict)
            or slot.get("tray_uuid") != row.expected_tray_uuid
        ):
            continue
        final = slot.get("remain_percent")
        if (
            isinstance(final, (float, int))
            and not isinstance(final, bool)
            and 0 <= final <= row.initial_remain_percent
        ):
            row.printer_estimated_usage_pct_points = row.initial_remain_percent - final
            accounted.add(row.slot_key)
