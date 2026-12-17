"""Compute and publish derivatives for one Artifact.

A producer reads the Artifact's bytes once, derives only the kinds that are
still needed, and publishes each output with its row in one transaction per
kind. Outputs stay with their owners: geometry and slicer facts in
``metadata`` (plus material requirements and detected profiles), thumbnails as
immutable objects behind ``File.thumbnail_path``, toolpaths as a stored blob
referenced by the derivative row.
"""

from __future__ import annotations

import json
import tempfile
import time
import zipfile
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, cast

from printstash_core.gcode.print_demand import read_print_demand
from printstash_core.gcode.settings import CapturedSettings, capture_settings
from printstash_core.mesh.measurements import (
    VolumeNotCalculated,
    VolumeNotCalculatedCause,
)
from printstash_core.mesh.preview_profile import (
    ThumbnailSupersample,
    appearance_scope,
    preview_appearance,
)
from printstash_core.mesh.similarity.budgets import MAX_ANALYSIS_FACES
from printstash_core.resin.reader import ResinFormatError
from sqlmodel import Session, col, delete, select

from app.core.cancellation import checkpoint
from app.core.config import settings
from app.core.errors import OperationError
from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import (
    ArtifactMaterialRequirement,
    DerivativeKind,
    DerivativeState,
    File,
    FilePlate,
    FilePlateMaterialRequirement,
    FileType,
    JobKind,
    Metadata,
    SystemConfig,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.modules.library.volume_metadata import apply_volume
from app.modules.media import (
    gcode_parser,
    mesh_isolation,
    mesh_previews,
    resin,
    stl_isolation,
    thumbnail,
)
from app.modules.media.mesh_contracts import (
    GeometryReady,
    MeshMeasurements,
    PreviewCoverage,
    ThumbnailFailureReason,
    ThumbnailRequest,
    ThumbnailStrategy,
)
from app.modules.media.mesh_isolation import MeshWorkerError
from app.modules.media.preview_contracts import PreviewImageKind
from app.modules.media.project_conversion import ProjectConversionError
from app.modules.media.sliced_archive import (
    SlicedArchive,
    SlicedGeometry,
    inspect_sliced_archive,
    read_archive_image,
    read_plate_filaments,
)
from app.modules.media.sliced_gcode import is_container, plate_toolpath
from app.modules.media.source_preparation import reserve_sources
from app.modules.media.stl_isolation import PreparedSTL
from app.modules.media.three_mf_preview import (
    EmbeddedGcodeError,
    list_embedded_gcode_plates,
)
from app.modules.media.thumbnail_publication import (
    ThumbnailPublicationError,
    adopt_thumbnail,
    point_at,
    prepare_thumbnail,
)
from app.modules.storage.artifact_content import ArtifactContentError, resolve
from app.modules.storage.capacity import CapacityManager, CapacityResource
from app.modules.storage.capacity_estimates import vault_allocation
from app.modules.storage.storage_backend.contracts import StorageCollisionError
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_ownership import (
    adopt_publication,
    prepare_file,
    prepare_stream,
)
from app.modules.work.contracts import JobExecution
from app.runtime.native_admission import AdmissionTooLarge

from . import gcode_demand, records
from .kinds import group

logger = get_logger(__name__)

_DETERMINISTIC = {
    ThumbnailFailureReason.INVALID_SOURCE.value,
    ThumbnailFailureReason.UNSUPPORTED_FORMAT.value,
    ThumbnailFailureReason.UNSUPPORTED_CAPABILITY.value,
    ThumbnailFailureReason.NO_GEOMETRY.value,
    ThumbnailFailureReason.RESOURCE_LIMIT.value,
    ThumbnailFailureReason.RENDERER_NO_OUTPUT.value,
}


class ArtifactGone(Exception):
    """The Artifact was trashed or deleted; there is nothing to derive."""


@dataclass
class Outcome:
    """What one producer run did, per kind, for the Job's result."""

    kinds: dict[DerivativeKind, DerivativeState]

    def as_result(self) -> dict[str, Any]:
        return {"derivatives": dict(sorted(self.kinds.items()))}


def _announce(file_row: File, outcome: Outcome) -> Outcome:
    """Tell viewers of the Model that its Artifact's derivatives changed."""
    from app.modules.work import events

    assert file_row.id is not None
    for kind, state in outcome.kinds.items():
        events.derivative_changed(
            model_id=file_row.model_id, file_id=file_row.id, kind=kind, state=state
        )
    return outcome


def _live_file(session: Session, file_id: int) -> File:
    file_row = session.exec(select(File).where(File.id == file_id, live(File))).first()
    if file_row is None:
        raise ArtifactGone(str(file_id))
    return file_row


def _begin(
    file_id: int,
    definition: JobKind,
    *,
    execution: JobExecution | None = None,
    claimed: Callable[
        [Session, File, dict[DerivativeKind, records.DerivativeAttempt], SystemConfig],
        None,
    ]
    | None = None,
) -> tuple[File, dict[DerivativeKind, records.DerivativeAttempt]] | None:
    """Claim the kinds this Artifact still needs, in one transaction.

    ``claimed`` runs in that transaction once the claims are made, for work
    that needs the same locks: it shares the commit instead of taking the
    writer a second time.
    """
    from . import policy

    now = utcnow()
    with get_session_factory().scoped_session() as session:
        if execution is not None:
            records.require_execution(session, execution)
        config = policy.lock_enabled(session, definition)
        try:
            file_row = _live_file(session, file_id)
        except ArtifactGone:
            return None
        attempts = records.begin_group(
            session, file_row, definition, now=now, execution=execution
        )
        if claimed is not None:
            claimed(session, file_row, attempts, config)
        # Load what the caller reads while this transaction is still open: a
        # refresh after the commit is a second transaction.
        session.flush()
        session.refresh(file_row)
        session.expunge(file_row)
        session.commit()
    return file_row, attempts


def _metadata_row(session: Session, file_id: int) -> Metadata:
    row = session.exec(select(Metadata).where(Metadata.file_id == file_id)).first()
    if row is None:
        row = Metadata(file_id=file_id)
        session.add(row)
    return row


def _fail(
    attempt: records.DerivativeAttempt,
    reason: str,
    *,
    deterministic: bool,
    duration_ms: int | None = None,
    peak_rss_bytes: int | None = None,
    withdraw_geometry: bool = False,
) -> None:
    with get_session_factory().scoped_session() as session:
        records.mark_failed(
            session,
            attempt,
            reason,
            now=utcnow(),
            deterministic=deterministic,
            duration_ms=duration_ms,
            peak_rss_bytes=peak_rss_bytes,
        )
        if withdraw_geometry:
            # mark_failed claims the current attempt, source, recipe and execution
            # before withdrawing facts from the previous parser in this transaction.
            meta = _metadata_row(session, attempt.file_id)
            _apply_measurements(meta, MeshMeasurements.unavailable())
            session.add(meta)
        session.commit()


def _apply_measurements(meta: Metadata, measurements: MeshMeasurements) -> None:
    meta.bbox_x_mm = measurements.geometry.get("bbox_x_mm")
    meta.bbox_y_mm = measurements.geometry.get("bbox_y_mm")
    meta.bbox_z_mm = measurements.geometry.get("bbox_z_mm")
    count = measurements.geometry.get("triangle_count")
    meta.triangle_count = cast(int | None, count)
    apply_volume(meta, measurements.volume)


def _publish_thumbnail(
    file_row: File,
    image: bytes,
    *,
    attempt: records.DerivativeAttempt,
    normalize: bool,
    strategy: str,
    complete: bool,
    duration_ms: int | None = None,
    peak_rss_bytes: int | None = None,
    abort_on_failure: bool = False,
    preserve_frame: bool = False,
    renderer_encoded: bool = False,
    has_embedded_3mf_preview: bool | None = None,
    embedded_kind: PreviewImageKind = PreviewImageKind.SLICER_RENDER,
) -> DerivativeState:
    assert file_row.id is not None
    embedded_container = strategy == ThumbnailStrategy.EMBEDDED and is_container(
        file_row
    )
    try:
        if embedded_container and embedded_kind is PreviewImageKind.PHOTO:
            source_image = thumbnail.to_photo_webp(
                image, size=thumbnail.PhotoSize.THUMBNAIL
            )
            encoded = source_image.data
            width, height = source_image.width, source_image.height
        else:
            encoded = thumbnail.to_webp(
                image,
                normalize=normalize,
                preserve_frame=preserve_frame,
                renderer_encoded=renderer_encoded,
            )
            width = int(settings.model_thumbnail_width)
            height = round(width * 3 / 4)
    except ValueError:
        _fail(
            attempt,
            "invalid_source",
            deterministic=True,
        )
        if abort_on_failure:
            raise
        return DerivativeState.FAILED
    appearance = (
        preview_appearance().fingerprint
        if strategy != ThumbnailStrategy.EMBEDDED
        else None
    )
    recipe_tag = (
        f"{DerivativeKind.THUMBNAIL}:{attempt.recipe}:{attempt.token}"
        f":w{settings.model_thumbnail_width}"
        f":s{ThumbnailSupersample(settings.model_thumbnail_supersample).value}"
    )
    if appearance is not None:
        recipe_tag = f"{recipe_tag}:{appearance}"
    backend = get_backend()
    with get_session_factory().scoped_session() as session:
        try:
            prepared = prepare_thumbnail(
                session,
                backend,
                file_row,
                encoded,
                recipe_tag=recipe_tag,
            )
        except ThumbnailPublicationError, OperationError, OSError:
            session.rollback()
            logger.exception(
                "thumbnail publication failed", extra={"file_id": file_row.id}
            )
            _fail(
                attempt,
                "storage",
                deterministic=False,
            )
            if abort_on_failure:
                raise
            return DerivativeState.FAILED
        published = prepared.published
        fresh = records.mark_ready(
            session,
            attempt,
            now=utcnow(),
            storage_key=published.key,
            output={
                "sha256": published.sha256,
                "size": published.size,
                "etag": published.etag,
                "width": width,
                "height": height,
                "strategy": strategy,
                "complete": complete,
                **({"appearance": appearance} if appearance is not None else {}),
                **({"image_kind": embedded_kind.value} if embedded_container else {}),
            },
            duration_ms=duration_ms,
            peak_rss_bytes=peak_rss_bytes,
            has_embedded_3mf_preview=has_embedded_3mf_preview,
        )
        point_at(session, fresh, published.key)
        session.flush()
        adopt_thumbnail(session, prepared)
        session.commit()
    return DerivativeState.READY


def _embedded_3mf_cover(source: Path, file_id: int, source_bytes: int) -> bytes | None:
    from app.modules.media.mesh_observability import record_phases
    from app.modules.media.mesh_telemetry import MeshPhase, PhaseRecorder

    phases = PhaseRecorder()
    phases.start(MeshPhase.EMBEDDED, input_bytes=source_bytes)
    try:
        image = mesh_previews.extract_embedded_3mf_thumbnail(
            source, validate_image=True, file_type=FileType.THREE_MF.value
        )
        phases.finish(output_bytes=len(image) if image is not None else None)
        return image
    finally:
        phases.fail_active()
        record_phases(phases.snapshot(), file_id=file_id)


def _thumbnail_failure(
    attempt: records.DerivativeAttempt, reason: str | None
) -> DerivativeState:
    value = reason or ThumbnailFailureReason.RENDERER_NO_OUTPUT.value
    _fail(
        attempt,
        value,
        deterministic=value in _DETERMINISTIC,
    )
    return DerivativeState.FAILED


def _sliced_archive(path: Path) -> SlicedArchive | None:
    try:
        return inspect_sliced_archive(path)
    except EmbeddedGcodeError, zipfile.BadZipFile:
        # Keep the ordinary reader's error reporting for unrecognized archives.
        return None


def _sliced_cover(
    source: Path, sliced: SlicedArchive | None
) -> tuple[bytes, PreviewImageKind] | None:
    if sliced is None or not sliced.images:
        return None
    try:
        image = sliced.images[0]
        return read_archive_image(source, image), image.image_kind
    except EmbeddedGcodeError:
        return None


def _sliced_output(file: File, sliced: SlicedArchive) -> dict[str, Any]:
    return {
        "geometry": sliced.geometry.value,
        "source_sha256": file.sha256,
        "archive_images": [asdict(image) for image in sliced.images],
    }


def _publish_sliced_metadata(
    file_id: int, attempt: records.DerivativeAttempt, sliced: SlicedArchive
) -> None:
    with get_session_factory().scoped_session() as session:
        file, _ = records.claim_running(session, attempt)
        records.mark_ready(
            session,
            attempt,
            now=utcnow(),
            output={
                **_sliced_output(file, sliced),
                "plate_metadata": sliced.plate_metadata,
            },
        )
        row = _metadata_row(session, file_id)
        apply_volume(row, VolumeNotCalculated(VolumeNotCalculatedCause.NOT_APPLICABLE))
        row.bbox_x_mm = row.bbox_y_mm = row.bbox_z_mm = None
        row.triangle_count = None
        for name, value in sliced.metadata.items():
            setattr(row, name, value)
        session.add(row)
        session.commit()


def _skip_meshless(attempt: records.DerivativeAttempt) -> DerivativeState:
    with get_session_factory().scoped_session() as session:
        records.mark_skipped(
            session, attempt, SlicedGeometry.GCODE_ONLY.value, now=utcnow()
        )
        session.commit()
    return DerivativeState.SKIPPED


def _derive_mesh(
    file_id: int,
    *,
    execution: JobExecution | None = None,
    phases: _ProducePhases,
    render_scope: ExitStack,
) -> Outcome:
    """Publish each fenced basic output before optional fingerprint completion."""
    from app.modules.ingestion.extensions import extraction_options
    from app.modules.media.fingerprints import ALGORITHM_VERSION
    from app.modules.media.mesh_facts import FingerprintFailureCode
    from app.modules.media.mesh_protocol import (
        BasicOutput,
        GeometryOutput,
        ThumbnailOutput,
        ViewsReady,
        ViewsRefused,
    )

    from . import mesh_continuations, policy
    from .mesh_continuation_values import FingerprintPlan
    from .preview_publication import PassClaim

    plan: FingerprintPlan | None = None
    pending: mesh_continuations.MeshContinuation | None = None
    views: PassClaim | None = None
    recreate_embedded = False

    def resume(
        session: Session,
        claimed_file: File,
        claimed_kinds: dict[DerivativeKind, records.DerivativeAttempt],
        config: SystemConfig,
    ) -> None:
        # The claim already holds the Job, the generation and this Artifact:
        # durable fingerprint intent is resumed under those same locks.
        nonlocal pending, views, recreate_embedded, plan
        # The producer lock pins this configuration in the session. Use the
        # same snapshot for extraction, embedded covers and rendering, even
        # if a settings edit commits while the worker is starting.
        options = extraction_options(session)
        if options.get("include_fingerprint", False):
            plan = FingerprintPlan(
                ALGORITHM_VERSION, options.get("triangle_cap", MAX_ANALYSIS_FACES)
            )
        render_scope.enter_context(appearance_scope(policy.render_appearance(config)))
        if (
            claimed_file.file_type is FileType.THREE_MF
            and DerivativeKind.THUMBNAIL in claimed_kinds
        ):
            recreate_embedded = policy.effective_setting(
                config,
                policy.SettingName.RECREATE_EMBEDDED_COVERS,
            )
        pending = mesh_continuations.resume(
            session, claimed_file, plan, execution=execution
        )
        from . import preview_publication as publication

        # This pass loads the mesh anyway: its views share that load. A replay
        # whose basics already landed still finishes the views it stranded.
        assert claimed_file.id is not None
        if claimed_kinds or publication.stranded(session, claimed_file.id):
            views = publication.claim_for_pass(
                session, claimed_file, execution=execution
            )

    with phases.phase("claim"):
        begun = _begin(
            file_id, JobKind.DERIVATIVES_MESH, execution=execution, claimed=resume
        )
    if begun is None:
        return Outcome({})
    file_row, attempts = begun
    outcome: dict[DerivativeKind, DerivativeState] = {}
    if not attempts and pending is None and views is None:
        return Outcome(outcome)

    def published(kind: DerivativeKind, state: DerivativeState) -> None:
        outcome[kind] = state
        # Output ownership is already durable. Realtime delivery remains best effort.
        try:
            with phases.phase("announce"):
                _announce(file_row, Outcome({kind: state}))
        except Exception:  # noqa: BLE001 - a delivery failure cannot undo READY
            logger.warning(
                "mesh output notice failed", extra={"file_id": file_id, "kind": kind}
            )

    views_started = time.monotonic()
    views_settled = False

    cover_attempt = attempts.get(DerivativeKind.THUMBNAIL)
    check_embedded = (
        cover_attempt is not None and file_row.file_type is FileType.THREE_MF
    )
    embedded_checked = False
    embedded = None
    embedded_kind = PreviewImageKind.SLICER_RENDER

    def publish_embedded(image: bytes) -> None:
        assert cover_attempt is not None
        with phases.phase("publish_thumbnail"):
            state = _publish_thumbnail(
                file_row,
                image,
                attempt=cover_attempt,
                normalize=True,
                strategy=ThumbnailStrategy.EMBEDDED.value,
                complete=True,
                has_embedded_3mf_preview=True,
                embedded_kind=embedded_kind,
            )
        published(DerivativeKind.THUMBNAIL, state)

    def publish(frame: BasicOutput) -> None:
        nonlocal pending, views_settled
        if isinstance(frame, ViewsReady | ViewsRefused):
            from . import preview_publication as publication

            if views is None or views_settled:
                raise ValueError("unexpected_mesh_views_output")
            views_settled = True
            with phases.phase("publish_views"):
                state = publication.publish_pass(
                    file_row, views.attempt, frame, started=views_started
                )
            if state is not None:
                published(DerivativeKind.PREVIEWS, state)
            return
        if isinstance(frame, GeometryOutput):
            kind = DerivativeKind.METADATA
            if kind not in attempts or kind in outcome:
                raise ValueError("unexpected_mesh_geometry_output")
            authority = attempts[kind]
            with (
                phases.phase("publish_metadata"),
                get_session_factory().scoped_session() as session,
            ):
                if plan is not None:
                    pending = mesh_continuations.create(session, authority, plan)
                if isinstance(frame.outcome, GeometryReady):
                    records.mark_ready(
                        session,
                        authority,
                        now=utcnow(),
                        output={"triangle_count": frame.geometry["triangle_count"]},
                        duration_ms=frame.duration_ms,
                        peak_rss_bytes=frame.peak_rss_bytes,
                    )
                    meta = _metadata_row(session, file_id)
                    _apply_measurements(
                        meta, MeshMeasurements(frame.geometry, frame.volume)
                    )
                    session.add(meta)
                    state = DerivativeState.READY
                else:
                    reason = frame.outcome.reason
                    records.mark_failed(
                        session,
                        authority,
                        reason.value,
                        now=utcnow(),
                        deterministic=reason.value in _DETERMINISTIC,
                        duration_ms=frame.duration_ms,
                        peak_rss_bytes=frame.peak_rss_bytes,
                    )
                    if reason is ThumbnailFailureReason.UNSUPPORTED_CAPABILITY:
                        meta = _metadata_row(session, file_id)
                        _apply_measurements(meta, MeshMeasurements.unavailable())
                        session.add(meta)
                    state = DerivativeState.FAILED
                session.commit()
            published(kind, state)
        elif isinstance(frame, ThumbnailOutput):
            kind = DerivativeKind.THUMBNAIL
            if kind not in attempts or kind in outcome:
                raise ValueError("unexpected_mesh_thumbnail_output")
            if frame.image is None and embedded is not None:
                publish_embedded(embedded)
                return
            with phases.phase("publish_thumbnail"):
                state = (
                    _thumbnail_failure(
                        attempts[kind],
                        frame.failure_reason.value if frame.failure_reason else None,
                    )
                    if frame.image is None
                    else _publish_thumbnail(
                        file_row,
                        frame.image,
                        attempt=attempts[kind],
                        normalize=True,
                        preserve_frame=frame.strategy is ThumbnailStrategy.FULL,
                        strategy=frame.strategy.value,
                        renderer_encoded=frame.strategy
                        in (
                            ThumbnailStrategy.FULL,
                            ThumbnailStrategy.STREAMING,
                            ThumbnailStrategy.FALLBACK,
                        ),
                        complete=frame.coverage.preview
                        in (
                            PreviewCoverage.COMPLETE,
                            PreviewCoverage.DOCUMENT_SUPPLIED,
                        ),
                        duration_ms=frame.duration_ms,
                        peak_rss_bytes=frame.peak_rss_bytes,
                        abort_on_failure=True,
                        has_embedded_3mf_preview=(embedded is not None)
                        if check_embedded
                        else None,
                    )
                )
            published(kind, state)
        else:
            raise TypeError("unknown_mesh_basic_output")

    try:
        try:
            with ExitStack() as stack:
                from app.modules.media import thumbnail_handoff
                from app.modules.media.thumbnail_packet import MAX_PACKET_BYTES

                width = int(settings.model_thumbnail_width)
                handoff_plan = (
                    thumbnail_handoff.plan(
                        width, round(width * 3 / 4), file_row.size_bytes
                    )
                    if DerivativeKind.THUMBNAIL in attempts and plan is None
                    else None
                )
                output_bytes = MAX_PACKET_BYTES if handoff_plan is not None else 0
                reserve_started = time.monotonic_ns()
                prepared = stack.enter_context(
                    reserve_sources((resolve(file_row),), output_bytes=output_bytes)
                )
                phases.ns["reserve_prepared"] = time.monotonic_ns() - reserve_started
                reserve_started = time.monotonic_ns()
                claim = CapacityManager(get_session_factory()).reserve(
                    f"derive:mesh:{file_id}:{time.monotonic_ns()}",
                    [
                        CapacityResource.for_path(
                            prepared.directory,
                            file_row.size_bytes * 5 + output_bytes + 16 * 1024**2,
                            role="mesh source preparation and rendering",
                        ),
                    ],
                    transient=True,
                )
                phases.ns["reserve_capacity"] = time.monotonic_ns() - reserve_started
                stack.callback(claim.release)
                with phases.phase("materialize"):
                    (source,) = stack.enter_context(
                        prepared.materialize(capacity_claimed=True)
                    )
                sliced = (
                    _sliced_archive(source)
                    if file_row.file_type is FileType.THREE_MF
                    else None
                )
                if check_embedded:
                    with phases.phase("embedded_cover"):
                        archive_cover = _sliced_cover(source, sliced)
                        if archive_cover is not None:
                            embedded, embedded_kind = archive_cover
                        else:
                            embedded = _embedded_3mf_cover(
                                source, file_id, file_row.size_bytes
                            )
                    embedded_checked = True
                    if embedded is not None and not recreate_embedded:
                        publish_embedded(embedded)
                need_thumbnail = (
                    cover_attempt is not None
                    and DerivativeKind.THUMBNAIL not in outcome
                )
                if sliced is not None:
                    if authority := attempts.get(DerivativeKind.METADATA):
                        _publish_sliced_metadata(file_id, authority, sliced)
                        published(DerivativeKind.METADATA, DerivativeState.READY)
                    if views is not None:
                        state = _skip_meshless(views.attempt)
                        views_settled = True
                        published(DerivativeKind.PREVIEWS, state)
                    if need_thumbnail and cover_attempt is not None:
                        if embedded is not None:
                            publish_embedded(embedded)
                        else:
                            published(
                                DerivativeKind.THUMBNAIL, _skip_meshless(cover_attempt)
                            )
                    return Outcome(outcome)
                if not (
                    need_thumbnail
                    or DerivativeKind.METADATA in attempts
                    or pending is not None
                    or views is not None
                ):
                    return Outcome(outcome)
                request = ThumbnailRequest(
                    path=source,
                    file_type=file_row.file_type.value,
                    include_geometry=DerivativeKind.METADATA in attempts,
                    include_thumbnail=need_thumbnail,
                    check_embedded_3mf_preview=False,
                    reason="derivative",
                    output_format="WEBP",
                    include_fingerprint=plan is not None
                    and (DerivativeKind.METADATA in attempts or pending is not None),
                    triangle_cap=plan.triangle_cap
                    if plan is not None
                    else MAX_ANALYSIS_FACES,
                    views=views.request if views is not None else None,
                )
                result = None
                try:
                    # Decode once under one native admission. Independent output
                    # consumers share source arrays; the GPU handoff starts after
                    # clean worker exit releases its native memory reservation.
                    with phases.phase("generate"):
                        if need_thumbnail and handoff_plan is not None:
                            handoff = stack.enter_context(
                                thumbnail_handoff.reserve(
                                    handoff_plan, prepared.directory
                                )
                            )
                            result = mesh_isolation.generate(
                                request, on_output=publish, handoff=handoff
                            )
                        else:
                            result = mesh_isolation.generate(request, on_output=publish)
                    if result is not None and result.fingerprint_result is not None:
                        if pending is None:
                            raise RuntimeError(
                                "fingerprint_completion_without_pending_input"
                            )
                        try:
                            with get_session_factory().scoped_session() as session:
                                mesh_continuations.complete(
                                    session, pending, result.fingerprint_result
                                )
                                session.commit()
                        except records.AttemptSuperseded:
                            raise
                        except Exception:  # noqa: BLE001 - basics are already durable
                            logger.exception(
                                "fingerprint publication failed",
                                extra={"file_id": file_id},
                            )
                            with get_session_factory().scoped_session() as session:
                                mesh_continuations.defer(
                                    session,
                                    pending,
                                    FingerprintFailureCode.WORKER_FAILED,
                                )
                                session.commit()
                finally:
                    # Clear active-frame ownership before the host reservation exits,
                    # including publication and continuation failures.
                    del result

        except records.AttemptSuperseded:
            return Outcome(outcome)
        except (
            ArtifactContentError,
            MeshWorkerError,
            AdmissionTooLarge,
            TimeoutError,
        ) as exc:
            reason = (
                ThumbnailFailureReason.TIMEOUT.value
                if isinstance(exc, TimeoutError)
                else ThumbnailFailureReason.RESOURCE_LIMIT.value
                if isinstance(exc, AdmissionTooLarge)
                else exc.reason.value
                if isinstance(exc, MeshWorkerError)
                else "invalid_source"
            )
            logger.warning(
                "mesh derivation failed in its worker",
                extra={"file_id": file_id, "reason": reason},
            )
            if check_embedded and DerivativeKind.THUMBNAIL not in outcome:
                try:
                    if not embedded_checked:
                        # Capacity or worker admission can fail before probing.
                        # The bounded archive read is independent of mesh loading.
                        with resolve(file_row).materialize() as source:
                            embedded = _embedded_3mf_cover(
                                source, file_id, file_row.size_bytes
                            )
                    if embedded is not None:
                        publish_embedded(embedded)
                except ArtifactContentError:
                    pass
                except records.AttemptSuperseded:
                    return Outcome(outcome)
            if views is not None and not views_settled:
                from . import preview_publication as publication

                views_settled = True
                state = publication.fail_pass(views.attempt, reason)
                if state is not None:
                    published(DerivativeKind.PREVIEWS, state)
            for kind, authority in attempts.items():
                if kind in outcome:
                    continue
                try:
                    _fail(
                        authority,
                        reason,
                        deterministic=isinstance(
                            exc, MeshWorkerError | AdmissionTooLarge
                        )
                        and reason in _DETERMINISTIC,
                    )
                except records.AttemptSuperseded:
                    break
                published(kind, DerivativeState.FAILED)
            if pending is not None:
                failure_code = (
                    FingerprintFailureCode.TIMEOUT
                    if reason == ThumbnailFailureReason.TIMEOUT.value
                    else FingerprintFailureCode.RESOURCE_LIMIT
                    if reason == ThumbnailFailureReason.RESOURCE_LIMIT.value
                    else FingerprintFailureCode.SOURCE_UNAVAILABLE
                    if isinstance(exc, ArtifactContentError)
                    else FingerprintFailureCode.WORKER_FAILED
                )
                try:
                    with get_session_factory().scoped_session() as session:
                        mesh_continuations.defer(session, pending, failure_code)
                        session.commit()
                except records.AttemptSuperseded:
                    pass
        return Outcome(outcome)
    finally:
        # Any exit that did not settle the claimed views (a crash, a superseded
        # cover) gives them back untouched, so the batch renders them at once.
        if views is not None and not views_settled:
            from . import preview_publication as publication

            publication.release_pass(views)


def _replace_material_requirements(
    session: Session, file_id: int, requirements: Any
) -> None:
    session.execute(
        delete(ArtifactMaterialRequirement).where(
            ArtifactMaterialRequirement.file_id == file_id  # type: ignore[arg-type]
        )
    )
    if not isinstance(requirements, list):
        return
    for requirement in requirements:
        if not isinstance(requirement, dict):
            continue
        material_type = requirement.get("material_type")
        if not isinstance(material_type, str) or not material_type.strip():
            continue
        session.add(
            ArtifactMaterialRequirement(
                file_id=file_id,
                tool_index=int(requirement.get("tool_index") or 0),
                material_type=material_type.strip(),
                color_hex=requirement.get("color_hex"),
            )
        )


def _derive_gcode(file_id: int, *, execution: JobExecution | None = None) -> Outcome:
    """Slicer metadata, captured settings and the embedded thumbnail."""
    begun = _begin(file_id, JobKind.DERIVATIVES_GCODE, execution=execution)
    if begun is None:
        return Outcome({})
    file_row, attempts = begun
    needed = attempts.keys()
    outcome: dict[DerivativeKind, DerivativeState] = {}
    if not needed:
        return Outcome(outcome)
    started = time.monotonic()
    meta: dict[str, Any] = {}
    captured = CapturedSettings()
    plain_demand = None
    plate_metadata: list[dict[str, Any]] = []
    image: bytes | None = None
    embedded_kind = PreviewImageKind.SLICER_RENDER
    filament_count = None
    slice_filaments: dict[int, list[dict[str, Any]]] = {}
    sliced = None
    try:
        with resolve(file_row).materialize() as source:
            sliced = _sliced_archive(source) if is_container(file_row) else None
            if DerivativeKind.METADATA in needed:
                try:
                    if file_row.file_type is FileType.RESIN:
                        meta = resin.parse(source)
                    elif is_container(file_row):
                        plates = list_embedded_gcode_plates(source)
                        if plates:
                            filament_count, slice_filaments = read_plate_filaments(
                                source
                            )
                            for number in plates:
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
                                    plate_metadata.append(
                                        {"number": number, "metadata": parsed}
                                    )
                                    if len(plates) == 1:
                                        captured = capture_settings(toolpath)
                            if len(plate_metadata) == 1:
                                meta = plate_metadata[0]["metadata"]
                            else:
                                # Estimates describe one plate, even if two happen to match.
                                per_plate = {
                                    "estimated_time_s",
                                    "filament_weight_g",
                                    "filament_length_mm",
                                    "filament_cost",
                                }
                                first = plate_metadata[0]["metadata"]
                                meta = {
                                    key: value
                                    if key not in per_plate
                                    and all(
                                        plate["metadata"][key] == value
                                        for plate in plate_metadata[1:]
                                    )
                                    else None
                                    for key, value in first.items()
                                }
                        else:
                            with get_session_factory().scoped_session() as session:
                                records.mark_skipped(
                                    session,
                                    attempts[DerivativeKind.METADATA],
                                    "no_sliced_plates",
                                    now=utcnow(),
                                )
                                session.commit()
                            outcome[DerivativeKind.METADATA] = DerivativeState.SKIPPED
                    else:
                        meta = gcode_parser.parse(source)
                        captured = capture_settings(source)
                        if gcode_demand.plain_gcode(file_row):
                            plain_demand = read_print_demand(
                                source,
                                source_sha256=file_row.sha256,
                                checkpoint=checkpoint,
                            )
                except ResinFormatError, EmbeddedGcodeError:
                    _fail(
                        attempts[DerivativeKind.METADATA],
                        "invalid_source",
                        deterministic=True,
                    )
                    outcome[DerivativeKind.METADATA] = DerivativeState.FAILED
            if DerivativeKind.THUMBNAIL in needed:
                try:
                    if file_row.file_type is FileType.RESIN:
                        image = resin.extract(source)
                    elif is_container(file_row):
                        archive_cover = _sliced_cover(source, sliced)
                        if archive_cover is not None:
                            image, embedded_kind = archive_cover
                        else:
                            image = mesh_previews.extract_embedded_3mf_thumbnail(
                                source, file_type="3mf"
                            )
                    else:
                        image = thumbnail.extract(source)
                except ResinFormatError, EmbeddedGcodeError:
                    _fail(
                        attempts[DerivativeKind.THUMBNAIL],
                        "invalid_source",
                        deterministic=True,
                    )
                    outcome[DerivativeKind.THUMBNAIL] = DerivativeState.FAILED
    except ArtifactContentError:
        for kind in needed:
            _fail(attempts[kind], "invalid_source", deterministic=False)
            outcome[kind] = DerivativeState.FAILED
        return Outcome(outcome)
    duration_ms = int((time.monotonic() - started) * 1000)

    if DerivativeKind.METADATA in needed and DerivativeKind.METADATA not in outcome:
        from app.modules.printing.expenses import jobs as settlement_jobs
        from app.modules.printing.expenses import late_material
        from app.modules.printing.profile_detection import upsert_detected_profiles

        with get_session_factory().scoped_session() as session:
            published_file = records.mark_ready(
                session,
                attempts[DerivativeKind.METADATA],
                now=utcnow(),
                output={
                    "slicer": meta.get("slicer_name"),
                    "slicer_settings": asdict(captured),
                    "plate_metadata": plate_metadata,
                    **(
                        gcode_demand.publication(file_row, plain_demand)
                        if plain_demand is not None
                        else {}
                    ),
                    **(_sliced_output(file_row, sliced) if sliced is not None else {}),
                },
                duration_ms=duration_ms,
            )
            row = _metadata_row(session, file_id)
            apply_volume(
                row, VolumeNotCalculated(VolumeNotCalculatedCause.NOT_APPLICABLE)
            )
            for name, value in meta.items():
                if name in Metadata.model_fields and name not in {
                    "id",
                    "file_id",
                    "created_at",
                }:
                    setattr(row, name, value)
            session.add(row)
            _replace_material_requirements(
                session,
                file_id,
                None if is_container(file_row) else meta.get("material_requirements"),
            )
            if is_container(file_row):
                session.exec(delete(FilePlate).where(col(FilePlate.file_id) == file_id))
                for details in plate_metadata:
                    number = details["number"]
                    plate = FilePlate(
                        file_id=file_id,
                        number=number,
                        object_count=0,
                        project_filament_count=filament_count,
                    )
                    session.add(plate)
                    session.flush()
                    assert plate.id is not None
                    entries = slice_filaments.get(number)
                    if entries is None:
                        entries = details["metadata"].get("material_requirements") or []
                    for entry in entries:
                        session.add(
                            FilePlateMaterialRequirement(plate_id=plate.id, **entry)
                        )
            if published_file.file_type is FileType.GCODE:
                late_material.publish(
                    session,
                    published_file,
                    meta,
                    plate_metadata,
                    slice_filaments,
                    request=settlement_jobs.request,
                )
            session.commit()
            try:
                if file_row.file_type is not FileType.RESIN:
                    upsert_detected_profiles(session, meta)
            except Exception:  # noqa: BLE001 - a detected profile is optional
                session.rollback()
                logger.exception("profile detection failed", extra={"file_id": file_id})
        outcome[DerivativeKind.METADATA] = DerivativeState.READY

    try:
        if (
            DerivativeKind.THUMBNAIL in needed
            and DerivativeKind.THUMBNAIL not in outcome
        ):
            if image is None:
                with get_session_factory().scoped_session() as session:
                    records.mark_skipped(
                        session,
                        attempts[DerivativeKind.THUMBNAIL],
                        "no_embedded_thumbnail",
                        now=utcnow(),
                    )
                    session.commit()
                outcome[DerivativeKind.THUMBNAIL] = DerivativeState.SKIPPED
            else:
                outcome[DerivativeKind.THUMBNAIL] = _publish_thumbnail(
                    file_row,
                    image,
                    attempt=attempts[DerivativeKind.THUMBNAIL],
                    normalize=False,
                    strategy=ThumbnailStrategy.EMBEDDED.value,
                    complete=True,
                    duration_ms=duration_ms,
                    embedded_kind=embedded_kind,
                )
    except records.AttemptSuperseded:
        # Earlier kinds committed independently and still deserve their notice.
        pass
    return Outcome(outcome)


def _derive_toolpath(file_id: int, *, execution: JobExecution | None = None) -> Outcome:
    """A converted ASCII toolpath for a binary G-code Artifact."""
    from app.modules.media import toolpath

    begun = _begin(file_id, JobKind.DERIVATIVES_TOOLPATH, execution=execution)
    if begun is None:
        return Outcome({})
    file_row, attempts = begun
    needed = attempts.keys()
    recipe = group(JobKind.DERIVATIVES_TOOLPATH).recipes_for(file_row.file_type)[
        DerivativeKind.TOOLPATH
    ]
    if DerivativeKind.TOOLPATH not in needed:
        return Outcome({})
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="printstash-toolpath-") as directory:
        try:
            output = toolpath.convert(file_row, Path(directory))
        except OperationError as exc:
            deterministic = exc.kind.value in {
                "unprocessable",
                "too_large",
                "not_found",
            }
            _fail(
                attempts[DerivativeKind.TOOLPATH],
                exc.code,
                deterministic=deterministic,
            )
            return Outcome({DerivativeKind.TOOLPATH: DerivativeState.FAILED})
        except ArtifactContentError:
            _fail(
                attempts[DerivativeKind.TOOLPATH],
                "invalid_source",
                deterministic=False,
            )
            return Outcome({DerivativeKind.TOOLPATH: DerivativeState.FAILED})
        backend = get_backend()
        key = backend.blob_key(
            "_derivatives",
            0,
            f"{file_row.sha256}-toolpath-r{recipe}-{attempts[DerivativeKind.TOOLPATH].token}.gcode",
        )
        with get_session_factory().scoped_session() as session:
            candidate = prepare_file(
                session,
                backend,
                key,
                output,
                object_kind="toolpath",
                sha256=None,
                move=True,
            )
            receipt = candidate.receipt
            records.mark_ready(
                session,
                attempts[DerivativeKind.TOOLPATH],
                now=utcnow(),
                storage_key=receipt.key,
                output={"size": receipt.size},
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            session.flush()
            adopt_publication(session, candidate)
            session.commit()
    return Outcome({DerivativeKind.TOOLPATH: DerivativeState.READY})


def _announced(produce):
    def run(file_id: int, *, execution: JobExecution | None = None) -> Outcome:
        try:
            outcome = produce(file_id, execution=execution)
        except records.AttemptSuperseded:
            # A newer intent owns the row. The scoped session rolled back all
            # output SQL, retaining durable byte receipts for reconciliation.
            return Outcome({})
        if outcome.kinds:
            with get_session_factory().scoped_session() as session:
                file_row = session.get(File, file_id)
                if file_row is not None:
                    session.expunge(file_row)
            if file_row is not None:
                _announce(file_row, outcome)
        return outcome

    run.__doc__ = produce.__doc__
    return run


class _ProducePhases:
    """Main-process time of one mesh produce step, by phase (audit B2).

    The worker's own time and the memory-admission wait are logged by native
    supervision under the same Job; what remains of the step is this process's
    preparation, publication and cleanup, which these phases name.
    """

    def __init__(self) -> None:
        self._started = time.monotonic_ns()
        self.ns: dict[str, int] = {}

    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        started = time.monotonic_ns()
        try:
            yield
        finally:
            self.ns[name] = self.ns.get(name, 0) + time.monotonic_ns() - started

    def log(self, file_id: int) -> None:
        from app.core.execution_scope import current_execution

        execution = current_execution()
        logger.info(
            "mesh_produce %s",
            json.dumps(
                {
                    "version": 1,
                    "job_id": execution.job_id if execution is not None else None,
                    "job_execution_id": execution.execution_id
                    if execution is not None
                    else None,
                    "file_id": file_id,
                    "total_ns": time.monotonic_ns() - self._started,
                    "phases_ns": self.ns,
                },
                separators=(",", ":"),
            ),
        )


def derive_mesh(file_id: int, *, execution: JobExecution | None = None) -> Outcome:
    phases = _ProducePhases()
    try:
        with ExitStack() as scope:
            return _derive_mesh(
                file_id, execution=execution, phases=phases, render_scope=scope
            )
    except records.AttemptSuperseded:
        return Outcome({})
    finally:
        phases.log(file_id)


def _derive_plates(file_id: int, *, execution: JobExecution | None = None) -> Outcome:
    """The plates a slicer project 3MF lays out, or ``skipped`` without any."""
    from app.modules.media import three_mf_plates
    from app.modules.media.three_mf_package import NoProjectMetadata

    from . import project_metadata

    begun = _begin(file_id, JobKind.DERIVATIVES_PLATES, execution=execution)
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
        _fail(attempt, "invalid_source", deterministic=False)
        return Outcome({DerivativeKind.PLATES: DerivativeState.FAILED})
    except three_mf_plates.PlateLayoutError as exc:
        _fail(attempt, exc.failure.value, deterministic=True)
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
                output={"plates": len(layout.plates)},
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            states = {DerivativeKind.PLATES: DerivativeState.READY}
        # Rows from an earlier recipe or bytes never outlive the current outcome.
        session.exec(delete(FilePlate).where(col(FilePlate.file_id) == file_id))
        for plate in layout.plates if layout is not None else ():
            session.add(
                FilePlate(
                    file_id=file_id,
                    number=plate.number,
                    name=plate.name,
                    object_count=plate.object_count,
                    image_member=plate.image_member,
                    min_x=plate.region.min_x,
                    min_y=plate.region.min_y,
                    max_x=plate.region.max_x,
                    max_y=plate.region.max_y,
                )
            )
        session.commit()
    return Outcome(states)


def _derive_project_profile(
    file_id: int, *, execution: JobExecution | None = None
) -> Outcome:
    from app.modules.media.three_mf_package import NoProjectMetadata
    from app.modules.media.three_mf_profile import ProfileError, inspect_profile

    from . import project_metadata

    begun = _begin(file_id, JobKind.DERIVATIVES_PROJECT_PROFILE, execution=execution)
    if begun is None or DerivativeKind.PROJECT_PROFILE not in begun[1]:
        return Outcome({})
    file_row, attempts = begun
    attempt = attempts[DerivativeKind.PROJECT_PROFILE]
    started = time.monotonic()
    try:
        with resolve(file_row).materialize() as source:
            profile = inspect_profile(source)
    except ArtifactContentError:
        _fail(attempt, "invalid_source", deterministic=False)
        return Outcome({DerivativeKind.PROJECT_PROFILE: DerivativeState.FAILED})
    except ProfileError as exc:
        _fail(attempt, exc.failure.value, deterministic=True)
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


derive_project_profile = _announced(_derive_project_profile)
derive_gcode = _announced(_derive_gcode)
derive_plates = _announced(_derive_plates)
derive_toolpath = _announced(_derive_toolpath)


def _viewer_output(
    file_id: int,
    *,
    execution: JobExecution | None,
    definition: JobKind,
    kind: DerivativeKind,
    name: str,
    suffix: str,
    encode: Callable[[PreparedSTL, Path], AbstractContextManager[PreparedSTL]]
    | None = None,
) -> Outcome:
    """Publish what the 3D viewer reads for one Artifact.

    The source is prepared as STL in a supervised worker (an STL source is
    copied as uploaded). ``encode`` turns that STL into the published output in
    a second worker; without it the STL itself is published. ``name`` spells
    the storage key and the capacity roles.
    """
    begun = _begin(file_id, definition, execution=execution)
    if begun is None or kind not in begun[1]:
        return Outcome({})
    file, attempts = begun
    attempt = attempts[kind]
    started = time.monotonic()

    def failed(reason: ThumbnailFailureReason, *, deterministic: bool) -> Outcome:
        _fail(
            attempt,
            reason.value,
            deterministic=deterministic,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        return Outcome({kind: DerivativeState.FAILED})

    def require_current_execution() -> None:
        checkpoint(force=True)
        if execution is not None:
            with get_session_factory().scoped_session() as session:
                records.require_execution(session, execution)

    output_limit = stl_isolation.MAX_STL_BYTES
    # The prepared STL and, when encoded, the output beside it.
    staged = output_limit * (2 if encode is not None else 1)
    preparation, publication = (
        ("mesh source preparation and conversion", "derived STL publication")
        if encode is None
        else ("mesh source preparation and encoding", "viewer mesh publication")
    )
    try:
        with (
            reserve_sources((resolve(file),), output_bytes=output_limit) as prepared,
            CapacityManager(get_session_factory()).hold(
                f"derive:{name}:{file_id}:{time.monotonic_ns()}",
                [
                    CapacityResource.for_path(
                        prepared.directory,
                        file.size_bytes * 2 + staged,
                        role=preparation,
                    ),
                    vault_allocation(output_limit, role=publication),
                ],
                transient=True,
            ),
            prepared.materialize(capacity_claimed=True) as sources,
        ):
            (source,) = sources
            require_current_execution()
            if (
                file.file_type is FileType.THREE_MF
                and _sliced_archive(source) is not None
            ):
                return Outcome({kind: _skip_meshless(attempt)})
            with (
                stl_isolation.prepare_stl(
                    source,
                    file_type=file.file_type.value,
                    expected_sha256=file.sha256,
                    workspace=prepared.directory,
                ) as stl,
                (
                    encode(stl, prepared.directory)
                    if encode is not None
                    else nullcontext(stl)
                ) as output,
            ):
                require_current_execution()
                backend = get_backend()
                key = backend.blob_key(
                    "_derivatives",
                    0,
                    f"{file.sha256}-{name}-r{attempt.recipe}-{attempt.token}{suffix}",
                )
                with get_session_factory().scoped_session() as session:
                    candidate = prepare_stream(
                        session,
                        backend,
                        key,
                        output.stream,
                        expected_size=output.size,
                        sha256=output.sha256,
                        object_kind=kind.value,
                    )
                    receipt = candidate.receipt
                    output.verify()
                    if receipt.size != output.size:
                        raise MeshWorkerError(ThumbnailFailureReason.STORAGE)
                    records.mark_ready(
                        session,
                        attempt,
                        now=utcnow(),
                        storage_key=receipt.key,
                        output={"size": receipt.size},
                        duration_ms=int((time.monotonic() - started) * 1000),
                    )
                    session.flush()
                    adopt_publication(session, candidate)
                    session.commit()
    except (MeshWorkerError, AdmissionTooLarge) as exc:
        reason = (
            ThumbnailFailureReason.RESOURCE_LIMIT
            if isinstance(exc, AdmissionTooLarge)
            else exc.reason
        )
        return failed(
            reason,
            deterministic=reason
            in {
                ThumbnailFailureReason.RESOURCE_LIMIT,
                ThumbnailFailureReason.INVALID_SOURCE,
                ThumbnailFailureReason.UNSUPPORTED_FORMAT,
                ThumbnailFailureReason.UNSUPPORTED_CAPABILITY,
                ThumbnailFailureReason.NO_GEOMETRY,
            },
        )
    except ArtifactContentError:
        return failed(ThumbnailFailureReason.INVALID_SOURCE, deterministic=True)
    except OSError, StorageCollisionError:
        return failed(ThumbnailFailureReason.STORAGE, deterministic=False)
    return Outcome({kind: DerivativeState.READY})


def _derive_viewer_stl(
    file_id: int, *, execution: JobExecution | None = None
) -> Outcome:
    return _viewer_output(
        file_id,
        execution=execution,
        definition=JobKind.DERIVATIVES_VIEWER_STL,
        kind=DerivativeKind.VIEWER_STL,
        name="viewer-stl",
        suffix=".stl",
    )


def _derive_viewer_mesh(
    file_id: int, *, execution: JobExecution | None = None
) -> Outcome:
    from app.modules.media.viewer_mesh import prepare_viewer_mesh

    return _viewer_output(
        file_id,
        execution=execution,
        definition=JobKind.DERIVATIVES_VIEWER_MESH,
        kind=DerivativeKind.VIEWER_MESH,
        name="viewer-mesh",
        suffix=".psvm",
        encode=lambda stl, workspace: prepare_viewer_mesh(stl, workspace=workspace),
    )


derive_viewer_stl = _announced(_derive_viewer_stl)
derive_viewer_mesh = _announced(_derive_viewer_mesh)


def _derive_native_package(
    file_id: int,
    *,
    execution: JobExecution | None,
    definition: JobKind,
    kind: DerivativeKind,
    name: str,
    output_limit: Callable[[int], int],
    prepare: Callable[
        [File, Path, Path], AbstractContextManager[tuple[PreparedSTL, dict[str, Any]]]
    ],
    deterministic: frozenset[str],
) -> Outcome:
    """Publish the package a native entry point writes for one Artifact.

    ``prepare(file, source, workspace)`` converts the materialized source in a
    supervised worker and yields the verified output with what the record
    says about it; it refuses with :class:`MeshWorkerError` or
    :class:`ProjectConversionError`. ``deterministic`` holds the reasons that a retry of
    the same bytes cannot change. ``name`` spells the storage key and roles.
    """
    begun = _begin(file_id, definition, execution=execution)
    if begun is None or kind not in begun[1]:
        return Outcome({})
    file, attempts = begun
    attempt = attempts[kind]
    started = time.monotonic()

    def failed(reason: str, *, deterministic: bool) -> Outcome:
        _fail(
            attempt,
            reason,
            deterministic=deterministic,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        return Outcome({kind: DerivativeState.FAILED})

    def require_current_execution() -> None:
        checkpoint(force=True)
        if execution is not None:
            with get_session_factory().scoped_session() as session:
                records.require_execution(session, execution)

    label = name.replace("-", " ")
    limit = output_limit(file.size_bytes)
    try:
        with (
            reserve_sources((resolve(file),), output_bytes=limit) as prepared,
            CapacityManager(get_session_factory()).hold(
                f"derive:{name}:{file_id}:{time.monotonic_ns()}",
                [
                    CapacityResource.for_path(
                        prepared.directory,
                        file.size_bytes + limit,
                        role=f"{label} source preparation and conversion",
                    ),
                    vault_allocation(limit, role=f"{label} publication"),
                ],
                transient=True,
            ),
            prepared.materialize(capacity_claimed=True) as sources,
        ):
            (source,) = sources
            require_current_execution()
            with prepare(file, source, prepared.directory) as (output, described):
                require_current_execution()
                backend = get_backend()
                key = backend.blob_key(
                    "_derivatives",
                    0,
                    f"{file.sha256}-{name}-r{attempt.recipe}-{attempt.token}.3mf",
                )
                with get_session_factory().scoped_session() as session:
                    candidate = prepare_stream(
                        session,
                        backend,
                        key,
                        output.stream,
                        expected_size=output.size,
                        sha256=output.sha256,
                        object_kind=kind.value,
                    )
                    receipt = candidate.receipt
                    output.verify()
                    if receipt.size != output.size:
                        raise MeshWorkerError(ThumbnailFailureReason.STORAGE)
                    records.mark_ready(
                        session,
                        attempt,
                        now=utcnow(),
                        storage_key=receipt.key,
                        output={"size": receipt.size, **described},
                        duration_ms=int((time.monotonic() - started) * 1000),
                    )
                    session.flush()
                    adopt_publication(session, candidate)
                    session.commit()
    except AdmissionTooLarge:
        return failed(ThumbnailFailureReason.RESOURCE_LIMIT.value, deterministic=True)
    except (MeshWorkerError, ProjectConversionError) as exc:
        reason = exc.reason.value
        return failed(reason, deterministic=reason in deterministic)
    except ArtifactContentError:
        return failed(ThumbnailFailureReason.INVALID_SOURCE.value, deterministic=True)
    except OSError, StorageCollisionError:
        return failed(ThumbnailFailureReason.STORAGE.value, deterministic=False)
    return Outcome({kind: DerivativeState.READY})


# A retry of the same bytes cannot change these; the others may pass later.
_PACKAGE_DETERMINISTIC = frozenset(
    reason.value
    for reason in (
        ThumbnailFailureReason.RESOURCE_LIMIT,
        ThumbnailFailureReason.INVALID_SOURCE,
        ThumbnailFailureReason.UNSUPPORTED_FORMAT,
        ThumbnailFailureReason.UNSUPPORTED_CAPABILITY,
        ThumbnailFailureReason.NO_GEOMETRY,
    )
)


@contextmanager
def _canonical_3mf_package(
    file: File, source: Path, workspace: Path
) -> Iterator[tuple[PreparedSTL, dict[str, Any]]]:
    from app.modules.media import canonical_3mf

    source_format = {
        FileType.STL: canonical_3mf.SourceFormat.STL,
        FileType.THREE_MF: canonical_3mf.SourceFormat.THREE_MF,
    }[file.file_type]
    with canonical_3mf.prepare(
        source,
        source_format=source_format,
        expected_sha256=file.sha256,
        workspace=workspace,
    ) as output:
        yield output, {}


def _derive_canonical_3mf(
    file_id: int, *, execution: JobExecution | None = None
) -> Outcome:
    from app.modules.media import canonical_3mf

    return _derive_native_package(
        file_id,
        execution=execution,
        definition=JobKind.DERIVATIVES_CANONICAL_3MF,
        kind=DerivativeKind.CANONICAL_3MF,
        name="canonical-3mf",
        output_limit=canonical_3mf.output_limit,
        prepare=_canonical_3mf_package,
        deterministic=_PACKAGE_DETERMINISTIC,
    )


@contextmanager
def _converted_project(
    file: File, source: Path, workspace: Path
) -> Iterator[tuple[PreparedSTL, dict[str, Any]]]:
    from app.modules.media import project_conversion
    from app.modules.media.three_mf_profile import (
        ProfileError,
        ProfileFailure,
        read_slicer,
    )

    try:
        slicer = read_slicer(source)
    except ProfileError as exc:
        reason = {
            ProfileFailure.SLICER_IDENTITY_AMBIGUOUS: (
                project_conversion.ConversionFailure.SLICER_IDENTITY_AMBIGUOUS
            ),
            ProfileFailure.MALFORMED: ThumbnailFailureReason.INVALID_SOURCE,
            ProfileFailure.LIMITS: ThumbnailFailureReason.RESOURCE_LIMIT,
        }[exc.failure]
        raise ProjectConversionError(reason) from None
    if slicer is None:
        raise ProjectConversionError(
            project_conversion.ConversionFailure.NOT_A_SLICER_PROJECT
        )
    with project_conversion.prepare(
        source, slicer=slicer, expected_sha256=file.sha256, workspace=workspace
    ) as output:
        report, digest = project_conversion.read_report(output.stream)
        yield (
            output,
            {
                "target": project_conversion.TARGETS[slicer].value,
                "report": report.model_dump(mode="json", exclude_unset=True),
                "digest": digest,
            },
        )


def _derive_project_conversion(
    file_id: int, *, execution: JobExecution | None = None
) -> Outcome:
    from app.modules.media import project_conversion

    return _derive_native_package(
        file_id,
        execution=execution,
        definition=JobKind.DERIVATIVES_PROJECT_CONVERSION,
        kind=DerivativeKind.PROJECT_CONVERSION,
        name="project-conversion",
        output_limit=project_conversion.output_limit,
        prepare=_converted_project,
        deterministic=_PACKAGE_DETERMINISTIC
        | {failure.value for failure in project_conversion.ConversionFailure},
    )


derive_canonical_3mf = _announced(_derive_canonical_3mf)
derive_project_conversion = _announced(_derive_project_conversion)
