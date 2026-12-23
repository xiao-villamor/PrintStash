"""Geometry, cover, views and fingerprint of a mesh, from one load of it."""

from __future__ import annotations

import time
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING

from printstash_core.mesh.preview_profile import appearance_scope
from printstash_core.mesh.similarity.budgets import MAX_ANALYSIS_FACES
from sqlmodel import Session

from app.core.config import settings
from app.db.models import DerivativeKind, File, FileType, JobKind, SystemConfig
from app.db.session import get_session_factory
from app.modules.media import mesh_isolation
from app.modules.media.fingerprints import ALGORITHM_VERSION
from app.modules.media.mesh_contracts import ThumbnailRequest
from app.modules.media.mesh_isolation import MeshWorkerError
from app.modules.media.source_preparation import reserve_sources
from app.modules.media.thumbnail_packet import MAX_PACKET_BYTES
from app.modules.storage.artifact_content import ArtifactContentError, resolve
from app.modules.storage.capacity import CapacityManager, CapacityResource
from app.modules.work.contracts import JobExecution
from app.runtime.native_admission import AdmissionTooLarge

from .. import policy, records
from .facts import sliced_archive
from .mesh_outputs import MeshClaim, MeshOutputs
from .mesh_phases import ProducePhases
from .runs import Outcome, begin

if TYPE_CHECKING:
    from app.modules.media.thumbnail_handoff import HandoffPlan

    from ..mesh_continuation_values import FingerprintPlan
    from ..mesh_continuations import MeshContinuation
    from ..preview_publication import PassClaim


def derive_mesh(file_id: int, *, execution: JobExecution | None = None) -> Outcome:
    phases = ProducePhases()
    try:
        with ExitStack() as scope:
            return _derive_mesh(
                file_id, execution=execution, phases=phases, render_scope=scope
            )
    except records.AttemptSuperseded:
        return Outcome({})
    finally:
        phases.log(file_id)


def _derive_mesh(
    file_id: int,
    *,
    execution: JobExecution | None,
    phases: ProducePhases,
    render_scope: ExitStack,
) -> Outcome:
    """Publish each fenced basic output before optional fingerprint completion."""
    with phases.phase("claim"):
        claim = _claim(file_id, execution=execution, render_scope=render_scope)
    if claim is None or claim.empty:
        return Outcome({})
    outputs = MeshOutputs(claim, phases)
    try:
        try:
            with ExitStack() as stack:
                _load(claim, outputs, phases, stack)
        except records.AttemptSuperseded:
            pass
        except (
            ArtifactContentError,
            MeshWorkerError,
            AdmissionTooLarge,
            TimeoutError,
        ) as exc:
            outputs.settle_failure(exc)
        return Outcome(outputs.outcome)
    finally:
        outputs.release_views()


def _claim(
    file_id: int, *, execution: JobExecution | None, render_scope: ExitStack
) -> MeshClaim | None:
    """Claim everything one load can produce, in one transaction.

    The producer lock pins the configuration: extraction, embedded covers and
    rendering read that same snapshot, even if a settings edit commits while
    the worker is starting.
    """
    from app.modules.ingestion.extensions import extraction_options

    from .. import mesh_continuations
    from .. import preview_publication as publication
    from ..mesh_continuation_values import FingerprintPlan

    plan: FingerprintPlan | None = None
    pending: MeshContinuation | None = None
    views: PassClaim | None = None
    recreate_embedded = False

    def resume(
        session: Session,
        claimed_file: File,
        claimed_kinds: dict[DerivativeKind, records.DerivativeAttempt],
        config: SystemConfig,
    ) -> None:
        """Resume durable fingerprint intent and claim the views to share.

        The claim already holds the Job, the generation and this Artifact.
        This load happens anyway, so its views share it; a replay whose basic
        outputs already landed still finishes the views it stranded.
        """
        nonlocal pending, views, recreate_embedded, plan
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
                config, policy.SettingName.RECREATE_EMBEDDED_COVERS
            )
        pending = mesh_continuations.resume(
            session, claimed_file, plan, execution=execution
        )
        assert claimed_file.id is not None
        if claimed_kinds or publication.stranded(session, claimed_file.id):
            views = publication.claim_for_pass(
                session, claimed_file, execution=execution
            )

    begun = begin(
        file_id, JobKind.DERIVATIVES_MESH, execution=execution, claimed=resume
    )
    if begun is None:
        return None
    file_row, attempts = begun
    return MeshClaim(
        file=file_row,
        attempts=attempts,
        plan=plan,
        pending=pending,
        views=views,
        recreate_embedded=recreate_embedded,
    )


def _load(
    claim: MeshClaim, outputs: MeshOutputs, phases: ProducePhases, stack: ExitStack
) -> None:
    """Bring the source to disk, then publish what it brings and what it renders.

    ``stack`` holds the reservations until everything has been published.
    """
    from app.modules.media import thumbnail_handoff

    file_row = claim.file
    width = int(settings.model_thumbnail_width)
    handoff_plan = (
        thumbnail_handoff.plan(width, round(width * 3 / 4), file_row.size_bytes)
        if DerivativeKind.THUMBNAIL in claim.attempts and claim.plan is None
        else None
    )
    output_bytes = MAX_PACKET_BYTES if handoff_plan is not None else 0
    reserve_started = time.monotonic_ns()
    prepared = stack.enter_context(
        reserve_sources((resolve(file_row),), output_bytes=output_bytes)
    )
    phases.ns["reserve_prepared"] = time.monotonic_ns() - reserve_started
    reserve_started = time.monotonic_ns()
    capacity = CapacityManager(get_session_factory()).reserve(
        f"derive:mesh:{file_row.id}:{time.monotonic_ns()}",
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
    stack.callback(capacity.release)
    with phases.phase("materialize"):
        (source,) = stack.enter_context(prepared.materialize(capacity_claimed=True))
    sliced = sliced_archive(source) if file_row.file_type is FileType.THREE_MF else None
    outputs.probe_embedded_cover(source, sliced)
    if sliced is not None:
        outputs.publish_sliced(sliced)
        return
    if (
        outputs.needs_thumbnail
        or DerivativeKind.METADATA in claim.attempts
        or claim.pending is not None
        or claim.views is not None
    ):
        _render(
            _request(claim, source, include_thumbnail=outputs.needs_thumbnail),
            outputs,
            phases,
            stack,
            handoff_plan=handoff_plan,
            workspace=prepared.directory,
        )


def _request(
    claim: MeshClaim, source: Path, *, include_thumbnail: bool
) -> ThumbnailRequest:
    include_geometry = DerivativeKind.METADATA in claim.attempts
    return ThumbnailRequest(
        path=source,
        file_type=claim.file.file_type.value,
        include_geometry=include_geometry,
        include_thumbnail=include_thumbnail,
        check_embedded_3mf_preview=False,
        reason="derivative",
        output_format="WEBP",
        include_fingerprint=claim.plan is not None
        and (include_geometry or claim.pending is not None),
        triangle_cap=claim.plan.triangle_cap
        if claim.plan is not None
        else MAX_ANALYSIS_FACES,
        views=claim.views.request if claim.views is not None else None,
    )


def _render(
    request: ThumbnailRequest,
    outputs: MeshOutputs,
    phases: ProducePhases,
    stack: ExitStack,
    *,
    handoff_plan: HandoffPlan | None,
    workspace: Path,
) -> None:
    """Decode the mesh once under one native admission.

    Independent consumers share its source arrays. The GPU handoff starts after
    a clean worker exit releases its native memory. The result is dropped before
    the host reservation exits, also when publishing or completing it fails.
    """
    from app.modules.media import thumbnail_handoff

    result = None
    try:
        with phases.phase("generate"):
            if request.include_thumbnail and handoff_plan is not None:
                handoff = stack.enter_context(
                    thumbnail_handoff.reserve(handoff_plan, workspace)
                )
                result = mesh_isolation.generate(
                    request, on_output=outputs.publish, handoff=handoff
                )
            else:
                result = mesh_isolation.generate(request, on_output=outputs.publish)
        if result is not None and result.fingerprint_result is not None:
            outputs.complete_fingerprint(result.fingerprint_result)
    finally:
        del result
