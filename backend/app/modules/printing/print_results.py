"""Post-print outcome helpers shared by the live printer hub and history import.

Keeps the "what a finished print means for a revision" logic in one place:
material lookup for filament-mass derivation, and the auto-promotion of a
revision to ``known_good`` after a successful print.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from math import isfinite

from printstash_core.filament import total_slicer_grams
from sqlmodel import Session, col, select

import app.modules.printing.costing as models_costing
from app.core.logging import get_logger
from app.db.models import (
    AutomaticPromotion,
    FilamentProfile,
    File,
    FileRevisionStatus,
    Metadata,
    PrintJob,
    PrintJobState,
)
from app.db.scopes import live
from app.db.transactions import begin_write
from app.modules.analytics.print_facts import print_outcome
from app.modules.media.sliced_gcode import plate_requirements
from app.modules.printing import filament as filament_svc
from app.modules.printing.sent_files import is_print
from app.modules.printing.spool_inventory import specifications
from app.modules.work import events
from app.schemas.plates import GcodePlateMetadata

logger = get_logger(__name__)


def material_type_for_file(session: Session, file_id: int) -> str | None:
    """Material type recorded on the printed file's metadata, if any."""
    meta = session.exec(select(Metadata).where(Metadata.file_id == file_id)).first()
    return meta.material_type if meta else None


def resolve_completion_cost(
    session: Session, job: PrintJob, *, reported_slicer_g: float | None = None
) -> tuple[float | None, float | None]:
    """Effective filament grams and frozen cost for a job reaching COMPLETED.

    Called once, at the moment a job is marked completed, from every path
    that can do that (live printer sync, manual log, history import) so
    ``print_statistics`` can sum a persisted column instead of re-deriving
    cost per row on every dashboard load. The result is frozen — a later
    change to a filament profile's price does not revise it.
    """

    md = models_costing.job_metadata(session, job)
    if (
        job.filament_used_g is None
        and job.plate_index is not None
        and isinstance(md, GcodePlateMetadata)
        and md.filament_weight_g is None
    ):
        _, tools = plate_requirements(session, job.file_id, job.plate_index)
        plate_grams = total_slicer_grams(tool.used_g for tool in tools)
        if plate_grams is not None:
            reported_slicer_g = plate_grams
    grams, cost = completion_cost(
        job,
        md,
        models_costing.cost_profiles(session),
        reported_slicer_g=reported_slicer_g,
    )

    rate = specifications.price_per_kg(specifications.selected_roll(session, job))
    if rate is not None and grams is not None:
        cost = round(rate * grams / 1000, 4)
    return grams, cost


def completion_cost(
    job: PrintJob,
    md: Metadata | GcodePlateMetadata | None,
    profiles: list[FilamentProfile],
    *,
    reported_slicer_g: float | None = None,
) -> tuple[float | None, float | None]:
    """Freeze cost using the Metadata and catalog read for this transaction."""
    if job.filament_used_g is not None:
        grams = job.filament_used_g
    elif md is not None and md.filament_weight_g is not None:
        grams = md.filament_weight_g
    else:
        grams = reported_slicer_g

    cost = models_costing.filament_cost_for_job(
        profiles, md, grams, job.spool_filament_id
    )
    if cost is None and job.filament_used_g is None and md is not None:
        cost = md.filament_cost
    return grams, cost


def linked_profile_for_spool(
    session: Session, spool_filament_id: int | None
) -> FilamentProfile | None:
    """The synced FilamentProfile mirroring a spool's Spoolman filament, if any.

    Lets a print resolve real density/diameter/cost locally (sync already
    mirrored them) without a live Spoolman call at the finishing tick.
    """
    if spool_filament_id is None:
        return None
    return session.exec(
        select(FilamentProfile).where(
            FilamentProfile.spoolman_filament_id == spool_filament_id
        )
    ).first()


@dataclass(frozen=True)
class FilamentMassBasis:
    diameter_mm: float
    density_g_cm3: float

    def __post_init__(self) -> None:
        if not (
            isfinite(self.diameter_mm)
            and self.diameter_mm > 0
            and isfinite(self.density_g_cm3)
            and self.density_g_cm3 > 0
        ):
            raise ValueError("invalid_filament_mass_basis")

    def grams(self, used_mm: float) -> float | None:
        if not isfinite(used_mm) or used_mm < 0:
            return None
        if used_mm == 0:
            return 0.0
        grams = filament_svc.mm_to_grams(
            used_mm, diameter_mm=self.diameter_mm, density_g_cm3=self.density_g_cm3
        )
        return grams if grams is not None and isfinite(grams) else None


def filament_mass_basis(session: Session, job: PrintJob) -> FilamentMassBasis | None:
    roll = specifications.selected_roll(session, job)
    if roll is not None:
        specs = specifications.properties(roll)
        return FilamentMassBasis(
            specs.diameter_mm
            if specs and specs.diameter_mm is not None
            else filament_svc.DEFAULT_DIAMETER_MM,
            specs.density_g_cm3
            if specs and specs.density_g_cm3 is not None
            else filament_svc.density_for(roll.material),
        )
    profile = linked_profile_for_spool(session, job.spool_filament_id)
    diameter = (
        profile.diameter_mm if profile else None
    ) or filament_svc.DEFAULT_DIAMETER_MM
    density = profile.density_g_cm3 if profile else None
    if density is None or density <= 0:
        density = filament_svc.density_for(material_type_for_file(session, job.file_id))
    if not isfinite(diameter) or diameter <= 0 or not isfinite(density):
        return None
    return FilamentMassBasis(diameter, density)


def promote_if_eligible(file: File) -> bool:
    if file.deleted_at is not None or file.revision_status not in (
        None,
        FileRevisionStatus.NEEDS_TEST,
    ):
        return False
    file.revision_status = FileRevisionStatus.KNOWN_GOOD
    return True


def promote(session: Session, file_ids: Collection[int]) -> dict[int, int]:
    """Promote eligible revisions in the caller's transaction: File to Model."""
    promoted: dict[int, int] = {}
    files = session.exec(
        select(File)
        .where(col(File.id).in_(file_ids))
        .order_by(col(File.id))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    for file in files:
        previous = file.revision_status
        if file.id is None or not promote_if_eligible(file):
            continue
        session.merge(AutomaticPromotion(file_id=file.id, previous_status=previous))
        promoted[file.id] = file.model_id
    return promoted


def withdraw_promotion(session: Session, file_id: int) -> bool:
    """Take back an automatic ``known_good`` that no good print supports.

    A status a person chose has no automatic promotion and stays.
    """
    promotion = session.get(AutomaticPromotion, file_id)
    file = session.exec(
        select(File)
        .where(File.id == file_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()
    if promotion is None or file.revision_status is not FileRevisionStatus.KNOWN_GOOD:
        return False
    supported = session.exec(
        select(PrintJob.id)
        .where(
            PrintJob.file_id == file_id,
            live(PrintJob),
            print_outcome() == PrintJobState.COMPLETED,
            is_print(),
        )
        .limit(1)
    ).first()
    if supported is not None:
        return False
    file.revision_status = promotion.previous_status
    session.delete(promotion)
    return True


def mark_known_good(session: Session, file_ids: Collection[int]) -> set[int]:
    """Promote revisions to known_good after successful prints; return the changed.

    Only promotes when the status is unset or ``needs_test``: a human's
    ``failed``/``archived`` verdict is never overridden. Commits, then tells the
    open pages of each Model. The caller is responsible for the feature toggle.
    """
    begin_write(session, immediate=True)
    promoted = promote(session, file_ids)
    session.commit()
    for model_id in sorted(set(promoted.values())):
        events.model_changed(model_id)
    if promoted:
        logger.info(
            "auto-marked files %s known_good after a successful print", sorted(promoted)
        )
    return set(promoted)


def mark_known_good_if_eligible(session: Session, file_id: int) -> bool:
    """Promote one revision by the rule of :func:`mark_known_good`."""
    return bool(mark_known_good(session, {file_id}))
