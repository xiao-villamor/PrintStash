"""Files a supervised worker writes from an Artifact: viewer meshes and packages.

Each kind converts the source in a worker, verifies the bytes it wrote and
publishes them as one stored blob owned by the derivative row.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path

from app.core.cancellation import checkpoint
from app.core.time import utcnow
from app.db.models import DerivativeKind, DerivativeState, File, FileType, JobKind
from app.db.session import get_session_factory
from app.modules.media import stl_isolation
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError
from app.modules.media.project_conversion import ProjectConversionError
from app.modules.media.source_preparation import reserve_sources
from app.modules.media.stl_isolation import PreparedSTL
from app.modules.storage.artifact_content import ArtifactContentError, resolve
from app.modules.storage.capacity import CapacityManager, CapacityResource
from app.modules.storage.capacity_estimates import vault_allocation
from app.modules.storage.storage_backend.contracts import StorageCollisionError
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_ownership import adopt_publication, prepare_stream
from app.modules.work.contracts import JobExecution
from app.runtime.native_admission import AdmissionTooLarge

from .. import records
from .facts import sliced_archive
from .runs import Outcome, announced, begin, fail, skip_meshless

_DETERMINISTIC = frozenset(
    reason.value
    for reason in (
        ThumbnailFailureReason.RESOURCE_LIMIT,
        ThumbnailFailureReason.INVALID_SOURCE,
        ThumbnailFailureReason.UNSUPPORTED_FORMAT,
        ThumbnailFailureReason.UNSUPPORTED_CAPABILITY,
        ThumbnailFailureReason.NO_GEOMETRY,
    )
)


class _NativeRun:
    """One claimed kind whose output is a file a worker writes.

    ``name`` spells the storage key. ``deterministic`` holds the reasons that a
    retry of the same bytes cannot change; the others may pass later.
    """

    def __init__(
        self,
        file: File,
        attempt: records.DerivativeAttempt,
        kind: DerivativeKind,
        *,
        execution: JobExecution | None,
        name: str,
        suffix: str,
        deterministic: frozenset[str] = _DETERMINISTIC,
    ) -> None:
        self.file = file
        self.attempt = attempt
        self._kind = kind
        self._execution = execution
        self._name = name
        self._suffix = suffix
        self._deterministic = deterministic
        self._started = time.monotonic()

    def _elapsed_ms(self) -> int:
        return int((time.monotonic() - self._started) * 1000)

    def require_current_execution(self) -> None:
        checkpoint(force=True)
        if self._execution is not None:
            with get_session_factory().scoped_session() as session:
                records.require_execution(session, self._execution)

    def publish(self, output: PreparedSTL, described: dict[str, object]) -> None:
        """Store the output and mark its record ready, in one transaction."""
        self.require_current_execution()
        backend = get_backend()
        key = backend.blob_key(
            "_derivatives",
            0,
            f"{self.file.sha256}-{self._name}-r{self.attempt.recipe}"
            f"-{self.attempt.token}{self._suffix}",
        )
        with get_session_factory().scoped_session() as session:
            candidate = prepare_stream(
                session,
                backend,
                key,
                output.stream,
                expected_size=output.size,
                sha256=output.sha256,
                object_kind=self._kind.value,
            )
            receipt = candidate.receipt
            output.verify()
            if receipt.size != output.size:
                raise MeshWorkerError(ThumbnailFailureReason.STORAGE)
            records.mark_ready(
                session,
                self.attempt,
                now=utcnow(),
                storage_key=receipt.key,
                output={"size": receipt.size, **described},
                duration_ms=self._elapsed_ms(),
            )
            session.flush()
            adopt_publication(session, candidate)
            session.commit()

    def settle(self, produce: Callable[[], DerivativeState]) -> Outcome:
        """Run ``produce`` and record why it failed, if it did."""
        try:
            return Outcome({self._kind: produce()})
        except AdmissionTooLarge:
            reason = ThumbnailFailureReason.RESOURCE_LIMIT.value
        except (MeshWorkerError, ProjectConversionError) as exc:
            reason = exc.reason.value
        except ArtifactContentError:
            reason = ThumbnailFailureReason.INVALID_SOURCE.value
        except OSError, StorageCollisionError:
            reason = ThumbnailFailureReason.STORAGE.value
        fail(
            self.attempt,
            reason,
            deterministic=reason in self._deterministic,
            duration_ms=self._elapsed_ms(),
        )
        return Outcome({self._kind: DerivativeState.FAILED})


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
    a second worker, staged beside it; without it the STL itself is published.
    """
    begun = begin(file_id, definition, execution=execution)
    if begun is None or kind not in begun[1]:
        return Outcome({})
    file, attempts = begun
    run = _NativeRun(
        file, attempts[kind], kind, execution=execution, name=name, suffix=suffix
    )
    output_limit = stl_isolation.MAX_STL_BYTES
    staged = output_limit * (2 if encode is not None else 1)
    preparation, publication = (
        ("mesh source preparation and conversion", "derived STL publication")
        if encode is None
        else ("mesh source preparation and encoding", "viewer mesh publication")
    )

    def produce() -> DerivativeState:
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
            run.require_current_execution()
            if (
                file.file_type is FileType.THREE_MF
                and sliced_archive(source) is not None
            ):
                return skip_meshless(run.attempt)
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
                run.publish(output, {})
        return DerivativeState.READY

    return run.settle(produce)


def _native_package(
    file_id: int,
    *,
    execution: JobExecution | None,
    definition: JobKind,
    kind: DerivativeKind,
    name: str,
    output_limit: Callable[[int], int],
    prepare: Callable[
        [File, Path, Path],
        AbstractContextManager[tuple[PreparedSTL, dict[str, object]]],
    ],
    deterministic: frozenset[str] = _DETERMINISTIC,
) -> Outcome:
    """Publish the package a native entry point writes for one Artifact.

    ``prepare(file, source, workspace)`` converts the materialized source in a
    supervised worker and yields the verified output with what the record
    says about it; it refuses with :class:`MeshWorkerError` or
    :class:`ProjectConversionError`.
    """
    begun = begin(file_id, definition, execution=execution)
    if begun is None or kind not in begun[1]:
        return Outcome({})
    file, attempts = begun
    run = _NativeRun(
        file,
        attempts[kind],
        kind,
        execution=execution,
        name=name,
        suffix=".3mf",
        deterministic=deterministic,
    )
    label = name.replace("-", " ")
    limit = output_limit(file.size_bytes)

    def produce() -> DerivativeState:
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
            run.require_current_execution()
            with prepare(file, source, prepared.directory) as (output, described):
                run.publish(output, described)
        return DerivativeState.READY

    return run.settle(produce)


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


@contextmanager
def _canonical_3mf_package(
    file: File, source: Path, workspace: Path
) -> Generator[tuple[PreparedSTL, dict[str, object]]]:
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

    return _native_package(
        file_id,
        execution=execution,
        definition=JobKind.DERIVATIVES_CANONICAL_3MF,
        kind=DerivativeKind.CANONICAL_3MF,
        name="canonical-3mf",
        output_limit=canonical_3mf.output_limit,
        prepare=_canonical_3mf_package,
    )


@contextmanager
def _converted_project(
    file: File, source: Path, workspace: Path
) -> Generator[tuple[PreparedSTL, dict[str, object]]]:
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

    return _native_package(
        file_id,
        execution=execution,
        definition=JobKind.DERIVATIVES_PROJECT_CONVERSION,
        kind=DerivativeKind.PROJECT_CONVERSION,
        name="project-conversion",
        output_limit=project_conversion.output_limit,
        prepare=_converted_project,
        deterministic=_DETERMINISTIC
        | {failure.value for failure in project_conversion.ConversionFailure},
    )


derive_viewer_stl = announced(_derive_viewer_stl)
derive_viewer_mesh = announced(_derive_viewer_mesh)
derive_canonical_3mf = announced(_derive_canonical_3mf)
derive_project_conversion = announced(_derive_project_conversion)
