"""Publishing an Artifact's cover, rendered here or brought by its file."""

from __future__ import annotations

from pathlib import Path

from printstash_core.mesh.preview_profile import (
    ThumbnailSupersample,
    preview_appearance,
)

from app.core.config import settings
from app.core.errors import OperationError
from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import DerivativeKind, DerivativeState, File, FileType
from app.db.session import get_session_factory
from app.modules.media import mesh_previews, thumbnail
from app.modules.media.mesh_contracts import ThumbnailFailureReason, ThumbnailStrategy
from app.modules.media.preview_contracts import PreviewImageKind
from app.modules.media.sliced_archive import SlicedArchive, read_archive_image
from app.modules.media.sliced_gcode import is_container
from app.modules.media.three_mf_preview import EmbeddedGcodeError
from app.modules.media.thumbnail_publication import (
    ThumbnailPublicationError,
    adopt_thumbnail,
    point_at,
    prepare_thumbnail,
)
from app.modules.storage.storage_backend.runtime import get_backend

from .. import records
from .runs import fail

logger = get_logger(__name__)


DETERMINISTIC = {
    ThumbnailFailureReason.INVALID_SOURCE.value,
    ThumbnailFailureReason.UNSUPPORTED_FORMAT.value,
    ThumbnailFailureReason.UNSUPPORTED_CAPABILITY.value,
    ThumbnailFailureReason.NO_GEOMETRY.value,
    ThumbnailFailureReason.RESOURCE_LIMIT.value,
    ThumbnailFailureReason.RENDERER_NO_OUTPUT.value,
}


def publish_thumbnail(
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
        fail(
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
            fail(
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


def embedded_3mf_cover(source: Path, file_id: int, source_bytes: int) -> bytes | None:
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


def thumbnail_failure(
    attempt: records.DerivativeAttempt, reason: str | None
) -> DerivativeState:
    value = reason or ThumbnailFailureReason.RENDERER_NO_OUTPUT.value
    fail(
        attempt,
        value,
        deterministic=value in DETERMINISTIC,
    )
    return DerivativeState.FAILED


def sliced_cover(
    source: Path, sliced: SlicedArchive | None
) -> tuple[bytes, PreviewImageKind] | None:
    if sliced is None or not sliced.images:
        return None
    try:
        image = sliced.images[0]
        return read_archive_image(source, image), image.image_kind
    except EmbeddedGcodeError:
        return None
