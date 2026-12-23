"""What one load of a mesh owes, and how each result it yields is published."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import DerivativeKind, DerivativeState, File, FileType
from app.db.session import get_session_factory
from app.modules.media.mesh_contracts import (
    GeometryReady,
    MeshMeasurements,
    PreviewCoverage,
    ThumbnailFailureReason,
    ThumbnailStrategy,
)
from app.modules.media.mesh_facts import FingerprintFailureCode
from app.modules.media.mesh_isolation import MeshWorkerError
from app.modules.media.mesh_protocol import (
    BasicOutput,
    GeometryOutput,
    ThumbnailOutput,
    ViewsReady,
    ViewsRefused,
)
from app.modules.media.preview_contracts import PreviewImageKind
from app.modules.media.sliced_archive import SlicedArchive
from app.modules.storage.artifact_content import ArtifactContentError, resolve
from app.runtime.native_admission import AdmissionTooLarge

from .. import records
from .covers import (
    DETERMINISTIC,
    embedded_3mf_cover,
    publish_thumbnail,
    sliced_cover,
    thumbnail_failure,
)
from .facts import apply_measurements, metadata_row, publish_sliced_metadata
from .mesh_phases import ProducePhases
from .runs import Outcome, announce, fail, skip_meshless

if TYPE_CHECKING:
    from app.modules.media.fingerprints import FingerprintResult

    from ..mesh_continuation_values import FingerprintPlan
    from ..mesh_continuations import MeshContinuation
    from ..preview_publication import PassClaim

logger = get_logger(__name__)

type LoadFailure = (
    ArtifactContentError | MeshWorkerError | AdmissionTooLarge | TimeoutError
)


@dataclass(frozen=True)
class MeshClaim:
    """What one transaction claimed for a mesh, and the settings it pinned."""

    file: File
    attempts: dict[DerivativeKind, records.DerivativeAttempt]
    plan: FingerprintPlan | None
    pending: MeshContinuation | None
    views: PassClaim | None
    recreate_embedded: bool

    @property
    def empty(self) -> bool:
        return not self.attempts and self.pending is None and self.views is None


class MeshOutputs:
    """Publishes each result of one load, once, as soon as it is ready.

    Every kind commits on its own, so a load that fails half way keeps what it
    already published and only settles the rest.
    """

    def __init__(self, claim: MeshClaim, phases: ProducePhases) -> None:
        assert claim.file.id is not None
        self.claim = claim
        self.pending = claim.pending
        self.outcome: dict[DerivativeKind, DerivativeState] = {}
        self._file_id = claim.file.id
        self._phases = phases
        self._cover_attempt = claim.attempts.get(DerivativeKind.THUMBNAIL)
        self._check_embedded = (
            self._cover_attempt is not None
            and claim.file.file_type is FileType.THREE_MF
        )
        self._embedded_checked = False
        self._embedded: bytes | None = None
        self._embedded_kind = PreviewImageKind.SLICER_RENDER
        self._views_started = time.monotonic()
        self._views_settled = False

    @property
    def needs_thumbnail(self) -> bool:
        return (
            self._cover_attempt is not None
            and DerivativeKind.THUMBNAIL not in self.outcome
        )

    def _published(self, kind: DerivativeKind, state: DerivativeState) -> None:
        """Record a durable output and tell viewers, on a best effort."""
        self.outcome[kind] = state
        try:
            with self._phases.phase("announce"):
                announce(self.claim.file, Outcome({kind: state}))
        except Exception:  # noqa: BLE001 - a delivery failure cannot undo READY
            logger.warning(
                "mesh output notice failed",
                extra={"file_id": self._file_id, "kind": kind},
            )

    def publish(self, frame: BasicOutput) -> None:
        """Publish one result the worker sent; one nobody asked for raises."""
        if isinstance(frame, ViewsReady | ViewsRefused):
            self._publish_views(frame)
        elif isinstance(frame, GeometryOutput):
            self._publish_geometry(frame)
        elif isinstance(frame, ThumbnailOutput):
            self._publish_cover(frame)
        else:
            raise TypeError("unknown_mesh_basic_output")

    def _publish_views(self, frame: ViewsReady | ViewsRefused) -> None:
        from .. import preview_publication as publication

        views = self.claim.views
        if views is None or self._views_settled:
            raise ValueError("unexpected_mesh_views_output")
        self._views_settled = True
        with self._phases.phase("publish_views"):
            state = publication.publish_pass(
                self.claim.file, views.attempt, frame, started=self._views_started
            )
        if state is not None:
            self._published(DerivativeKind.PREVIEWS, state)

    def _publish_geometry(self, frame: GeometryOutput) -> None:
        from .. import mesh_continuations

        kind = DerivativeKind.METADATA
        if kind not in self.claim.attempts or kind in self.outcome:
            raise ValueError("unexpected_mesh_geometry_output")
        authority = self.claim.attempts[kind]
        with (
            self._phases.phase("publish_metadata"),
            get_session_factory().scoped_session() as session,
        ):
            if self.claim.plan is not None:
                self.pending = mesh_continuations.create(
                    session, authority, self.claim.plan
                )
            if isinstance(frame.outcome, GeometryReady):
                records.mark_ready(
                    session,
                    authority,
                    now=utcnow(),
                    output={"triangle_count": frame.geometry["triangle_count"]},
                    duration_ms=frame.duration_ms,
                    peak_rss_bytes=frame.peak_rss_bytes,
                )
                meta = metadata_row(session, self._file_id)
                apply_measurements(meta, MeshMeasurements(frame.geometry, frame.volume))
                session.add(meta)
                state = DerivativeState.READY
            else:
                reason = frame.outcome.reason
                records.mark_failed(
                    session,
                    authority,
                    reason.value,
                    now=utcnow(),
                    deterministic=reason.value in DETERMINISTIC,
                    duration_ms=frame.duration_ms,
                    peak_rss_bytes=frame.peak_rss_bytes,
                )
                if reason is ThumbnailFailureReason.UNSUPPORTED_CAPABILITY:
                    meta = metadata_row(session, self._file_id)
                    apply_measurements(meta, MeshMeasurements.unavailable())
                    session.add(meta)
                state = DerivativeState.FAILED
            session.commit()
        self._published(kind, state)

    def _publish_cover(self, frame: ThumbnailOutput) -> None:
        kind = DerivativeKind.THUMBNAIL
        if kind not in self.claim.attempts or kind in self.outcome:
            raise ValueError("unexpected_mesh_thumbnail_output")
        if frame.image is None and self._embedded is not None:
            self._publish_embedded(self._embedded)
            return
        attempt = self.claim.attempts[kind]
        with self._phases.phase("publish_thumbnail"):
            state = (
                thumbnail_failure(
                    attempt,
                    frame.failure_reason.value if frame.failure_reason else None,
                )
                if frame.image is None
                else publish_thumbnail(
                    self.claim.file,
                    frame.image,
                    attempt=attempt,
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
                    in (PreviewCoverage.COMPLETE, PreviewCoverage.DOCUMENT_SUPPLIED),
                    duration_ms=frame.duration_ms,
                    peak_rss_bytes=frame.peak_rss_bytes,
                    abort_on_failure=True,
                    has_embedded_3mf_preview=(self._embedded is not None)
                    if self._check_embedded
                    else None,
                )
            )
        self._published(kind, state)

    def _publish_embedded(self, image: bytes) -> None:
        assert self._cover_attempt is not None
        with self._phases.phase("publish_thumbnail"):
            state = publish_thumbnail(
                self.claim.file,
                image,
                attempt=self._cover_attempt,
                normalize=True,
                strategy=ThumbnailStrategy.EMBEDDED.value,
                complete=True,
                has_embedded_3mf_preview=True,
                embedded_kind=self._embedded_kind,
            )
        self._published(DerivativeKind.THUMBNAIL, state)

    def probe_embedded_cover(self, source: Path, sliced: SlicedArchive | None) -> None:
        """Look for the cover a 3MF brings, and use it unless it is recreated."""
        if not self._check_embedded:
            return
        with self._phases.phase("embedded_cover"):
            archive_cover = sliced_cover(source, sliced)
            if archive_cover is not None:
                self._embedded, self._embedded_kind = archive_cover
            else:
                self._embedded = embedded_3mf_cover(
                    source, self._file_id, self.claim.file.size_bytes
                )
        self._embedded_checked = True
        if self._embedded is not None and not self.claim.recreate_embedded:
            self._publish_embedded(self._embedded)

    def publish_sliced(self, sliced: SlicedArchive) -> None:
        """Settle every kind of an archive that holds plates and no mesh."""
        if authority := self.claim.attempts.get(DerivativeKind.METADATA):
            publish_sliced_metadata(self._file_id, authority, sliced)
            self._published(DerivativeKind.METADATA, DerivativeState.READY)
        if self.claim.views is not None:
            state = skip_meshless(self.claim.views.attempt)
            self._views_settled = True
            self._published(DerivativeKind.PREVIEWS, state)
        if self.needs_thumbnail and self._cover_attempt is not None:
            if self._embedded is not None:
                self._publish_embedded(self._embedded)
            else:
                self._published(
                    DerivativeKind.THUMBNAIL, skip_meshless(self._cover_attempt)
                )

    def complete_fingerprint(self, fingerprint: FingerprintResult) -> None:
        """Store the optional fingerprint; the basic outputs are already durable."""
        from .. import mesh_continuations

        if self.pending is None:
            raise RuntimeError("fingerprint_completion_without_pending_input")
        try:
            with get_session_factory().scoped_session() as session:
                mesh_continuations.complete(session, self.pending, fingerprint)
                session.commit()
        except records.AttemptSuperseded:
            raise
        except Exception:  # noqa: BLE001 - basics are already durable
            logger.exception(
                "fingerprint publication failed", extra={"file_id": self._file_id}
            )
            self._defer_fingerprint(self.pending, FingerprintFailureCode.WORKER_FAILED)

    def _defer_fingerprint(
        self, pending: MeshContinuation, code: FingerprintFailureCode
    ) -> None:
        from .. import mesh_continuations

        with get_session_factory().scoped_session() as session:
            mesh_continuations.defer(session, pending, code)
            session.commit()

    def settle_failure(self, exc: LoadFailure) -> None:
        """Settle everything the failed load still owed.

        A 3MF may still bring its own cover, which needs no mesh.
        """
        reason = _reason_for(exc)
        logger.warning(
            "mesh derivation failed in its worker",
            extra={"file_id": self._file_id, "reason": reason},
        )
        try:
            self._fall_back_to_embedded()
        except records.AttemptSuperseded:
            return
        self._fail_views(reason)
        deterministic = (
            isinstance(exc, MeshWorkerError | AdmissionTooLarge)
            and reason in DETERMINISTIC
        )
        for kind, authority in self.claim.attempts.items():
            if kind in self.outcome:
                continue
            try:
                fail(authority, reason, deterministic=deterministic)
            except records.AttemptSuperseded:
                break
            self._published(kind, DerivativeState.FAILED)
        if self.pending is not None:
            try:
                self._defer_fingerprint(self.pending, _fingerprint_failure(exc, reason))
            except records.AttemptSuperseded:
                pass

    def _fall_back_to_embedded(self) -> None:
        """Publish the 3MF's own cover after a load that never rendered one.

        Admission can fail before the archive was probed. That bounded read is
        independent of loading the mesh, so it still happens here.
        """
        if not self._check_embedded or DerivativeKind.THUMBNAIL in self.outcome:
            return
        try:
            if not self._embedded_checked:
                with resolve(self.claim.file).materialize() as source:
                    self._embedded = embedded_3mf_cover(
                        source, self._file_id, self.claim.file.size_bytes
                    )
            if self._embedded is not None:
                self._publish_embedded(self._embedded)
        except ArtifactContentError:
            pass

    def _fail_views(self, reason: str) -> None:
        from .. import preview_publication as publication

        if self.claim.views is None or self._views_settled:
            return
        self._views_settled = True
        state = publication.fail_pass(self.claim.views.attempt, reason)
        if state is not None:
            self._published(DerivativeKind.PREVIEWS, state)

    def release_views(self) -> None:
        """Give back claimed views nothing settled, so the batch renders them.

        A crash or a superseded cover ends the load that way.
        """
        from .. import preview_publication as publication

        if self.claim.views is not None and not self._views_settled:
            publication.release_pass(self.claim.views)


def _reason_for(exc: LoadFailure) -> str:
    if isinstance(exc, TimeoutError):
        return ThumbnailFailureReason.TIMEOUT.value
    if isinstance(exc, AdmissionTooLarge):
        return ThumbnailFailureReason.RESOURCE_LIMIT.value
    if isinstance(exc, MeshWorkerError):
        return exc.reason.value
    return "invalid_source"


def _fingerprint_failure(exc: LoadFailure, reason: str) -> FingerprintFailureCode:
    if reason == ThumbnailFailureReason.TIMEOUT.value:
        return FingerprintFailureCode.TIMEOUT
    if reason == ThumbnailFailureReason.RESOURCE_LIMIT.value:
        return FingerprintFailureCode.RESOURCE_LIMIT
    if isinstance(exc, ArtifactContentError):
        return FingerprintFailureCode.SOURCE_UNAVAILABLE
    return FingerprintFailureCode.WORKER_FAILED
