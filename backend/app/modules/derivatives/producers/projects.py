"""What a slicer project 3MF says about itself: its plates and its profile."""

from __future__ import annotations

import time
from dataclasses import asdict

from sqlmodel import col, delete

from app.core.time import utcnow
from app.db.models import DerivativeKind, DerivativeState, FilePlate, JobKind
from app.db.session import get_session_factory
from app.modules.storage.artifact_content import ArtifactContentError, resolve
from app.modules.work.contracts import JobExecution

from .. import records
from .runs import Outcome, announced, begin, fail


def _derive_plates(file_id: int, *, execution: JobExecution | None = None) -> Outcome:
    """The plates a slicer project 3MF declares, or ``skipped`` without any.

    Plates that cannot be tied to the build are still ``ready``: they keep their
    names and previews, have no region and record why.
    Rows from an earlier recipe or bytes never outlive the current outcome.
    """
    from app.modules.media import three_mf_plates
    from app.modules.media.three_mf_package import NoProjectMetadata

    from .. import project_metadata

    begun = begin(file_id, JobKind.DERIVATIVES_PLATES, execution=execution)
    if begun is None:
        return Outcome({})
    file_row, attempts = begun
    attempt = attempts.get(DerivativeKind.PLATES)
    if attempt is None:
        return Outcome({})
    started = time.monotonic()
    try:
        with resolve(file_row).materialize() as source:
            layout = three_mf_plates.inspect_layout(source)
    except ArtifactContentError:
        fail(attempt, "invalid_source", deterministic=False)
        return Outcome({DerivativeKind.PLATES: DerivativeState.FAILED})
    except three_mf_plates.PlateLayoutError as exc:
        fail(attempt, exc.failure.value, deterministic=True)
        return Outcome({DerivativeKind.PLATES: DerivativeState.FAILED})
    with get_session_factory().scoped_session() as session:
        if isinstance(layout, NoProjectMetadata):
            states = project_metadata.mark_absent(session, attempt)
            layout = None
        elif layout is None:
            records.mark_skipped(
                session,
                attempt,
                project_metadata.SKIP_REASONS[DerivativeKind.PLATES],
                now=utcnow(),
            )
            states = {DerivativeKind.PLATES: DerivativeState.SKIPPED}
        else:
            records.mark_ready(
                session,
                attempt,
                now=utcnow(),
                output={
                    "plates": len(layout.plates),
                    "placement_issue": layout.issue
                    if isinstance(layout, three_mf_plates.UnplacedPlates)
                    else None,
                },
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            states = {DerivativeKind.PLATES: DerivativeState.READY}
        session.exec(delete(FilePlate).where(col(FilePlate.file_id) == file_id))
        for plate in layout.plates if layout is not None else ():
            region = (
                asdict(plate.region) if isinstance(plate, three_mf_plates.Plate) else {}
            )
            session.add(
                FilePlate(
                    file_id=file_id,
                    number=plate.number,
                    name=plate.name,
                    object_count=plate.object_count,
                    image_member=plate.image_member,
                    **region,
                )
            )
        session.commit()
    return Outcome(states)


def _derive_project_profile(
    file_id: int, *, execution: JobExecution | None = None
) -> Outcome:
    from app.modules.media.three_mf_package import NoProjectMetadata
    from app.modules.media.three_mf_profile import ProfileError, inspect_profile

    from .. import project_metadata

    begun = begin(file_id, JobKind.DERIVATIVES_PROJECT_PROFILE, execution=execution)
    if begun is None or DerivativeKind.PROJECT_PROFILE not in begun[1]:
        return Outcome({})
    file_row, attempts = begun
    attempt = attempts[DerivativeKind.PROJECT_PROFILE]
    started = time.monotonic()
    try:
        with resolve(file_row).materialize() as source:
            profile = inspect_profile(source)
    except ArtifactContentError:
        fail(attempt, "invalid_source", deterministic=False)
        return Outcome({DerivativeKind.PROJECT_PROFILE: DerivativeState.FAILED})
    except ProfileError as exc:
        fail(attempt, exc.failure.value, deterministic=True)
        return Outcome({DerivativeKind.PROJECT_PROFILE: DerivativeState.FAILED})
    with get_session_factory().scoped_session() as session:
        if isinstance(profile, NoProjectMetadata):
            states = project_metadata.mark_absent(session, attempt)
        elif profile is None:
            records.mark_skipped(
                session,
                attempt,
                project_metadata.SKIP_REASONS[DerivativeKind.PROJECT_PROFILE],
                now=utcnow(),
            )
            states = {DerivativeKind.PROJECT_PROFILE: DerivativeState.SKIPPED}
        else:
            records.mark_ready(
                session,
                attempt,
                now=utcnow(),
                output=asdict(profile),
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            states = {DerivativeKind.PROJECT_PROFILE: DerivativeState.READY}
        session.commit()
    return Outcome(states)


derive_plates = announced(_derive_plates)
derive_project_profile = announced(_derive_project_profile)
