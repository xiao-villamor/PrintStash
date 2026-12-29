"""Follow a print whose feed changes to one nobody chose for it.

An AMS that runs out of a spool goes on with another tray of the same filament.
The printer reports which tray it draws from, so each change is recorded with
its position in the print. When the print ends, the filament of each spool is
only what was drawn while it was the one feeding.

A tray a person chose is not a change: a print of several filaments moves
between those all the time.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy import delete
from sqlmodel import Session, col, select

from app.db.models import (
    FeedChangeKind,
    MaterialSlotState,
    MaterialSource,
    PrinterMaterialSlot,
    PrintJob,
    PrintJobFeedAssignment,
    PrintJobFeedChange,
    PrintJobState,
)
from app.modules.printing.feed_assignments import selections_for_jobs
from app.modules.printing.printer_reports import reported_text


@dataclass(frozen=True)
class RunPosition:
    """How far a print had got. ``layer`` is 0 when the printer named none."""

    progress: float
    layer: int

    @classmethod
    def of(cls, job: PrintJob) -> RunPosition:
        return cls(min(job.progress, 1.0), job.external_current_layer or 0)

    def furthest(self, other: RunPosition) -> RunPosition:
        return RunPosition(
            max(self.progress, other.progress), max(self.layer, other.layer)
        )


@dataclass(frozen=True)
class Stretch:
    """The part of a print one feed supplied.

    ``feed`` names a tray nobody chose, and is absent for the chosen spool.
    ``since`` is absent from the start of the print and ``until`` to its end.
    """

    feed: str | None
    since: RunPosition | None
    until: RunPosition | None


def _history(session: Session, job_id: int) -> Sequence[PrintJobFeedChange]:
    return session.exec(
        select(PrintJobFeedChange)
        .where(PrintJobFeedChange.job_id == job_id)
        .order_by(col(PrintJobFeedChange.sequence))
    ).all()


def _feeding(
    chosen: Mapping[int, str], history: Sequence[PrintJobFeedChange]
) -> dict[int | None, str]:
    """The tray behind each filament now. A print without choices has one."""
    feeding: dict[int | None, str] = {**chosen}
    for change in history:
        if change.kind is FeedChangeKind.FIRST:
            feeding[None] = change.to_slot
        elif change.kind is FeedChangeKind.TAKEOVER:
            for tool, slot in feeding.items():
                if slot == change.from_slot:
                    feeding[tool] = change.to_slot
    return feeding


def _replaced(
    session: Session,
    printer_id: int,
    feeding: Mapping[int | None, str],
    chosen: Sequence[PrintJobFeedAssignment],
    feed: str,
) -> str | None:
    """The tray ``feed`` took over from, when only one can be meant.

    The printer changes to the same material and color only. Two trays that
    hold the same filament are told apart by the one that is now empty.
    """
    if len(set(feeding.values())) == 1:
        return next(iter(feeding.values()))
    slots = {
        row.slot_key: row
        for row in session.exec(
            select(PrinterMaterialSlot).where(
                PrinterMaterialSlot.printer_id == printer_id,
                PrinterMaterialSlot.source == MaterialSource.BAMBU_AMS,
            )
        )
    }
    loaded = slots.get(feed)
    if loaded is None or not loaded.material_type or not loaded.color_hex:
        return None
    alike = {
        feeding[choice.filament_index]
        for choice in chosen
        if choice.expected_material.casefold() == loaded.material_type.casefold()
        and choice.expected_color.upper() == loaded.color_hex.upper()
    }
    if len(alike) > 1:
        alike = {
            slot
            for slot in alike
            if slot in slots and slots[slot].state is MaterialSlotState.EMPTY
        }
    return alike.pop() if len(alike) == 1 else None


def observe(session: Session, job: PrintJob, print_stats: Mapping[str, object]) -> bool:
    """Record the feed of this report if the print moved to one nobody chose.

    Before the first layer the printer may still show the tray of the previous
    print, so nothing counts until then.
    """
    feed = reported_text(print_stats.get("active_feed"))
    if (
        feed is None
        or job.id is None
        or job.printer_id is None
        or job.state is not PrintJobState.PRINTING
        or not job.external_current_layer
        or job.spool_selection_target is None
    ):
        return False
    chosen = selections_for_jobs(session, {job.id}).get(job.id, [])
    history = _history(session, job.id)
    feeding = _feeding({row.filament_index: row.slot_key for row in chosen}, history)
    if feed in feeding.values() or any(
        change.kind is FeedChangeKind.UNEXPLAINED for change in history
    ):
        return False
    source = None
    if not feeding:
        kind = FeedChangeKind.FIRST
    else:
        source = _replaced(session, job.printer_id, feeding, chosen, feed)
        kind = FeedChangeKind.UNEXPLAINED if source is None else FeedChangeKind.TAKEOVER
    position = RunPosition.of(job)
    session.add(
        PrintJobFeedChange(
            job_id=job.id,
            sequence=len(history),
            kind=kind,
            from_slot=source,
            to_slot=feed,
            progress=position.progress,
            layer=position.layer,
        )
    )
    return True


def stretches(
    session: Session, job_id: int, tools: Collection[int], end: RunPosition | None
) -> dict[int, list[Stretch]] | None:
    """Which feed supplied each filament, in order.

    ``None`` when a tray was used and nobody can tell which filament it fed.
    """
    history = _history(session, job_id)
    if any(change.kind is FeedChangeKind.UNEXPLAINED for change in history):
        return None
    chosen = {
        row.filament_index: row.slot_key
        for row in selections_for_jobs(session, {job_id}).get(job_id, [])
    }
    result: dict[int, list[Stretch]] = {}
    for tool in tools:
        slot = chosen.get(tool)
        feed, since = None, None
        parts: list[Stretch] = []
        for change in history:
            if change.kind is FeedChangeKind.FIRST:
                slot = slot or change.to_slot
            elif slot == change.from_slot:
                at = RunPosition(change.progress, change.layer)
                parts.append(Stretch(feed, since, at))
                slot = feed = change.to_slot
                since = at
        parts.append(Stretch(feed, since, end))
        result[tool] = parts
    return result


def took_over(session: Session, job_id: int) -> bool:
    return any(
        change.kind is FeedChangeKind.TAKEOVER for change in _history(session, job_id)
    )


def forget(session: Session, job_id: int) -> None:
    """Drop the feeds of an execution whose job is about to print again."""
    session.exec(
        delete(PrintJobFeedChange).where(col(PrintJobFeedChange.job_id) == job_id)
    )
