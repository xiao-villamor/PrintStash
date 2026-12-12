"""Post-print outcome helpers shared by the live printer hub and history import.

Keeps the "what a finished print means for a revision" logic in one place:
material lookup for filament-mass derivation, and the auto-promotion of a
revision to ``known_good`` after a successful print.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from sqlmodel import Session, select

import app.modules.printing.costing as models_costing
from app.core.logging import get_logger
from app.db.models import (
    FilamentProfile,
    File,
    FileRevisionStatus,
    Metadata,
    PrintJob,
)
from app.modules.printing import filament as filament_svc

logger = get_logger(__name__)


def material_type_for_file(session: Session, file_id: int) -> str | None:
    """Material type recorded on the printed file's metadata, if any."""
    meta = session.exec(select(Metadata).where(Metadata.file_id == file_id)).first()
    return meta.material_type if meta else None


def resolve_completion_cost(
    session: Session, job: PrintJob
) -> tuple[float | None, float | None]:
    """Effective filament grams and frozen cost for a job reaching COMPLETED.

    Called once, at the moment a job is marked completed, from every path
    that can do that (live printer sync, manual log, history import) so
    ``print_statistics`` can sum a persisted column instead of re-deriving
    cost per row on every dashboard load. The result is frozen — a later
    change to a filament profile's price does not revise it.
    """

    md = session.exec(select(Metadata).where(Metadata.file_id == job.file_id)).first()
    return completion_cost(job, md, models_costing.cost_profiles(session))


def completion_cost(
    job: PrintJob, md: Metadata | None, profiles: list[FilamentProfile]
) -> tuple[float | None, float | None]:
    """Freeze cost using the Metadata and catalog read for this transaction."""
    if job.filament_used_g is not None:
        grams = job.filament_used_g
    elif md is not None:
        grams = md.filament_weight_g
    else:
        grams = None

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


def mark_known_good_if_eligible(session: Session, file_id: int) -> bool:
    """Promote a revision to known_good after a successful print.

    Only promotes when the status is unset or ``needs_test`` — a human's
    ``failed``/``archived`` verdict is never overridden. Returns True if it
    changed the status. The caller is responsible for the feature toggle.
    """
    f = session.get(File, file_id)
    if f is None or not promote_if_eligible(f):
        return False
    session.commit()
    logger.info("auto-marked file %s known_good after successful print", file_id)
    return True
