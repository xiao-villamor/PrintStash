"""Slicer facts, captured settings and the cover of a sliced Artifact."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from printstash_core.gcode.print_demand import PrintDemand, read_print_demand
from printstash_core.gcode.settings import CapturedSettings, capture_settings
from printstash_core.mesh.measurements import (
    VolumeNotCalculated,
    VolumeNotCalculatedCause,
)
from printstash_core.resin.reader import ResinFormatError
from sqlmodel import Session, col, delete

from app.core.cancellation import checkpoint
from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import (
    DerivativeKind,
    DerivativeState,
    File,
    FilePlate,
    FilePlateMaterialRequirement,
    FileType,
    JobKind,
    Metadata,
)
from app.db.session import get_session_factory
from app.db.volume_metadata import apply_volume
from app.modules.media import gcode_parser, mesh_previews, resin, thumbnail
from app.modules.media.mesh_contracts import ThumbnailStrategy
from app.modules.media.preview_contracts import PreviewImageKind
from app.modules.media.sliced_archive import SlicedArchive, read_plate_filaments
from app.modules.media.sliced_gcode import is_container, plate_toolpath
from app.modules.media.three_mf_preview import (
    EmbeddedGcodeError,
    list_embedded_gcode_plates,
)
from app.modules.storage.artifact_content import ArtifactContentError, resolve
from app.modules.work.contracts import JobExecution

from .. import gcode_demand, records
from .covers import publish_thumbnail, sliced_cover
from .facts import (
    metadata_row,
    replace_material_requirements,
    sliced_archive,
    sliced_output,
)
from .runs import Outcome, announced, begin, fail

logger = get_logger(__name__)

_PER_PLATE = frozenset(
    {"estimated_time_s", "filament_weight_g", "filament_length_mm", "filament_cost"}
)
_ROW_IDENTITY = frozenset({"id", "file_id", "created_at"})


@dataclass(frozen=True)
class _SlicerFacts:
    """What the slicer wrote about one Artifact, and about each of its plates."""

    meta: dict[str, Any]
    captured: CapturedSettings = field(default_factory=CapturedSettings)
    demand: PrintDemand | None = None
    plates: list[dict[str, Any]] = field(default_factory=list)
    filament_count: int | None = None
    slice_filaments: dict[int, list[dict[str, Any]]] = field(default_factory=dict)


@dataclass(frozen=True)
class _Cover:
    image: bytes | None
    kind: PreviewImageKind = PreviewImageKind.SLICER_RENDER


def _derive_gcode(file_id: int, *, execution: JobExecution | None = None) -> Outcome:
    """Slicer metadata, captured settings and the embedded thumbnail.

    Each kind commits by itself: a cover superseded at the end still leaves
    the metadata that was published, and its notice.
    """
    begun = begin(file_id, JobKind.DERIVATIVES_GCODE, execution=execution)
    if begun is None:
        return Outcome({})
    file_row, attempts = begun
    outcome: dict[DerivativeKind, DerivativeState] = {}
    if not attempts:
        return Outcome(outcome)
    started = time.monotonic()
    metadata_attempt = attempts.get(DerivativeKind.METADATA)
    cover_attempt = attempts.get(DerivativeKind.THUMBNAIL)
    facts: _SlicerFacts | None = None
    cover: _Cover | None = None
    sliced: SlicedArchive | None = None
    try:
        with resolve(file_row).materialize() as source:
            sliced = sliced_archive(source) if is_container(file_row) else None
            if metadata_attempt is not None:
                try:
                    facts = _read_facts(file_row, source, sliced)
                    if facts is None:
                        _skip(metadata_attempt, "no_sliced_plates")
                        outcome[DerivativeKind.METADATA] = DerivativeState.SKIPPED
                except ResinFormatError, EmbeddedGcodeError:
                    fail(metadata_attempt, "invalid_source", deterministic=True)
                    outcome[DerivativeKind.METADATA] = DerivativeState.FAILED
            if cover_attempt is not None:
                try:
                    cover = _read_cover(file_row, source, sliced)
                except ResinFormatError, EmbeddedGcodeError:
                    fail(cover_attempt, "invalid_source", deterministic=True)
                    outcome[DerivativeKind.THUMBNAIL] = DerivativeState.FAILED
    except ArtifactContentError:
        for kind, attempt in attempts.items():
            fail(attempt, "invalid_source", deterministic=False)
            outcome[kind] = DerivativeState.FAILED
        return Outcome(outcome)
    duration_ms = int((time.monotonic() - started) * 1000)

    if metadata_attempt is not None and facts is not None:
        _publish_facts(file_row, metadata_attempt, facts, sliced, duration_ms)
        outcome[DerivativeKind.METADATA] = DerivativeState.READY
    if cover_attempt is not None and cover is not None:
        try:
            outcome[DerivativeKind.THUMBNAIL] = _publish_cover(
                file_row, cover_attempt, cover, duration_ms
            )
        except records.AttemptSuperseded:
            pass
    return Outcome(outcome)


def _skip(attempt: records.DerivativeAttempt, reason: str) -> None:
    with get_session_factory().scoped_session() as session:
        records.mark_skipped(session, attempt, reason, now=utcnow())
        session.commit()


def _read_facts(
    file_row: File, source: Path, sliced: SlicedArchive | None
) -> _SlicerFacts | None:
    """Parse the slicer's facts; ``None`` for a container without sliced plates."""
    if file_row.file_type is FileType.RESIN:
        return _SlicerFacts(resin.parse(source))
    if is_container(file_row):
        return _read_plates(source, sliced)
    meta = gcode_parser.parse(source)
    captured = capture_settings(source)
    demand = (
        read_print_demand(source, source_sha256=file_row.sha256, checkpoint=checkpoint)
        if gcode_demand.plain_gcode(file_row)
        else None
    )
    return _SlicerFacts(meta, captured, demand)


def _read_plates(source: Path, sliced: SlicedArchive | None) -> _SlicerFacts | None:
    """Parse every plate's toolpath, preferring what the archive says about it."""
    numbers = list_embedded_gcode_plates(source)
    if not numbers:
        return None
    captured = CapturedSettings()
    plates: list[dict[str, Any]] = []
    filament_count, slice_filaments = read_plate_filaments(source)
    for number in numbers:
        with plate_toolpath(source, number) as toolpath:
            parsed = gcode_parser.parse(toolpath)
            if sliced is not None:
                archive_meta = next(
                    details["metadata"]
                    for details in sliced.plate_metadata
                    if details["number"] == number
                )
                parsed.update(
                    {
                        key: value
                        for key, value in archive_meta.items()
                        if value is not None
                    }
                )
            plates.append({"number": number, "metadata": parsed})
            if len(numbers) == 1:
                captured = capture_settings(toolpath)
    return _SlicerFacts(
        _common_facts(plates),
        captured,
        plates=plates,
        filament_count=filament_count,
        slice_filaments=slice_filaments,
    )


def _common_facts(plates: list[dict[str, Any]]) -> dict[str, Any]:
    """The facts every plate shares.

    Estimates describe one plate, even if two happen to match.
    """
    first = plates[0]["metadata"]
    if len(plates) == 1:
        return first
    return {
        key: value
        if key not in _PER_PLATE
        and all(plate["metadata"][key] == value for plate in plates[1:])
        else None
        for key, value in first.items()
    }


def _read_cover(file_row: File, source: Path, sliced: SlicedArchive | None) -> _Cover:
    if file_row.file_type is FileType.RESIN:
        return _Cover(resin.extract(source))
    if not is_container(file_row):
        return _Cover(thumbnail.extract(source))
    archive_cover = sliced_cover(source, sliced)
    if archive_cover is not None:
        return _Cover(*archive_cover)
    return _Cover(mesh_previews.extract_embedded_3mf_thumbnail(source, file_type="3mf"))


def _publish_facts(
    file_row: File,
    attempt: records.DerivativeAttempt,
    facts: _SlicerFacts,
    sliced: SlicedArchive | None,
    duration_ms: int,
) -> None:
    """Write the facts with everything derived from them, in one transaction.

    Detected profiles follow in their own: they are optional.
    """
    from app.modules.printing import direct_prints
    from app.modules.printing.expenses import jobs as settlement_jobs
    from app.modules.printing.expenses import late_material
    from app.modules.printing.profile_detection import upsert_detected_profiles

    file_id = attempt.file_id
    meta = facts.meta
    with get_session_factory().scoped_session() as session:
        published_file = records.mark_ready(
            session,
            attempt,
            now=utcnow(),
            output={
                "slicer": meta.get("slicer_name"),
                "slicer_settings": asdict(facts.captured),
                "plate_metadata": facts.plates,
                **(
                    gcode_demand.publication(file_row, facts.demand)
                    if facts.demand is not None
                    else {}
                ),
                **(sliced_output(file_row, sliced) if sliced is not None else {}),
            },
            duration_ms=duration_ms,
        )
        row = metadata_row(session, file_id)
        apply_volume(row, VolumeNotCalculated(VolumeNotCalculatedCause.NOT_APPLICABLE))
        for name, value in meta.items():
            if name in Metadata.model_fields and name not in _ROW_IDENTITY:
                setattr(row, name, value)
        session.add(row)
        replace_material_requirements(
            session,
            file_id,
            None if is_container(file_row) else meta.get("material_requirements"),
        )
        if is_container(file_row):
            _replace_plates(session, file_id, facts)
        if published_file.file_type is FileType.GCODE:
            direct_prints.adopt(session, published_file)
            late_material.publish(
                session,
                published_file,
                meta,
                facts.plates,
                facts.slice_filaments,
                request=settlement_jobs.request,
            )
        session.commit()
        try:
            if file_row.file_type is not FileType.RESIN:
                upsert_detected_profiles(session, meta)
        except Exception:  # noqa: BLE001 - a detected profile is optional
            session.rollback()
            logger.exception("profile detection failed", extra={"file_id": file_id})


def _replace_plates(session: Session, file_id: int, facts: _SlicerFacts) -> None:
    session.exec(delete(FilePlate).where(col(FilePlate.file_id) == file_id))
    for details in facts.plates:
        number = details["number"]
        plate = FilePlate(
            file_id=file_id,
            number=number,
            object_count=0,
            project_filament_count=facts.filament_count,
        )
        session.add(plate)
        session.flush()
        assert plate.id is not None
        entries = facts.slice_filaments.get(number)
        if entries is None:
            entries = details["metadata"].get("material_requirements") or []
        for entry in entries:
            session.add(FilePlateMaterialRequirement(plate_id=plate.id, **entry))


def _publish_cover(
    file_row: File,
    attempt: records.DerivativeAttempt,
    cover: _Cover,
    duration_ms: int,
) -> DerivativeState:
    if cover.image is None:
        _skip(attempt, "no_embedded_thumbnail")
        return DerivativeState.SKIPPED
    return publish_thumbnail(
        file_row,
        cover.image,
        attempt=attempt,
        normalize=False,
        strategy=ThumbnailStrategy.EMBEDDED.value,
        complete=True,
        duration_ms=duration_ms,
        embedded_kind=cover.kind,
    )


derive_gcode = announced(_derive_gcode)
