"""Producers: read an Artifact's bytes once, derive what is owed, publish each.

A producer derives only the kinds still needed and records every outcome on the
kind's row: ready (with where the output lives), skipped (nothing to produce
for these bytes), or failed, and a failure is transient (backs off) unless
retrying the same bytes could never help. Viewers of the Model are told each
time one of its derivatives changes, so a placeholder turns into a thumbnail
without a reload.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import tempfile
import time
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
import trimesh
from printstash_core.mesh.measurements import (
    VolumeMeasured,
    VolumeNotCalculated,
    VolumeNotCalculatedCause,
    VolumeUnavailable,
    VolumeUnavailableCause,
)
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.core.config import _overlay, settings
from app.core.errors import ErrorKind, OperationError
from app.core.execution_scope import ExecutionIdentity, execution_scope
from app.core.time import utcnow
from app.db.models import (
    ArtifactDerivative,
    ArtifactMaterialRequirement,
    DerivativeKind,
    DerivativeState,
    File,
    FilePlate,
    FileType,
    GeometryFingerprint,
    JobKind,
    JobState,
    Metadata,
    Model,
    ModelCover,
)
from app.db.session import get_session_factory
from app.modules.derivatives import kinds, policy, producers, records
from app.modules.ingestion import extensions
from app.modules.library.volume_metadata import apply_volume, read_volume
from app.modules.media import mesh_isolation, toolpath
from app.modules.media.mesh_contracts import (
    GeometryNotLoaded,
    GeometryReady,
    GeometryRefused,
    MeshCoverage,
    PreviewCoverage,
    SourceScanState,
    ThumbnailFailureReason,
    ThumbnailRequest,
    ThumbnailResult,
    ThumbnailStrategy,
)
from app.modules.media.mesh_protocol import BasicOutput, GeometryOutput, ThumbnailOutput
from app.modules.media.thumbnail_publication import ThumbnailPublicationError
from app.modules.media.worker_bootstrap import command
from app.modules.similarity import ingestion as similarity_ingestion
from app.modules.storage.capacity import CapacityManager, CapacityResource
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.work import events, runner, service
from app.modules.work.jobs import jobs
from app.modules.work.submission import submit
from tests.factories import content
from tests.factories.geometry import three_mf
from tests.fixtures.three_mf_projects import (
    build_3d_builder_component_project,
    build_multi_plate_project,
)
from tests.paths import CORE_PACKAGE_ROOT, FIXTURES_DIR


@pytest.fixture
def announced() -> Iterator[list[dict]]:
    notices: list[dict] = []

    class Recorder:
        def publish_threadsafe(self, channel, payload):
            notices.append({"channel": channel, **payload})

    events.bind(Recorder())
    try:
        yield notices
    finally:
        events.bind(None)


@pytest.fixture
def stale_mesh_measurement_reply() -> ThumbnailResult:
    return ThumbnailResult(
        image=None,
        geometry={
            "bbox_x_mm": 10.0,
            "bbox_y_mm": 10.0,
            "bbox_z_mm": 10.0,
            "triangle_count": 12,
            "volume_mm3": 2.0,
        },
        geometry_outcome=GeometryReady(),
        volume=VolumeMeasured(2.0),
        strategy=ThumbnailStrategy.NONE,
        coverage=MeshCoverage(
            SourceScanState.COMPLETE, GeometryNotLoaded(), PreviewCoverage.NOT_PRODUCED
        ),
        failure_reason=None,
        duration_ms=1,
        peak_rss_bytes=None,
    )


@pytest.fixture
def emit_mesh_outputs():
    """Emit the requested basic outputs at the isolation boundary."""

    def emit(
        request: ThumbnailRequest,
        reply: ThumbnailResult,
        on_output: Callable[[BasicOutput], None],
    ) -> ThumbnailResult:
        if request.include_geometry:
            on_output(
                GeometryOutput(
                    reply.geometry,
                    reply.geometry_outcome,
                    reply.volume,
                    MeshCoverage(
                        reply.coverage.source_scan,
                        reply.coverage.geometry,
                        PreviewCoverage.NOT_PRODUCED,
                    ),
                    reply.duration_ms,
                    reply.peak_rss_bytes,
                )
            )
        if request.include_thumbnail:
            on_output(
                ThumbnailOutput(
                    reply.image,
                    reply.strategy,
                    reply.coverage,
                    reply.failure_reason,
                    reply.duration_ms,
                    reply.peak_rss_bytes,
                )
            )
        return reply

    return emit


@pytest.fixture
def viewer_conversion():
    """Stand in for conversion while retaining the real staged stream custody."""
    import hashlib

    prepare = producers.native_files.stl_isolation.prepare_stl

    @contextmanager
    def converted(data: bytes, workspace: Path):
        source = workspace / "converter-input.stl"
        source.write_bytes(data)
        with prepare(
            source,
            file_type="stl",
            expected_sha256=hashlib.sha256(data).hexdigest(),
            workspace=workspace,
        ) as output:
            yield output

    return converted


class FingerprintSink:
    """Similarity's side of the mesh load: asks for fingerprints, takes them."""

    def __init__(self, *, broken: bool = False) -> None:
        self.broken = broken
        self.received: list[int] = []

    def extraction_options(self, _session):
        return {"include_fingerprint": True}

    def publish_mesh_fingerprint_continuation(self, _session, file, result):
        from app.modules.ingestion.extensions import MeshFingerprintPublished

        if self.broken:
            raise RuntimeError("similarity store unavailable")
        self.received.append(file.id)
        return MeshFingerprintPublished(result.state)

    def after_commit(
        self, _sessions, file_id, _actor_id, _result, *, source_sha256, execution=None
    ):
        if self.broken:
            raise RuntimeError("similarity store unavailable")
        self.received.append(file_id)
        return "stored"


def _plates(session: Session, file_id: int) -> list[FilePlate]:
    session.expire_all()
    return list(
        session.exec(
            select(FilePlate)
            .where(FilePlate.file_id == file_id)
            .order_by(col(FilePlate.number))
        ).all()
    )


def _rows(session: Session, file_id: int) -> dict[str, ArtifactDerivative]:
    session.expire_all()
    return {
        row.kind: row
        for row in session.exec(
            select(ArtifactDerivative).where(ArtifactDerivative.file_id == file_id)
        ).all()
    }


def _requirement_rows(session: Session, file_id: int) -> list[dict[str, object]]:
    session.expire_all()
    return [
        row.model_dump()
        for row in session.exec(
            select(ArtifactMaterialRequirement)
            .where(col(ArtifactMaterialRequirement.file_id) == file_id)
            .order_by(col(ArtifactMaterialRequirement.tool_index))
        ).all()
    ]


def _materials(
    session: Session, file_id: int
) -> list[tuple[int, str | None, str | None]]:
    return [
        (row.tool_index, row.material_type, row.color_hex)
        for row in session.exec(
            select(ArtifactMaterialRequirement)
            .where(col(ArtifactMaterialRequirement.file_id) == file_id)
            .order_by(col(ArtifactMaterialRequirement.tool_index))
        ).all()
    ]


class TestDeriveMesh:
    def test_uses_one_thumbnail_policy_snapshot_per_claim(
        self, db_session, stored, monkeypatch
    ):
        from printstash_core.mesh.preview_profile import (
            PreviewAppearance,
            PreviewLook,
            preview_appearance,
        )

        from tests._statements import StatementLog

        expected = PreviewAppearance(PreviewLook.CLAY, False)
        policy.update(
            db_session,
            {policy.SettingName.RECREATE_EMBEDDED_COVERS: True},
            appearance=expected,
        )
        artifact = stored(
            "custom.3mf", three_mf(extras={"Metadata/thumbnail.png": content.png()})
        )
        original = preview_appearance()
        generate = mesh_isolation.generate
        monkeypatch.setattr(extensions, "_derivatives", similarity_ingestion)
        observed = []
        with StatementLog().recording() as recorded:

            def observe(request, **kwargs):
                reads = [
                    s
                    for s in recorded.statements
                    if "FROM system_config" in s.sql
                    and "system_config.preview_look" in s.sql
                ]
                observed.append(
                    (len(reads), preview_appearance(), request.include_thumbnail)
                )
                return generate(request, **kwargs)

            monkeypatch.setattr(mesh_isolation, "generate", observe)
            outcome = producers.derive_mesh(artifact.id)

        assert outcome.kinds[DerivativeKind.THUMBNAIL] is DerivativeState.READY
        assert observed == [(1, expected, True)]
        assert preview_appearance() == original
        row = _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL]
        assert json.loads(row.output_json)["strategy"] == "full"

    def test_refreshes_appearance_on_the_next_mesh_claim(
        self, db_session, stored, monkeypatch
    ):
        from printstash_core.mesh.preview_profile import (
            PreviewAppearance,
            PreviewLook,
            preview_appearance,
        )

        seen = []
        generate = mesh_isolation.generate

        def observe(request, **kwargs):
            seen.append(preview_appearance())
            return generate(request, **kwargs)

        monkeypatch.setattr(mesh_isolation, "generate", observe)
        expected = [
            PreviewAppearance(PreviewLook.SLATE, False),
            PreviewAppearance(PreviewLook.SAND, True),
        ]
        for index, appearance in enumerate(expected):
            policy.update(db_session, {}, appearance=appearance)
            artifact = stored(f"part-{index}.stl", content.binary_stl())
            outcome = producers.derive_mesh(artifact.id)
            assert outcome.kinds[DerivativeKind.THUMBNAIL] is DerivativeState.READY
        assert seen == expected

    def test_renders_thumbnail_with_full_system_temporary_storage(
        self, db_session, stored, tmp_path, monkeypatch
    ):
        artifact = stored("cube.stl", content.binary_stl())
        system_temp = tmp_path / "full-system-temp"
        system_temp.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(system_temp))
        measure = CapacityResource.measure
        measured_paths: set[Path] = set()

        def measure_capacity(resource: CapacityResource):
            if resource.path is not None:
                measured_paths.add(Path(resource.path))
            if resource.path == str(system_temp):
                return 0, 8 * 1024**3
            return measure(resource)

        monkeypatch.setattr(CapacityResource, "measure", measure_capacity)
        launch = mesh_isolation.worker_launch.launch
        scratch_paths = []

        def record_scratch(command, *, environment, **options):
            scratch = Path(environment["TMPDIR"])
            assert scratch.is_dir()
            scratch_paths.append(scratch)
            return launch(command, environment=environment, **options)

        monkeypatch.setattr(mesh_isolation.worker_launch, "launch", record_scratch)
        file_id = artifact.id

        producers.derive_mesh(file_id)

        row = _rows(db_session, file_id)[DerivativeKind.THUMBNAIL]
        assert row.state == DerivativeState.READY
        assert row.storage_key and get_backend().exists(row.storage_key)
        assert scratch_paths
        assert all(path.parent in measured_paths for path in scratch_paths)
        assert all(not path.is_relative_to(system_temp) for path in scratch_paths)
        assert all(not path.exists() for path in scratch_paths)

    def test_required_capability_replaces_old_parser_receipts(
        self,
        db_session,
        stored,
        make_metadata,
        make_derivative,
        make_geometry_fingerprint,
        make_system_config,
        monkeypatch,
    ):
        from app.modules.media.fingerprints import ALGORITHM_VERSION

        original = three_mf(extras={"Metadata/thumbnail.png": content.png()})
        with zipfile.ZipFile(io.BytesIO(original)) as archive:
            entries = {name: archive.read(name) for name in archive.namelist()}
        entries["3D/3dmodel.model"] = entries["3D/3dmodel.model"].replace(
            b"<model ",
            b'<model xmlns:future="urn:printstash:test:unsupported" requiredextensions="future" ',
            1,
        )
        source = content.zip_bytes(entries)
        artifact = stored("required.3mf", source)
        metadata = make_metadata(
            artifact, bbox_x_mm=10, triangle_count=4, volume=VolumeMeasured(500)
        )
        make_derivative(artifact, DerivativeKind.METADATA, recipe_version=9)
        make_derivative(artifact, DerivativeKind.THUMBNAIL, recipe_version=8)
        old = make_geometry_fingerprint(
            artifact, algorithm_version="geometry-v4-sh5f4577c4", state="ready"
        )
        make_system_config(
            similarity_settings_json=json.dumps(
                {"enabled": True, "fingerprint_on_ingest": True}
            )
        )
        monkeypatch.setattr(extensions, "_derivatives", similarity_ingestion)
        from app.modules.media.thumbnail_engine import ThumbnailEngine

        monkeypatch.setattr(mesh_isolation, "generate", ThumbnailEngine().generate)

        outcome = producers.derive_mesh(artifact.id)

        db_session.expire_all()
        db_session.refresh(metadata)
        assert outcome.kinds == {
            DerivativeKind.METADATA: DerivativeState.FAILED,
            DerivativeKind.THUMBNAIL: DerivativeState.READY,
        }
        assert metadata.bbox_x_mm is None and metadata.triangle_count is None
        assert read_volume(metadata) == VolumeNotCalculated(
            VolumeNotCalculatedCause.GEOMETRY_UNAVAILABLE
        )
        rows = _rows(db_session, artifact.id)
        assert (
            rows[DerivativeKind.METADATA].recipe_version
            == kinds.recipes_for(artifact)[DerivativeKind.METADATA]
        )
        assert rows[DerivativeKind.METADATA].failure_reason == "unsupported_capability"
        assert (
            rows[DerivativeKind.THUMBNAIL].recipe_version
            == kinds.recipes_for(artifact)[DerivativeKind.THUMBNAIL]
        )
        assert (
            json.loads(rows[DerivativeKind.THUMBNAIL].output_json)["strategy"]
            == "embedded"
        )
        assert get_backend().exists(rows[DerivativeKind.THUMBNAIL].storage_key)
        assert get_backend().read_bytes(artifact.path) == source
        cached = db_session.exec(
            select(GeometryFingerprint).where(
                GeometryFingerprint.file_id == artifact.id,
                GeometryFingerprint.algorithm_version == ALGORITHM_VERSION,
            )
        ).one()
        assert cached.algorithm_version == ALGORITHM_VERSION
        assert cached.state == "unsupported"
        assert cached.failure_code == "unsupported_3mf_capability"
        db_session.refresh(old)
        assert old.state == "ready"
        assert old.algorithm_version == "geometry-v4-sh5f4577c4"

    @pytest.mark.parametrize("failure", ["unsupported_capability", "timeout"])
    def test_refusal_withdraws_only_unsupported_geometry_authority(
        self,
        db_session,
        stored,
        make_metadata,
        make_derivative,
        monkeypatch,
        failure,
        emit_mesh_outputs,
    ):
        artifact = stored("required-extension.3mf", three_mf())
        prior = VolumeMeasured(500.0)
        metadata = make_metadata(
            artifact,
            bbox_x_mm=10,
            bbox_y_mm=20,
            bbox_z_mm=30,
            triangle_count=4,
            volume=prior,
        )
        make_derivative(
            artifact,
            DerivativeKind.METADATA,
            recipe_version=kinds.recipes_for(artifact)[DerivativeKind.METADATA] - 1,
        )
        make_derivative(artifact, DerivativeKind.THUMBNAIL)
        reason = ThumbnailFailureReason(failure)
        reply = ThumbnailResult(
            image=None,
            geometry={
                "bbox_x_mm": None,
                "bbox_y_mm": None,
                "bbox_z_mm": None,
                "triangle_count": None,
                "volume_mm3": None,
            },
            geometry_outcome=GeometryRefused(reason),
            volume=VolumeNotCalculated(VolumeNotCalculatedCause.GEOMETRY_UNAVAILABLE),
            strategy=ThumbnailStrategy.NONE,
            coverage=MeshCoverage(
                SourceScanState.NOT_SCANNED,
                GeometryNotLoaded(),
                PreviewCoverage.NOT_PRODUCED,
            ),
            failure_reason=reason,
            duration_ms=1,
            peak_rss_bytes=None,
        )

        def generated(request, *, on_output):
            return emit_mesh_outputs(request, reply, on_output)

        monkeypatch.setattr(mesh_isolation, "generate", generated)
        outcome = producers.derive_mesh(artifact.id)
        db_session.refresh(metadata)
        assert outcome.kinds == {DerivativeKind.METADATA: DerivativeState.FAILED}
        row = _rows(db_session, artifact.id)[DerivativeKind.METADATA]
        assert row.failure_reason == failure
        if failure == "unsupported_capability":
            assert (
                metadata.bbox_x_mm,
                metadata.bbox_y_mm,
                metadata.bbox_z_mm,
                metadata.triangle_count,
            ) == (None, None, None, None)
            assert read_volume(metadata) == VolumeNotCalculated(
                VolumeNotCalculatedCause.GEOMETRY_UNAVAILABLE
            )
            assert row.next_attempt_at is None
        else:
            assert (
                metadata.bbox_x_mm,
                metadata.bbox_y_mm,
                metadata.bbox_z_mm,
                metadata.triangle_count,
            ) == (10, 20, 30, 4)
            assert read_volume(metadata) == prior
            assert row.next_attempt_at is not None

    @pytest.mark.parametrize(
        "superseded_by", ["cancel", "source", "recipe", "replacement"]
    )
    def test_unsupported_geometry_withdrawal_respects_publication_fence(
        self,
        db_session,
        stored,
        make_metadata,
        make_derivative,
        monkeypatch,
        superseded_by,
        emit_mesh_outputs,
    ):
        from app.core.time import utcnow
        from app.modules.derivatives import records

        artifact = stored("late-extension.3mf", three_mf())
        prior = VolumeMeasured(500.0)
        metadata = make_metadata(artifact, bbox_x_mm=10, triangle_count=4, volume=prior)
        make_derivative(
            artifact,
            DerivativeKind.METADATA,
            recipe_version=kinds.THREE_MF_GEOMETRY_RECIPE - 1,
        )
        make_derivative(artifact, DerivativeKind.THUMBNAIL)
        reason = ThumbnailFailureReason.UNSUPPORTED_CAPABILITY
        reply = ThumbnailResult(
            image=None,
            geometry={
                "bbox_x_mm": None,
                "bbox_y_mm": None,
                "bbox_z_mm": None,
                "triangle_count": None,
                "volume_mm3": None,
            },
            geometry_outcome=GeometryRefused(reason),
            volume=VolumeNotCalculated(VolumeNotCalculatedCause.GEOMETRY_UNAVAILABLE),
            strategy=ThumbnailStrategy.NONE,
            coverage=MeshCoverage(
                SourceScanState.NOT_SCANNED,
                GeometryNotLoaded(),
                PreviewCoverage.NOT_PRODUCED,
            ),
            failure_reason=reason,
            duration_ms=1,
            peak_rss_bytes=None,
        )
        replacement = VolumeMeasured(7.0)

        def delayed_refusal(request, *, on_output):
            if superseded_by in ("cancel", "replacement"):
                records.cancel(
                    db_session,
                    artifact,
                    kinds.group(JobKind.DERIVATIVES_MESH).recipes_for(
                        artifact.file_type
                    ),
                    now=utcnow(),
                )
                db_session.commit()
                if superseded_by == "replacement":
                    row = records.begin(
                        db_session,
                        artifact,
                        DerivativeKind.METADATA,
                        kinds.recipes_for(artifact)[DerivativeKind.METADATA],
                        now=utcnow(),
                    )
                    attempt = records.attempt(db_session, artifact, row)
                    records.mark_ready(db_session, attempt, now=utcnow())
                    apply_volume(metadata, replacement)
                    db_session.add(metadata)
                    db_session.commit()
            elif superseded_by == "source":
                artifact.sha256 = "f" * 64
                db_session.add(artifact)
                db_session.commit()
            else:
                monkeypatch.setitem(
                    kinds.group(JobKind.DERIVATIVES_MESH).format_recipes[
                        FileType.THREE_MF
                    ],
                    DerivativeKind.METADATA,
                    kinds.THREE_MF_GEOMETRY_RECIPE + 1,
                )
            return emit_mesh_outputs(request, reply, on_output)

        monkeypatch.setattr(mesh_isolation, "generate", delayed_refusal)
        outcome = producers.derive_mesh(artifact.id)
        db_session.refresh(metadata)
        assert outcome.kinds == {}
        assert metadata.bbox_x_mm == 10
        assert metadata.triangle_count == 4
        assert read_volume(metadata) == (
            replacement if superseded_by == "replacement" else prior
        )

    @pytest.mark.parametrize(
        "strategy", [ThumbnailStrategy.STREAMING, ThumbnailStrategy.FALLBACK]
    )
    def test_publishes_the_stl_workers_webp_bytes(
        self, db_session, stored, monkeypatch, strategy
    ):
        from app.modules.media import stl_streaming
        from app.modules.media.thumbnail_engine import ThumbnailEngine

        source = trimesh.creation.box(extents=[1, 2, 3]).export(file_type="stl")
        artifact = stored("bounded.stl", source)
        monkeypatch.setitem(_overlay, "mesh_max_render_triangles", 1)
        if strategy is ThumbnailStrategy.FALLBACK:
            monkeypatch.setattr(
                stl_streaming, "render_stl_preview_isolated", lambda *a, **kw: None
            )

        produced = []

        def generate(request, *, on_output):
            def capture(frame):
                if isinstance(frame, ThumbnailOutput):
                    produced.append((frame.strategy, frame.image))
                return on_output(frame)

            return ThumbnailEngine().generate(request, on_output=capture)

        monkeypatch.setattr(mesh_isolation, "generate", generate)
        result = producers.derive_mesh(artifact.id)
        assert result.kinds[DerivativeKind.THUMBNAIL] is DerivativeState.READY
        db_session.refresh(artifact)
        published = get_backend().read_bytes(artifact.thumbnail_path)
        assert published[8:12] == b"WEBP"
        assert produced == [(strategy, published)]

    @pytest.mark.parametrize(
        "preview, expected_complete",
        [
            (PreviewCoverage.COMPLETE, True),
            (PreviewCoverage.PARTIAL, False),
            (PreviewCoverage.DOCUMENT_SUPPLIED, True),
        ],
    )
    def test_publishes_preview_completeness_independently_of_source_scan(
        self,
        db_session,
        stored,
        monkeypatch,
        preview,
        expected_complete,
        emit_mesh_outputs,
    ):
        artifact = stored("preview.stl", content.binary_stl())
        from printstash_core.mesh.measurements import (
            VolumeNotCalculated,
            VolumeNotCalculatedCause,
        )

        reply = ThumbnailResult(
            image=content.png(),
            geometry={
                "bbox_x_mm": 10.0,
                "bbox_y_mm": 10.0,
                "bbox_z_mm": 10.0,
                "triangle_count": 12,
                "volume_mm3": None,
            },
            geometry_outcome=GeometryReady(),
            volume=VolumeNotCalculated(VolumeNotCalculatedCause.TOPOLOGY_NOT_EVALUATED),
            strategy=(
                ThumbnailStrategy.EMBEDDED
                if preview is PreviewCoverage.DOCUMENT_SUPPLIED
                else ThumbnailStrategy.FALLBACK
            ),
            coverage=MeshCoverage(
                SourceScanState.COMPLETE, GeometryNotLoaded(), preview
            ),
            failure_reason=None,
            duration_ms=1,
            peak_rss_bytes=None,
        )

        def generated(request, *, on_output):
            return emit_mesh_outputs(request, reply, on_output)

        monkeypatch.setattr(mesh_isolation, "generate", generated)

        result = producers.derive_mesh(artifact.id)

        assert result.kinds[DerivativeKind.THUMBNAIL] is DerivativeState.READY
        row = _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL]
        assert json.loads(row.output_json)["complete"] is expected_complete
        db_session.refresh(artifact)
        assert get_backend().exists(artifact.thumbnail_path)

    @pytest.mark.parametrize("failure_code", ["geometry_work_limit", "resource_limit"])
    def test_replaces_terminal_fingerprint_cap_refusals(
        self,
        db_session,
        stored,
        make_derivative,
        make_geometry_fingerprint,
        make_system_config,
        monkeypatch,
        failure_code,
    ):
        mesh = trimesh.creation.icosphere(subdivisions=2, radius=10)
        artifact = stored("sphere.3mf", three_mf(meshes={1: mesh}))
        make_derivative(
            artifact,
            DerivativeKind.METADATA,
            recipe_version=6,
            state=DerivativeState.FAILED,
            exhausted=True,
            failure_reason="resource_limit",
        )
        make_derivative(
            artifact,
            DerivativeKind.THUMBNAIL,
            recipe_version=4,
            state=DerivativeState.FAILED,
            exhausted=True,
            failure_reason="resource_limit",
        )
        cached = make_geometry_fingerprint(
            artifact, state="failed", failure_code=failure_code
        )
        make_system_config(
            similarity_settings_json=json.dumps(
                {"enabled": True, "fingerprint_on_ingest": True, "triangle_cap": 100}
            )
        )
        monkeypatch.setattr(extensions, "_derivatives", similarity_ingestion)

        outcome = producers.derive_mesh(artifact.id)

        assert outcome.kinds == {
            DerivativeKind.METADATA: DerivativeState.READY,
            DerivativeKind.THUMBNAIL: DerivativeState.READY,
        }
        db_session.expire_all()
        rows = _rows(db_session, artifact.id)
        assert (
            rows[DerivativeKind.METADATA].recipe_version
            == kinds.recipes_for(artifact)[DerivativeKind.METADATA]
        )
        assert (
            rows[DerivativeKind.THUMBNAIL].recipe_version
            == kinds.recipes_for(artifact)[DerivativeKind.THUMBNAIL]
        )
        metadata = db_session.exec(
            select(Metadata).where(Metadata.file_id == artifact.id)
        ).one()
        assert metadata.triangle_count == 320
        assert metadata.bbox_x_mm == 20
        fresh = db_session.get(File, artifact.id)
        assert fresh.thumbnail_path is not None
        assert get_backend().exists(fresh.thumbnail_path)
        fingerprint = db_session.exec(
            select(GeometryFingerprint).where(
                GeometryFingerprint.file_id == artifact.id
            )
        ).one()
        assert fingerprint.id == cached.id
        assert fingerprint.state == "failed"
        assert fingerprint.failure_code == "geometry_work_limit"

    def test_derives_every_mesh_kind_from_one_load(
        self, db_session: Session, stored, announced
    ) -> None:
        artifact = stored("cube.stl", content.binary_stl())

        outcome = producers.derive_mesh(artifact.id)

        assert outcome.kinds == {
            DerivativeKind.METADATA: "ready",
            DerivativeKind.THUMBNAIL: "ready",
        }
        rows = _rows(db_session, artifact.id)
        assert {kind: row.state for kind, row in rows.items()} == {
            DerivativeKind.METADATA: DerivativeState.READY,
            DerivativeKind.THUMBNAIL: DerivativeState.READY,
        }
        meta = db_session.exec(
            select(Metadata).where(Metadata.file_id == artifact.id)
        ).one()
        assert meta.triangle_count == 12
        published = db_session.get(File, artifact.id)
        assert published is not None and published.thumbnail_path
        assert get_backend().exists(published.thumbnail_path)
        assert rows[DerivativeKind.THUMBNAIL].storage_key == published.thumbnail_path

    def test_replaces_rounded_small_measurements(
        self, db_session, stored, make_derivative, make_metadata
    ):
        mesh = trimesh.creation.box(extents=[0.001, 0.002, 0.003])
        artifact = stored("small.3mf", three_mf(meshes={1: mesh}))
        make_metadata(artifact, bbox_x_mm=0, bbox_y_mm=0, bbox_z_mm=0, volume_mm3=0)
        make_derivative(artifact, DerivativeKind.METADATA, recipe_version=4)
        make_derivative(artifact, DerivativeKind.THUMBNAIL)

        outcome = producers.derive_mesh(artifact.id)

        db_session.expire_all()
        meta = db_session.exec(
            select(Metadata).where(Metadata.file_id == artifact.id)
        ).one()
        # lib3mf reads each centred corner as a float32.
        sides = tuple(2 * float(np.float32(edge / 2)) for edge in (0.001, 0.002, 0.003))
        assert outcome.kinds[DerivativeKind.METADATA] == DerivativeState.READY
        assert (meta.bbox_x_mm, meta.bbox_y_mm, meta.bbox_z_mm) == pytest.approx(
            sides, rel=1e-12, abs=0
        )
        assert meta.volume_mm3 == pytest.approx(math.prod(sides), rel=1e-12, abs=0)
        assert read_volume(meta) == VolumeMeasured(meta.volume_mm3)

    def test_replaces_stale_inconsistent_winding_volume(
        self, db_session, stored, make_derivative, make_metadata
    ):
        mesh = trimesh.creation.box(extents=[10, 10, 10])
        mesh.faces[0] = mesh.faces[0][::-1]
        artifact = stored("inconsistent.stl", mesh.export(file_type="stl"))
        make_metadata(artifact, volume_mm3=500)
        make_derivative(artifact, DerivativeKind.METADATA, recipe_version=3)
        make_derivative(artifact, DerivativeKind.THUMBNAIL)

        outcome = producers.derive_mesh(artifact.id)

        db_session.expire_all()
        meta = db_session.exec(
            select(Metadata).where(Metadata.file_id == artifact.id)
        ).one()
        assert outcome.kinds[DerivativeKind.METADATA] == DerivativeState.READY
        assert meta.volume_mm3 is None
        assert read_volume(meta) == VolumeUnavailable(
            VolumeUnavailableCause.INCONSISTENT_WINDING
        )

    def test_refused_geometry_is_terminal_with_an_embedded_preview(
        self, db_session, stored, monkeypatch
    ):
        import io

        from PIL import Image

        monkeypatch.setitem(_overlay, "mesh_max_render_triangles", 100)
        monkeypatch.setitem(_overlay, "mesh_memory_budget_fraction", 0)
        image = io.BytesIO()
        Image.new("RGB", (32, 32), "red").save(image, format="PNG")
        data = three_mf(
            build=tuple((1, None) for _ in range(2049)),
            extras={"Metadata/thumbnail.png": image.getvalue()},
        )
        artifact = stored("repeated.3mf", data)

        result = producers.derive_mesh(artifact.id)

        assert result.kinds[DerivativeKind.METADATA] == DerivativeState.FAILED
        rows = _rows(db_session, artifact.id)
        row = rows[DerivativeKind.METADATA]
        assert row.failure_reason == "resource_limit"
        assert row.next_attempt_at is None
        assert row.attempts == settings.derivative_max_attempts
        assert (
            row.recipe_version == kinds.recipes_for(artifact)[DerivativeKind.METADATA]
        )
        assert result.kinds[DerivativeKind.THUMBNAIL] == DerivativeState.READY
        thumbnail = rows[DerivativeKind.THUMBNAIL]
        assert (
            thumbnail.recipe_version
            == kinds.recipes_for(artifact)[DerivativeKind.THUMBNAIL]
        )
        assert json.loads(thumbnail.output_json)["strategy"] == "embedded"
        assert thumbnail.storage_key is not None
        assert get_backend().exists(thumbnail.storage_key)
        original = get_backend().read_bytes(artifact.path)
        assert original == data
        with zipfile.ZipFile(io.BytesIO(original)) as archive:
            assert archive.read("Metadata/thumbnail.png") == image.getvalue()

    def test_recreates_a_cover_when_enabled(self, db_session, stored):
        policy.update(db_session, {policy.SettingName.RECREATE_EMBEDDED_COVERS: True})
        artifact = stored(
            "pictured.3mf",
            three_mf(extras={"Metadata/thumbnail.png": content.png()}),
        )

        result = producers.derive_mesh(artifact.id)

        assert result.kinds[DerivativeKind.THUMBNAIL] == DerivativeState.READY
        row = _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL]
        assert json.loads(row.output_json)["strategy"] == "full"
        assert row.has_embedded_3mf_preview is True

    def test_publishes_embedded_cover_without_render_preparation(
        self, db_session, stored, monkeypatch
    ):
        from app.modules.media import thumbnail_handoff
        from app.runtime.native_admission import Resources

        artifact = stored(
            "pictured.3mf",
            three_mf(extras={"Metadata/thumbnail.png": content.png()}),
        )
        handoff = thumbnail_handoff.HandoffPlan(
            640, 480, Resources(1, 100), Resources(4, 400)
        )
        monkeypatch.setattr(thumbnail_handoff, "plan", lambda *args: handoff)
        monkeypatch.setattr(
            thumbnail_handoff,
            "reserve",
            lambda *args: pytest.fail("embedded cover entered GPU preparation"),
        )
        generate = mesh_isolation.generate

        def worker(request, *, on_output):
            assert not request.include_thumbnail
            return generate(request, on_output=on_output)

        monkeypatch.setattr(mesh_isolation, "generate", worker)
        producers.derive_mesh(artifact.id)

        row = _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL]
        assert json.loads(row.output_json)["strategy"] == "embedded"
        assert row.has_embedded_3mf_preview is True

    @pytest.mark.parametrize(
        "picture",
        [pytest.param(content.png(), id="present"), pytest.param(None, id="absent")],
    )
    def test_logs_the_parent_embedded_probe(self, stored, caplog, picture):
        extras = {"Metadata/thumbnail.png": picture} if picture is not None else {}
        source = three_mf(extras=extras)
        artifact = stored("probed.3mf", source)
        caplog.set_level(logging.INFO, logger="app.modules.media.mesh_observability")

        identity = ExecutionIdentity("job-1", "job-1:e:1", "derivatives.mesh")
        with execution_scope(identity):
            producers.derive_mesh(artifact.id)

        records = [
            json.loads(record.getMessage().removeprefix("mesh_phases "))
            for record in caplog.records
            if record.getMessage().startswith("mesh_phases ")
        ]
        parent_record = next(
            record for record in records if record["execution_id"] is None
        )
        (phase,) = parent_record["stages"]
        assert (
            parent_record["file_id"],
            parent_record["job_execution_id"],
            phase["phase"],
            phase["input_bytes"],
            phase["output_bytes"],
        ) == (
            artifact.id,
            identity.execution_id,
            "embedded",
            len(source),
            len(picture) if picture is not None else None,
        )

    @pytest.mark.parametrize(
        "extras", [{}, {"Metadata/thumbnail.png": content.png()[:30]}]
    )
    def test_renders_when_no_usable_picture_is_present(
        self, db_session, stored, extras
    ):
        artifact = stored("no-picture.3mf", three_mf(extras=extras))

        producers.derive_mesh(artifact.id)

        row = _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL]
        assert json.loads(row.output_json)["strategy"] == "full"
        assert row.has_embedded_3mf_preview is False

    def test_keeps_fingerprints_with_an_embedded_cover(
        self, db_session, stored, make_system_config, monkeypatch
    ):
        artifact = stored(
            "pictured-fingerprint.3mf",
            three_mf(extras={"Metadata/thumbnail.png": content.png()}),
        )
        make_system_config(
            similarity_settings_json=json.dumps(
                {"enabled": True, "fingerprint_on_ingest": True}
            )
        )
        monkeypatch.setattr(extensions, "_derivatives", similarity_ingestion)

        producers.derive_mesh(artifact.id)

        fingerprint = db_session.exec(
            select(GeometryFingerprint).where(
                GeometryFingerprint.file_id == artifact.id,
                GeometryFingerprint.component_index == 0,
            )
        ).one()
        assert fingerprint.state == "ready"

    def test_uses_the_embedded_picture_after_a_renderer_refusal(
        self, db_session, stored, monkeypatch
    ):
        from app.modules.media import mesh_render, thumbnail_handoff
        from app.modules.media.thumbnail_engine import ThumbnailEngine

        policy.update(db_session, {policy.SettingName.RECREATE_EMBEDDED_COVERS: True})
        artifact = stored(
            "renderer-refused.3mf",
            three_mf(extras={"Metadata/thumbnail.png": content.png()}),
        )
        monkeypatch.setattr(thumbnail_handoff, "plan", lambda *args: None)
        monkeypatch.setattr(mesh_isolation, "generate", ThumbnailEngine().generate)
        render = []

        def refuse(*args, **kwargs):
            render.append(args)
            return None

        monkeypatch.setattr(mesh_render, "render_scene_thumbnail", refuse)

        producers.derive_mesh(artifact.id)

        assert len(render) == 1
        row = _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL]
        assert row.state is DerivativeState.READY
        assert json.loads(row.output_json)["strategy"] == "embedded"

    def test_requeues_only_affected_covers(self, db_session, stored):
        from app.modules.derivatives.source import DerivativeSource

        pictured = stored(
            "pictured.3mf",
            three_mf(extras={"Metadata/thumbnail.png": content.png()}),
        )
        plain = stored("plain.3mf", three_mf())
        stl = stored("different-format.stl", content.binary_stl())
        for artifact in (pictured, plain, stl):
            producers.derive_mesh(artifact.id)
        source = DerivativeSource(kinds.group(JobKind.DERIVATIVES_MESH))
        assert source.pending(db_session, now=utcnow(), limit=10) == []

        for enabled, strategy in ((True, "full"), (False, "embedded")):
            policy.update(
                db_session, {policy.SettingName.RECREATE_EMBEDDED_COVERS: enabled}
            )
            pending = source.pending(db_session, now=utcnow(), limit=10)
            assert [item.subject_key for item in pending] == [f"file/{pictured.id}"]
            assert producers.derive_mesh(pictured.id).kinds == {
                DerivativeKind.THUMBNAIL: DerivativeState.READY
            }
            row = _rows(db_session, pictured.id)[DerivativeKind.THUMBNAIL]
            assert json.loads(row.output_json)["strategy"] == strategy

    def test_preserves_a_chosen_cover_on_regeneration(
        self, db_session, stored, make_model_cover
    ):
        artifact = stored(
            "pictured.3mf",
            three_mf(extras={"Metadata/thumbnail.png": content.png()}),
        )
        producers.derive_mesh(artifact.id)
        chosen = make_model_cover(db_session.get_one(Model, artifact.model_id))
        before = (chosen.filename, chosen.sha256)

        policy.update(db_session, {policy.SettingName.RECREATE_EMBEDDED_COVERS: True})
        producers.derive_mesh(artifact.id)

        db_session.expire_all()
        after = db_session.get_one(ModelCover, artifact.model_id)
        assert (after.filename, after.sha256) == before

    def test_replaces_a_previous_recipe_render(self, db_session, stored):
        artifact = stored(
            "pictured.3mf",
            three_mf(extras={"Metadata/thumbnail.png": content.png()}),
        )
        policy.update(db_session, {policy.SettingName.RECREATE_EMBEDDED_COVERS: True})
        producers.derive_mesh(artifact.id)
        previous = _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL]
        assert json.loads(previous.output_json)["strategy"] == "full"
        previous.recipe_version = kinds.THREE_MF_THUMBNAIL_RECIPE - 1
        previous.has_embedded_3mf_preview = None
        db_session.add(previous)
        db_session.commit()
        policy.update(db_session, {policy.SettingName.RECREATE_EMBEDDED_COVERS: None})

        producers.derive_mesh(artifact.id)

        db_session.refresh(artifact)
        current = records.rows_for(db_session, artifact)[DerivativeKind.THUMBNAIL]
        assert json.loads(current.output_json)["strategy"] == "embedded"
        assert artifact.thumbnail_path == current.storage_key

    def test_a_failed_mesh_worker_still_publishes_the_slicer_picture(
        self, db_session, stored, monkeypatch
    ):
        policy.update(db_session, {policy.SettingName.RECREATE_EMBEDDED_COVERS: True})
        import io

        from PIL import Image

        image = io.BytesIO()
        Image.new("RGB", (32, 32), "red").save(image, format="PNG")
        artifact = stored(
            "crashing.3mf",
            three_mf(extras={"Metadata/thumbnail.png": image.getvalue()}),
        )

        def crash(*_args, **_kwargs):
            raise mesh_isolation.MeshWorkerError(ThumbnailFailureReason.RESOURCE_LIMIT)

        monkeypatch.setattr(producers.mesh.mesh_isolation, "generate", crash)

        result = producers.derive_mesh(artifact.id)

        assert result.kinds[DerivativeKind.THUMBNAIL] == DerivativeState.READY
        assert result.kinds[DerivativeKind.METADATA] == DerivativeState.FAILED
        rows = _rows(db_session, artifact.id)
        assert json.loads(rows[DerivativeKind.THUMBNAIL].output_json)["strategy"] == (
            "embedded"
        )
        assert get_backend().exists(rows[DerivativeKind.THUMBNAIL].storage_key)
        assert rows[DerivativeKind.METADATA].failure_reason == "resource_limit"

    def test_embedded_preview_survives_refused_geometry(
        self, db_session, stored, monkeypatch
    ):
        import io

        from PIL import Image

        monkeypatch.setitem(_overlay, "mesh_max_render_triangles", 100)
        monkeypatch.setitem(_overlay, "mesh_memory_budget_fraction", 0)
        image = io.BytesIO()
        Image.new("RGB", (32, 32), "red").save(image, format="PNG")
        artifact = stored(
            "repeated.3mf",
            three_mf(
                build=tuple((1, None) for _ in range(40)),
                extras={"Metadata/thumbnail.png": image.getvalue()},
            ),
        )

        result = producers.derive_mesh(artifact.id)

        assert result.kinds[DerivativeKind.THUMBNAIL] == DerivativeState.READY
        row = _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL]
        assert row.storage_key is not None
        assert get_backend().exists(row.storage_key)

    def test_malformed_mesh_does_not_publish_successful_unknown_metadata(
        self, db_session, stored
    ):
        artifact = stored("invalid.3mf", b"not a zip")
        producers.derive_mesh(artifact.id)
        row = _rows(db_session, artifact.id)[DerivativeKind.METADATA]
        assert row.state == DerivativeState.FAILED
        assert row.next_attempt_at is None

    def test_the_thumbnail_represents_its_model(
        self, db_session: Session, stored, make_collection, make_tag, sql_statements
    ) -> None:
        artifact = stored("cube.stl", content.binary_stl())
        model = db_session.get_one(Model, artifact.model_id)
        model.collection_id = make_collection().id
        model.tags = [make_tag()]
        db_session.commit()
        file_id, model_id = artifact.id, model.id

        with sql_statements.recording():
            producers.derive_mesh(file_id)

        db_session.expire_all()
        assert db_session.get_one(Model, model_id).thumbnail_file_id == file_id
        assert not [
            statement.sql
            for statement in sql_statements.statements
            if " FROM collections " in f" {' '.join(statement.sql.split())} "
            or "model_tags" in statement.sql
        ]

    def test_tells_the_models_viewers_what_changed(self, stored, announced) -> None:
        artifact = stored("cube.stl", content.binary_stl())

        producers.derive_mesh(artifact.id)

        assert {(n["channel"], n["kind"], n["state"]) for n in announced} == {
            (f"model:{artifact.model_id}", DerivativeKind.METADATA, "ready"),
            (f"model:{artifact.model_id}", DerivativeKind.THUMBNAIL, "ready"),
        }

    def test_derives_only_what_is_still_owed(
        self, db_session: Session, stored, make_derivative
    ) -> None:
        artifact = stored("cube.stl", content.binary_stl())
        make_derivative(artifact, DerivativeKind.METADATA)

        outcome = producers.derive_mesh(artifact.id)

        assert outcome.kinds == {DerivativeKind.THUMBNAIL: "ready"}
        assert (
            db_session.exec(
                select(Metadata).where(Metadata.file_id == artifact.id)
            ).first()
            is None
        )

    def test_a_fully_derived_artifact_is_left_alone(
        self, stored, make_derivative, announced
    ) -> None:
        artifact = stored("cube.stl", content.binary_stl())
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(artifact, DerivativeKind.THUMBNAIL)

        assert producers.derive_mesh(artifact.id).kinds == {}
        assert announced == []

    def test_a_trashed_artifact_is_not_derived(
        self, db_session: Session, stored
    ) -> None:
        from app.core.time import utcnow

        artifact = stored("cube.stl", content.binary_stl(), deleted_at=utcnow())

        assert producers.derive_mesh(artifact.id).kinds == {}
        assert _rows(db_session, artifact.id) == {}

    def test_unreadable_bytes_fail_transiently(
        self, db_session: Session, stored, remove_blob_key
    ) -> None:
        # The object may come back (a storage outage); a retry can succeed.
        artifact = stored("cube.stl", content.binary_stl())
        remove_blob_key(artifact.path)

        outcome = producers.derive_mesh(artifact.id)

        assert outcome.kinds == {
            DerivativeKind.METADATA: "failed",
            DerivativeKind.THUMBNAIL: "failed",
        }
        rows = _rows(db_session, artifact.id)
        assert all(row.failure_reason == "invalid_source" for row in rows.values())
        assert all(row.next_attempt_at is not None for row in rows.values())

    # The binding is process-wide: monkeypatch restores whatever the process
    # had bound, so later tests still get the similarity extension.
    def test_hands_geometry_fingerprints_to_similarity(
        self, stored, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        artifact = stored("cube.stl", content.binary_stl())
        similarity = FingerprintSink()
        monkeypatch.setattr(extensions, "_derivatives", similarity)

        producers.derive_mesh(artifact.id)

        assert similarity.received == [artifact.id]

    def test_a_similarity_failure_does_not_fail_the_geometry(
        self, stored, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Fingerprints are evidence similarity can re-derive; the geometry the
        # load produced is still good.
        artifact = stored("cube.stl", content.binary_stl())
        monkeypatch.setattr(extensions, "_derivatives", FingerprintSink(broken=True))

        outcome = producers.derive_mesh(artifact.id)

        assert outcome.kinds == {
            DerivativeKind.METADATA: "ready",
            DerivativeKind.THUMBNAIL: "ready",
        }

    def test_a_render_that_cannot_work_is_terminal(
        self, db_session: Session, stored
    ) -> None:
        # Bytes that parse to no geometry will never render; retrying only
        # burns render capacity.
        artifact = stored("broken.stl", b"solid broken\nendsolid broken\n")

        outcome = producers.derive_mesh(artifact.id)

        assert outcome.kinds[DerivativeKind.THUMBNAIL] == "failed"
        row = _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL]
        assert row.attempts == settings.derivative_max_attempts
        assert row.next_attempt_at is None

    def test_a_worker_over_its_memory_budget_fails_both_kinds_terminally(
        self, db_session: Session, stored, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#259: the file that exhausts memory is recorded, and this process lives.

        A budget no interpreter can meet stands in for a mesh the size caps
        mis-sized. Retrying the same bytes would repeat the kill, so both kinds
        are terminal at once instead of backing off into an hourly crash loop.
        """
        monkeypatch.setattr(mesh_isolation, "memory_budget_bytes", lambda: 8 * 1024**2)
        artifact = stored("cube.stl", content.binary_stl())

        outcome = producers.derive_mesh(artifact.id)

        assert outcome.kinds == {
            DerivativeKind.METADATA: "failed",
            DerivativeKind.THUMBNAIL: "failed",
        }
        for row in _rows(db_session, artifact.id).values():
            assert row.failure_reason == "resource_limit"
            assert row.attempts == settings.derivative_max_attempts
            assert row.next_attempt_at is None

    def test_a_worker_that_times_out_is_retried_later(
        self, db_session: Session, stored, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Slowness may be the machine, not the file, so it keeps its backoff.
        # A deadline no worker can meet, however it is started: a warm one
        # answers a small file well inside a fifth of a second.
        monkeypatch.setitem(_overlay, "mesh_worker_timeout_seconds", 0.001)
        artifact = stored("cube.stl", content.binary_stl())

        outcome = producers.derive_mesh(artifact.id)

        assert outcome.kinds[DerivativeKind.THUMBNAIL] == "failed"
        row = _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL]
        assert row.failure_reason == "timeout"
        assert row.attempts < settings.derivative_max_attempts
        assert row.next_attempt_at is not None

    def test_a_3mf_that_repeats_one_part_beyond_the_budget_is_derived_safely(
        self, db_session: Session, stored, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The #259 shape through the whole pipeline: stored, derived, recorded."""
        monkeypatch.setitem(_overlay, "mesh_max_render_triangles", 1000)
        monkeypatch.setitem(_overlay, "mesh_memory_budget_fraction", 0.0)
        placements = tuple((1, f"1 0 0 0 1 0 0 0 1 {i * 5} 0 0") for i in range(400))
        artifact = stored("plate.3mf", three_mf(build=placements))

        outcome = producers.derive_mesh(artifact.id)

        assert outcome.kinds[DerivativeKind.THUMBNAIL] == "failed"
        row = _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL]
        assert row.failure_reason == "resource_limit"
        assert row.next_attempt_at is None

    def test_a_storage_failure_while_publishing_is_transient(
        self, db_session: Session, stored, monkeypatch
    ) -> None:
        artifact = stored("cube.stl", content.binary_stl())

        def collision(*_args, **_kwargs):
            raise ThumbnailPublicationError("thumbnail_key_collision")

        monkeypatch.setattr(producers.covers, "prepare_thumbnail", collision)

        with pytest.raises(
            ThumbnailPublicationError, match="^thumbnail_key_collision$"
        ):
            producers.derive_mesh(artifact.id)

        rows = _rows(db_session, artifact.id)
        assert rows[DerivativeKind.METADATA].state is DerivativeState.READY
        metadata = db_session.exec(
            select(Metadata).where(Metadata.file_id == artifact.id)
        ).one()
        assert metadata.triangle_count == 12
        row = rows[DerivativeKind.THUMBNAIL]
        assert row.state is DerivativeState.FAILED
        assert (row.failure_reason, row.next_attempt_at is not None) == (
            "storage",
            True,
        )


class TestReplaceMaterialRequirements:
    """Deriving one revision's G-code replaces that revision's materials only."""

    @pytest.fixture
    def revisions(self, db_session: Session, stored, make_file) -> tuple[File, File]:
        older = stored("part-v1.gcode", content.gcode(marker="older"))
        data = content.gcode(marker="newer")
        newer = make_file(
            db_session.get_one(Model, older.model_id),
            filename="part-v2.gcode",
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
        )
        get_backend().write_bytes(data, newer.path)
        return older, newer

    @pytest.fixture
    def derive(
        self, db_session: Session, monkeypatch
    ) -> Callable[[File, object], None]:
        """Derive one revision as if its slicer facts were ``requirements``."""
        from app.modules.media import gcode_parser

        def run(artifact: File, requirements: object) -> None:
            records.invalidate(db_session, artifact, [DerivativeKind.METADATA])
            db_session.commit()
            monkeypatch.setattr(
                gcode_parser,
                "parse",
                lambda _path: {"material_requirements": requirements},
            )
            outcome = producers.derive_gcode(artifact.id)
            assert outcome.kinds[DerivativeKind.METADATA] == DerivativeState.READY

        return run

    @pytest.fixture
    def described(
        self, revisions: tuple[File, File], derive: Callable[[File, object], None]
    ) -> tuple[File, File]:
        """Both revisions need tools 0 and 1, each with its own materials."""
        older, newer = revisions
        derive(
            older,
            [
                {"tool_index": 0, "material_type": "PLA", "color_hex": "#111111"},
                {"tool_index": 1, "material_type": "PETG", "color_hex": "#222222"},
            ],
        )
        derive(
            newer,
            [
                {"tool_index": 0, "material_type": "ABS", "color_hex": "#333333"},
                {"tool_index": 1, "material_type": "TPU", "color_hex": "#444444"},
            ],
        )
        return older, newer

    @pytest.mark.parametrize("replaced", [0, 1], ids=["older", "newer"])
    def test_preserves_the_other_revision(
        self, db_session, described, derive, replaced
    ) -> None:
        target, sibling = described[replaced], described[1 - replaced]
        untouched = _requirement_rows(db_session, sibling.id)
        assert len(untouched) == 2

        derive(target, [{"tool_index": 0, "material_type": "ASA"}])

        assert _materials(db_session, target.id) == [(0, "ASA", None)]
        assert _requirement_rows(db_session, sibling.id) == untouched

    def test_repeating_a_replacement_changes_nothing_else(
        self, db_session, described, derive
    ) -> None:
        target, sibling = described
        untouched = _requirement_rows(db_session, sibling.id)
        replacement = [
            {"tool_index": 0, "material_type": "ASA", "color_hex": "#555555"},
            {"tool_index": 2, "material_type": "PC", "color_hex": None},
        ]

        for _ in range(2):
            derive(target, replacement)

            assert _materials(db_session, target.id) == [
                (0, "ASA", "#555555"),
                (2, "PC", None),
            ]
            assert _requirement_rows(db_session, sibling.id) == untouched

    @pytest.mark.parametrize(
        ("requirements", "expected"),
        [
            pytest.param([], [], id="empty"),
            pytest.param(None, [], id="absent"),
            pytest.param("PLA", [], id="not-a-list"),
            pytest.param(
                [
                    "PLA",
                    {"tool_index": 0},
                    {"tool_index": 0, "material_type": None},
                    {"tool_index": 1, "material_type": "  "},
                ],
                [],
                id="all-discarded",
            ),
            pytest.param(
                [
                    {"tool_index": 1, "material_type": ""},
                    {"material_type": " ASA ", "color_hex": "#555555"},
                ],
                [(0, "ASA", "#555555")],
                id="some-discarded",
            ),
        ],
    )
    def test_clears_requirements_the_new_facts_do_not_name(
        self, db_session, described, derive, requirements, expected
    ) -> None:
        target, sibling = described
        untouched = _requirement_rows(db_session, sibling.id)

        derive(target, requirements)

        assert _materials(db_session, target.id) == expected
        assert _requirement_rows(db_session, sibling.id) == untouched

    def test_restores_the_previous_requirements_when_publication_aborts(
        self, db_session, described, derive, monkeypatch
    ) -> None:
        from app.modules.printing.expenses import late_material

        target, sibling = described
        before = [_requirement_rows(db_session, file.id) for file in described]
        replaced: list[list[tuple[int, str | None, str | None]]] = []

        def abort(session, file, *_args, **_kwargs):
            replaced.append(_materials(session, file.id))
            raise RuntimeError("abort_publication")

        monkeypatch.setattr(late_material, "publish", abort)
        with pytest.raises(RuntimeError, match="abort_publication"):
            derive(target, [{"tool_index": 0, "material_type": "ASA"}])

        assert replaced == [[(0, "ASA", None)]]
        assert [_requirement_rows(db_session, file.id) for file in described] == before
        assert (
            _rows(db_session, target.id)[DerivativeKind.METADATA].state
            is DerivativeState.RUNNING
        )

    def test_restores_the_previous_requirements_when_a_tool_repeats(
        self, db_session, described, derive
    ) -> None:
        target, _sibling = described
        before = [_requirement_rows(db_session, file.id) for file in described]

        with pytest.raises(
            IntegrityError, match="artifact_material_requirements.tool_index"
        ):
            derive(
                target,
                [
                    {"tool_index": 0, "material_type": "ASA"},
                    {"tool_index": 0, "material_type": "PC"},
                ],
            )

        assert [_requirement_rows(db_session, file.id) for file in described] == before


class TestDeriveGcode:
    @pytest.mark.parametrize(
        ("filename", "old_recipe"),
        [
            ("whole.gcode", None),
            ("whole.g", None),
            ("whole.gco", None),
            ("whole.gcode", 12),
        ],
    )
    def test_publishes_plain_source_demand(
        self, db_session, stored, make_derivative, filename, old_recipe
    ):
        artifact = stored(
            filename,
            b"; estimated printing time (normal mode) = 30m 12s\n"
            + (
                b"; filament used [g] = 60\n"
                if old_recipe
                else b"; filament used [g] = 6.8\n"
            )
            + b"G28\nG1 Z0.2 F300",
        )
        if old_recipe is not None:
            from datetime import timedelta

            from app.db.models import WorkPriority
            from app.modules.derivatives.kinds import group, subject_key
            from app.modules.derivatives.source import DerivativeSource

            artifact.uploaded_at = utcnow() - timedelta(days=30)
            db_session.add(artifact)
            db_session.add(Metadata(file_id=artifact.id, filament_weight_g=60))
            db_session.commit()
            make_derivative(
                artifact, DerivativeKind.METADATA, recipe_version=old_recipe
            )
            make_derivative(artifact, DerivativeKind.THUMBNAIL)
            source = DerivativeSource(group(JobKind.DERIVATIVES_GCODE))
            assert subject_key(artifact.id) in {
                item.subject_key
                for item in source.pending(db_session, now=utcnow(), limit=20)
                if item.priority is WorkPriority.BACKFILL
            }

        outcome = producers.derive_gcode(artifact.id)

        assert outcome.kinds[DerivativeKind.METADATA] == DerivativeState.READY
        output = json.loads(
            _rows(db_session, artifact.id)[DerivativeKind.METADATA].output_json
        )
        assert output["plain_gcode_demand"] == {
            "source_sha256": artifact.sha256,
            "grams": "60" if old_recipe else "6.8",
        }

    def test_aggregate_only_source_has_no_roll_proof(self, db_session, stored):
        artifact = stored(
            "total.gcode", b"; total filament used [g] = 6.8\nG28\nM104 S210\n"
        )

        producers.derive_gcode(artifact.id)

        output = json.loads(
            _rows(db_session, artifact.id)[DerivativeKind.METADATA].output_json
        )
        assert "plain_gcode_demand" not in output

    def test_uses_sliced_archive_thumbnail(self, db_session, stored):
        package = io.BytesIO()
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("Metadata/plate_1.gcode", b"G28\n")
            archive.writestr("Metadata/plate_1.png", content.png())
        artifact = stored("project.gcode.3mf", package.getvalue())
        outcome = producers.derive_gcode(artifact.id)
        assert outcome.kinds[DerivativeKind.THUMBNAIL] == DerivativeState.READY
        db_session.refresh(artifact)
        assert artifact.thumbnail_path is not None
        assert get_backend().exists(artifact.thumbnail_path)

    def test_parses_single_plate_slicer_metadata(self, db_session, stored):
        package = io.BytesIO()
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr(
                "Metadata/plate_7.gcode",
                (FIXTURES_DIR / "real_orca_ender3_benchy.gcode").read_bytes(),
            )
        artifact = stored("project.gcode.3mf", package.getvalue())
        outcome = producers.derive_gcode(artifact.id)
        metadata = db_session.exec(
            select(Metadata).where(Metadata.file_id == artifact.id)
        ).one()
        assert outcome.kinds[DerivativeKind.METADATA] == DerivativeState.READY
        assert metadata.slicer_name == "OrcaSlicer"
        assert metadata.estimated_time_s is not None

    def test_keeps_plate_specific_fields_out_of_shared_settings(
        self, db_session, stored, make_derivative
    ):
        package = io.BytesIO()
        with zipfile.ZipFile(package, "w") as archive:
            for number, duration, weight, nozzle in (
                (1, "7h 44m 22s", "419.18", "0.4"),
                (2, "41m 5s", "13.03", "0.6"),
            ):
                archive.writestr(
                    f"Metadata/plate_{number}.gcode",
                    f"; total estimated time: {duration}\n"
                    f"; total filament weight [g] : {weight}\n"
                    "; printer_model = Bambu Lab P1S\n"
                    "; layer_height = 0.2\n"
                    f"; nozzle_diameter = {nozzle}\n",
                )
        artifact = stored("project.gcode.3mf", package.getvalue())
        make_derivative(
            artifact,
            DerivativeKind.METADATA,
            recipe_version=kinds.GCODE_METADATA_RECIPE - 1,
            state=DerivativeState.SKIPPED,
            failure_reason="per_plate_metadata",
        )
        outcome = producers.derive_gcode(artifact.id)
        metadata = db_session.exec(
            select(Metadata).where(Metadata.file_id == artifact.id)
        ).one()
        assert outcome.kinds[DerivativeKind.METADATA] == DerivativeState.READY
        assert metadata.printer_model == "Bambu Lab P1S"
        assert metadata.layer_height_mm == 0.2
        assert metadata.nozzle_diameter_mm is None
        assert metadata.estimated_time_s is None
        assert metadata.filament_weight_g is None
        output = json.loads(
            records.rows_for(db_session, artifact)[DerivativeKind.METADATA].output_json
        )
        plate_metadata = output["plate_metadata"]
        assert [plate["number"] for plate in plate_metadata] == [1, 2]
        assert [plate["metadata"]["estimated_time_s"] for plate in plate_metadata] == [
            27862,
            2465,
        ]
        assert [plate["metadata"]["filament_weight_g"] for plate in plate_metadata] == [
            419.18,
            13.03,
        ]

    def test_unsliced_archive_metadata_is_skipped(self, db_session, stored):
        from tests.fixtures.three_mf_projects import build_sliced_project

        artifact = stored("project.gcode.3mf", build_sliced_project(plate_numbers=()))
        outcome = producers.derive_gcode(artifact.id)
        assert outcome.kinds[DerivativeKind.METADATA] == DerivativeState.SKIPPED
        assert (
            db_session.exec(
                select(Metadata).where(Metadata.file_id == artifact.id)
            ).first()
            is None
        )

    def test_refuses_malformed_sliced_metadata(self, db_session, stored):
        artifact = stored("broken.gcode.3mf", b"invalid zip")
        outcome = producers.derive_gcode(artifact.id)
        assert outcome.kinds[DerivativeKind.METADATA] == DerivativeState.FAILED
        assert (
            _rows(db_session, artifact.id)[DerivativeKind.METADATA].failure_reason
            == "invalid_source"
        )

    def test_persists_the_selected_plate_temperature(
        self, db_session: Session, stored
    ) -> None:
        artifact = stored(
            "supertack.gcode",
            b"; curr_bed_type = Supertack Plate\n"
            b"; supertack_plate_temp = 45,45,45,45\n"
            b"; textured_plate_temp = 55,55,55,55\n"
            b"; hot_plate_temp = 55,55,55,55\n",
        )

        producers.derive_gcode(artifact.id)

        metadata = db_session.exec(
            select(Metadata).where(Metadata.file_id == artifact.id)
        ).one()
        assert metadata.bed_temperature_c == 45

    def test_persists_captured_slicer_settings(
        self, db_session: Session, stored
    ) -> None:
        artifact = stored(
            "capture.gcode",
            (FIXTURES_DIR / "real_orca_ender3_benchy.gcode").read_bytes(),
        )

        producers.derive_gcode(artifact.id)

        output = json.loads(
            _rows(db_session, artifact.id)[DerivativeKind.METADATA].output_json
        )
        assert output["slicer_settings"]["filament"]["filament_flow_ratio"] == "0.98"

    def test_derives_every_gcode_kind_from_one_read(
        self, db_session: Session, stored
    ) -> None:
        data = (FIXTURES_DIR / "real_prusa_mk4_spatula.gcode").read_bytes()
        artifact = stored("spatula.gcode", data)

        outcome = producers.derive_gcode(artifact.id)

        assert outcome.kinds == {
            DerivativeKind.METADATA: "ready",
            DerivativeKind.THUMBNAIL: "ready",
        }
        meta = db_session.exec(
            select(Metadata).where(Metadata.file_id == artifact.id)
        ).one()
        assert meta.slicer_name
        rows = _rows(db_session, artifact.id)
        assert (
            json.loads(rows[DerivativeKind.THUMBNAIL].output_json)["strategy"]
            == "embedded"
        )

    def test_gcode_without_an_embedded_image_skips_its_thumbnail(
        self, db_session: Session, stored
    ) -> None:
        artifact = stored("plain.gcode", content.gcode(marker="plain"))

        outcome = producers.derive_gcode(artifact.id)

        assert outcome.kinds == {
            DerivativeKind.METADATA: "ready",
            DerivativeKind.THUMBNAIL: "skipped",
        }
        row = _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL]
        assert row.failure_reason == "no_embedded_thumbnail"

    def test_records_the_material_each_tool_needs(
        self, db_session: Session, stored
    ) -> None:
        from app.db.models import ArtifactMaterialRequirement

        data = (FIXTURES_DIR / "real_prusa_mk4_spatula.gcode").read_bytes()
        artifact = stored("spatula.gcode", data)

        producers.derive_gcode(artifact.id)

        requirements = db_session.exec(
            select(ArtifactMaterialRequirement).where(
                ArtifactMaterialRequirement.file_id == artifact.id
            )
        ).all()
        assert [req.tool_index for req in requirements] == [0]

    def test_persists_the_material_of_the_slot_the_plate_uses(
        self, db_session: Session, stored
    ) -> None:
        # Issue #445, through the real parser rather than a stand-in: the plate
        # prints with AMS slot 3, so its material is slot 3's, not slot 1's.
        from app.db.models import ArtifactMaterialRequirement

        artifact = stored(
            "slot3.gcode",
            b"; HEADER_BLOCK_START\n; filament: 3\n; HEADER_BLOCK_END\n"
            b"; filament_colour = #111111;#222222;#333333;#444444\n"
            b"; filament_type = PETG;PLA;PLA;PETG\n",
        )

        producers.derive_gcode(artifact.id)

        row = db_session.exec(
            select(Metadata).where(Metadata.file_id == artifact.id)
        ).one()
        assert row.material_type == "PLA"
        (requirement,) = db_session.exec(
            select(ArtifactMaterialRequirement).where(
                ArtifactMaterialRequirement.file_id == artifact.id
            )
        ).all()
        assert (requirement.tool_index, requirement.material_type) == (2, "PLA")

    def test_malformed_material_entries_are_dropped(
        self, db_session: Session, stored, monkeypatch
    ) -> None:
        from app.db.models import ArtifactMaterialRequirement
        from app.modules.media import gcode_parser

        monkeypatch.setattr(
            gcode_parser,
            "parse",
            lambda _path: {
                "material_requirements": [
                    "PLA",
                    {"tool_index": 1, "material_type": "  "},
                    {"tool_index": 2, "material_type": " PETG ", "color_hex": "#fff"},
                ]
            },
        )
        artifact = stored("multi.gcode", content.gcode(marker="multi"))

        producers.derive_gcode(artifact.id)

        (requirement,) = db_session.exec(
            select(ArtifactMaterialRequirement).where(
                ArtifactMaterialRequirement.file_id == artifact.id
            )
        ).all()
        assert (requirement.tool_index, requirement.material_type) == (2, "PETG")

    def test_derives_only_what_is_still_owed(
        self, db_session: Session, stored, make_derivative
    ) -> None:
        artifact = stored("plain.gcode", content.gcode(marker="owed"))
        make_derivative(artifact, DerivativeKind.METADATA)

        assert producers.derive_gcode(artifact.id).kinds == {
            DerivativeKind.THUMBNAIL: "skipped"
        }
        assert (
            db_session.exec(
                select(Metadata).where(Metadata.file_id == artifact.id)
            ).first()
            is None
        )

    def test_a_fully_derived_artifact_is_left_alone(
        self, stored, make_derivative
    ) -> None:
        artifact = stored("plain.gcode", content.gcode(marker="done"))
        make_derivative(artifact, DerivativeKind.METADATA)
        make_derivative(artifact, DerivativeKind.THUMBNAIL)

        assert producers.derive_gcode(artifact.id).kinds == {}

    def test_a_trashed_artifact_is_not_derived(self, stored) -> None:
        from app.core.time import utcnow

        artifact = stored(
            "plain.gcode", content.gcode(marker="trashed"), deleted_at=utcnow()
        )

        assert producers.derive_gcode(artifact.id).kinds == {}

    def test_an_embedded_image_that_does_not_decode_is_terminal(
        self, db_session: Session, stored, monkeypatch
    ) -> None:
        from app.modules.media import thumbnail

        monkeypatch.setattr(thumbnail, "extract", lambda _path: b"not an image")
        artifact = stored("plain.gcode", content.gcode(marker="garbled"))

        outcome = producers.derive_gcode(artifact.id)

        assert outcome.kinds[DerivativeKind.THUMBNAIL] == "failed"
        row = _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL]
        assert (row.failure_reason, row.next_attempt_at) == ("invalid_source", None)

    def test_a_profile_detection_failure_does_not_fail_the_metadata(
        self, db_session: Session, stored, monkeypatch
    ) -> None:
        from app.modules.printing import profile_detection

        def broken(*_args, **_kwargs):
            raise RuntimeError("profile table missing")

        monkeypatch.setattr(profile_detection, "upsert_detected_profiles", broken)
        artifact = stored("plain.gcode", content.gcode(marker="profiles"))

        assert (
            producers.derive_gcode(artifact.id).kinds[DerivativeKind.METADATA]
            == "ready"
        )

    def test_unreadable_bytes_fail_transiently(
        self, db_session: Session, stored, remove_blob_key
    ) -> None:
        artifact = stored("gone.gcode", content.gcode(marker="gone"))
        remove_blob_key(artifact.path)

        outcome = producers.derive_gcode(artifact.id)

        assert outcome.kinds == {
            DerivativeKind.METADATA: "failed",
            DerivativeKind.THUMBNAIL: "failed",
        }


class TestDeriveToolpath:
    @pytest.fixture
    def bgcode(self, stored):
        return stored(
            "plate.bgcode",
            b"GCDE\x01\x00\x00\x00\x01\x00" + b"\x00" * 16,
            file_type=FileType.GCODE,
        )

    # The converter subprocess itself is covered in media/test_toolpath.py;
    # here the boundary is stood in for so only the producer is under test.

    def test_publishes_a_converted_toolpath(
        self, db_session: Session, bgcode, monkeypatch
    ) -> None:
        def converted(_file, directory: Path) -> Path:
            output = directory / "input.gcode"
            output.write_bytes(b"G1 X1\n")
            return output

        monkeypatch.setattr(toolpath, "convert", converted)

        outcome = producers.derive_toolpath(bgcode.id)

        assert outcome.kinds == {DerivativeKind.TOOLPATH: "ready"}
        row = _rows(db_session, bgcode.id)[DerivativeKind.TOOLPATH]
        assert row.storage_key is not None
        assert get_backend().read_bytes(row.storage_key) == b"G1 X1\n"

    @pytest.mark.parametrize(
        "kind", [ErrorKind.UNPROCESSABLE, ErrorKind.TOO_LARGE, ErrorKind.NOT_FOUND]
    )
    def test_a_container_that_cannot_convert_is_terminal(
        self, db_session: Session, bgcode, monkeypatch, kind: ErrorKind
    ) -> None:
        def refused(*_args):
            raise OperationError("toolpath_invalid_bgcode", kind=kind)

        monkeypatch.setattr(toolpath, "convert", refused)

        outcome = producers.derive_toolpath(bgcode.id)

        assert outcome.kinds == {DerivativeKind.TOOLPATH: "failed"}
        row = _rows(db_session, bgcode.id)[DerivativeKind.TOOLPATH]
        assert (row.failure_reason, row.next_attempt_at) == (
            "toolpath_invalid_bgcode",
            None,
        )

    def test_a_vanished_source_is_transient(
        self, db_session: Session, bgcode, remove_blob_key
    ) -> None:
        remove_blob_key(bgcode.path)

        outcome = producers.derive_toolpath(bgcode.id)

        assert outcome.kinds == {DerivativeKind.TOOLPATH: "failed"}
        row = _rows(db_session, bgcode.id)[DerivativeKind.TOOLPATH]
        assert row.failure_reason == "file_blob_unavailable"
        assert row.next_attempt_at is not None

    def test_unreadable_content_is_transient(
        self, db_session: Session, bgcode, monkeypatch
    ) -> None:
        from app.modules.storage.artifact_content import ArtifactContentError

        def unreadable(*_args):
            raise ArtifactContentError("backend_unavailable")

        monkeypatch.setattr(toolpath, "convert", unreadable)

        assert producers.derive_toolpath(bgcode.id).kinds == {
            DerivativeKind.TOOLPATH: "failed"
        }
        row = _rows(db_session, bgcode.id)[DerivativeKind.TOOLPATH]
        assert (row.failure_reason, row.next_attempt_at is not None) == (
            "invalid_source",
            True,
        )

    def test_a_trashed_artifact_is_not_derived(self, stored) -> None:
        from app.core.time import utcnow

        artifact = stored(
            "gone.bgcode", b"GCDE\x01\x00\x00\x00\x01\x00", deleted_at=utcnow()
        )

        assert producers.derive_toolpath(artifact.id).kinds == {}

    def test_a_missing_converter_is_transient(
        self, db_session: Session, bgcode
    ) -> None:
        # Installing the converter fixes it; the derivative should come back.
        _overlay["bgcode_executable"] = "/nonexistent/printstash-bgcode"

        outcome = producers.derive_toolpath(bgcode.id)

        assert outcome.kinds == {DerivativeKind.TOOLPATH: "failed"}
        row = _rows(db_session, bgcode.id)[DerivativeKind.TOOLPATH]
        assert row.failure_reason == "toolpath_converter_unavailable"
        assert row.next_attempt_at is not None

    def test_a_toolpath_already_derived_is_left_alone(
        self, bgcode, make_derivative
    ) -> None:
        make_derivative(bgcode, DerivativeKind.TOOLPATH)

        assert producers.derive_toolpath(bgcode.id).kinds == {}


class TestDerivePlates:
    def test_stores_each_plate_of_a_slicer_project(
        self, db_session: Session, stored
    ) -> None:
        artifact = stored(
            "rack.3mf", build_multi_plate_project(), file_type=FileType.THREE_MF
        )

        outcome = producers.derive_plates(artifact.id)

        assert outcome.kinds == {DerivativeKind.PLATES: "ready"}
        assert [
            (plate.number, plate.name, plate.image_member, plate.min_x, plate.max_x)
            for plate in _plates(db_session, artifact.id)
        ] == [
            (1, "Main parts", "Metadata/plate_1.png", 0.0, 256.0),
            (2, "Wall mount", "Metadata/plate_2.png", 307.2, 563.2),
        ]

    def test_skips_a_3mf_that_is_not_a_slicer_project(
        self, db_session: Session, stored
    ) -> None:
        artifact = stored(
            "part.3mf",
            build_3d_builder_component_project(),
            file_type=FileType.THREE_MF,
        )

        outcome = producers.derive_plates(artifact.id)

        assert outcome.kinds == {
            DerivativeKind.PLATES: DerivativeState.SKIPPED,
            DerivativeKind.PROJECT_PROFILE: DerivativeState.SKIPPED,
        }
        assert _plates(db_session, artifact.id) == []

    def test_replaces_the_plates_of_an_earlier_derivation(
        self, db_session: Session, stored
    ) -> None:
        artifact = stored(
            "rack.3mf", build_multi_plate_project(), file_type=FileType.THREE_MF
        )
        producers.derive_plates(artifact.id)
        records.invalidate(
            db_session, db_session.get(File, artifact.id), [DerivativeKind.PLATES]
        )
        db_session.commit()

        producers.derive_plates(artifact.id)

        assert [plate.number for plate in _plates(db_session, artifact.id)] == [1, 2]

    def test_stores_plates_it_cannot_place_without_a_region(
        self, db_session: Session, stored
    ) -> None:
        artifact = stored(
            "rack.3mf",
            build_multi_plate_project(placements=((128.0, 128.0), (128.0, 128.0))),
            file_type=FileType.THREE_MF,
        )

        outcome = producers.derive_plates(artifact.id)

        assert outcome.kinds == {DerivativeKind.PLATES: "ready"}
        assert [
            (plate.number, plate.image_member, plate.min_x, plate.max_y)
            for plate in _plates(db_session, artifact.id)
        ] == [
            (1, "Metadata/plate_1.png", None, None),
            (2, "Metadata/plate_2.png", None, None),
        ]

    def test_an_unreadable_layout_is_terminal(
        self, db_session: Session, stored
    ) -> None:
        artifact = stored(
            "rack.3mf",
            build_multi_plate_project(model_settings="<config><plate>"),
            file_type=FileType.THREE_MF,
        )

        outcome = producers.derive_plates(artifact.id)

        assert outcome.kinds == {DerivativeKind.PLATES: "failed"}
        row = _rows(db_session, artifact.id)[DerivativeKind.PLATES]
        assert (row.failure_reason, row.next_attempt_at) == (
            "plate_layout_malformed",
            None,
        )

    def test_a_vanished_source_is_transient(
        self, db_session: Session, stored, remove_blob_key
    ) -> None:
        artifact = stored(
            "rack.3mf", build_multi_plate_project(), file_type=FileType.THREE_MF
        )
        remove_blob_key(artifact.path)

        outcome = producers.derive_plates(artifact.id)

        assert outcome.kinds == {DerivativeKind.PLATES: "failed"}
        row = _rows(db_session, artifact.id)[DerivativeKind.PLATES]
        assert row.next_attempt_at is not None

    def test_a_trashed_artifact_is_not_derived(self, stored) -> None:
        from app.core.time import utcnow

        artifact = stored(
            "gone.3mf",
            build_multi_plate_project(),
            file_type=FileType.THREE_MF,
            deleted_at=utcnow(),
        )

        assert producers.derive_plates(artifact.id).kinds == {}

    def test_tells_the_models_viewers_the_plates_are_ready(
        self, stored, announced
    ) -> None:
        artifact = stored(
            "rack.3mf", build_multi_plate_project(), file_type=FileType.THREE_MF
        )

        producers.derive_plates(artifact.id)

        assert [(notice["kind"], notice["state"]) for notice in announced] == [
            ("plates", "ready")
        ]


class TestMissingProjectMetadata:
    @pytest.fixture
    def plain(self, stored):
        return stored(
            "part.3mf",
            build_3d_builder_component_project(),
            file_type=FileType.THREE_MF,
        )

    @pytest.mark.parametrize(
        ("first", "second"),
        [
            (producers.derive_plates, producers.derive_project_profile),
            (producers.derive_project_profile, producers.derive_plates),
        ],
    )
    def test_skips_absent_project_metadata_in_either_order(
        self, plain, db_session, first, second
    ):
        first(plain.id)
        assert second(plain.id).kinds == {}
        rows = _rows(db_session, plain.id)
        for kind, reason in (
            (DerivativeKind.PLATES, "no_plate_layout"),
            (DerivativeKind.PROJECT_PROFILE, "no_project_settings"),
        ):
            row = rows[kind]
            assert row.recipe_version == kinds.recipes_for(plain)[kind]
            assert (row.state, row.attempts, row.failure_reason) == (
                DerivativeState.SKIPPED,
                1,
                reason,
            )
            assert row.attempt_token is None

    def test_announces_both_missing_project_outputs(self, plain, announced):
        producers.derive_project_profile(plain.id)
        assert sorted((event["kind"], event["state"]) for event in announced) == [
            ("plates", "skipped"),
            ("project_profile", "skipped"),
        ]

    def test_leaves_a_claimed_sibling_alone(self, plain, db_session, make_job):
        make_job(kind=JobKind.DERIVATIVES_PLATES, subject=kinds.subject_key(plain.id))

        producers.derive_project_profile(plain.id)

        assert set(_rows(db_session, plain.id)) == {DerivativeKind.PROJECT_PROFILE}

    @pytest.mark.parametrize("state", list(DerivativeState))
    def test_respects_prior_derivative_state(
        self, plain, db_session, make_derivative, state
    ):
        row = make_derivative(plain, DerivativeKind.PROJECT_PROFILE, state=state)
        before = (
            row.id,
            row.state,
            row.attempt_token,
            row.attempts,
            row.failure_reason,
        )

        producers.derive_plates(plain.id)

        after = _rows(db_session, plain.id)[DerivativeKind.PROJECT_PROFILE]
        assert (
            after.id,
            after.state,
            after.attempt_token,
            after.attempts,
            after.failure_reason,
        ) == before

    @pytest.mark.parametrize(
        ("member", "producer", "other"),
        [
            (
                "model_settings.config",
                producers.derive_project_profile,
                DerivativeKind.PLATES,
            ),
            (
                "project_settings.config",
                producers.derive_plates,
                DerivativeKind.PROJECT_PROFILE,
            ),
        ],
    )
    def test_examines_partial_projects_independently(
        self, stored, db_session, member, producer, other
    ):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr(f"Metadata/{member}", "invalid")
        artifact = stored("partial.3mf", data.getvalue(), file_type=FileType.THREE_MF)

        producer(artifact.id)

        assert other not in _rows(db_session, artifact.id)

    def test_preserves_profile_errors_for_ambiguous_names(self, stored, db_session):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("3D/Part.model", "a")
            archive.writestr("3D/part.model", "b")
        artifact = stored("ambiguous.3mf", data.getvalue(), file_type=FileType.THREE_MF)

        producers.derive_plates(artifact.id)
        producers.derive_project_profile(artifact.id)

        row = _rows(db_session, artifact.id)[DerivativeKind.PROJECT_PROFILE]
        assert row.state == DerivativeState.FAILED
        assert row.failure_reason == "project_profile_malformed"

    @pytest.mark.parametrize("clock_skew", [0, -30])
    def test_respects_concurrent_regeneration(
        self,
        plain,
        db_session,
        make_derivative_group_regeneration,
        monkeypatch,
        clock_skew,
    ):
        from app.modules.media import three_mf_profile

        inspect_profile = three_mf_profile.inspect_profile

        def regenerate(path):
            result = inspect_profile(path)
            make_derivative_group_regeneration(
                JobKind.DERIVATIVES_PLATES,
                DerivativeKind.PLATES,
                requested_at=utcnow() + timedelta(seconds=clock_skew),
            )
            return result

        monkeypatch.setattr(three_mf_profile, "inspect_profile", regenerate)

        producers.derive_project_profile(plain.id)

        assert set(_rows(db_session, plain.id)) == {DerivativeKind.PROJECT_PROFILE}

    def test_lets_the_plate_producer_retire_stale_layout_facts(self, plain, db_session):
        db_session.add(FilePlate(file_id=plain.id, number=1, object_count=1))
        db_session.commit()

        producers.derive_project_profile(plain.id)

        assert DerivativeKind.PLATES not in _rows(db_session, plain.id)
        assert len(_plates(db_session, plain.id)) == 1
        producers.derive_plates(plain.id)
        assert _plates(db_session, plain.id) == []

    def test_respects_a_disabled_peer_at_publication(
        self, plain, db_session, monkeypatch
    ):
        from app.modules.media import three_mf_profile

        inspect_profile = three_mf_profile.inspect_profile

        def disable(path):
            result = inspect_profile(path)
            policy.update(db_session, {policy.SettingName.MESH: False})
            return result

        monkeypatch.setattr(three_mf_profile, "inspect_profile", disable)

        producers.derive_project_profile(plain.id)

        assert set(_rows(db_session, plain.id)) == {DerivativeKind.PROJECT_PROFILE}
        policy.update(db_session, {policy.SettingName.MESH: True})
        assert producers.derive_plates(plain.id).kinds == {
            DerivativeKind.PLATES: DerivativeState.SKIPPED
        }

    def test_rolls_back_both_negative_results(
        self, plain, db_session, monkeypatch, announced
    ):
        from app.modules.derivatives import project_metadata

        publish = project_metadata.mark_absent

        def abort(*args, **kwargs):
            publish(*args, **kwargs)
            raise RuntimeError("abort_publication")

        monkeypatch.setattr(project_metadata, "mark_absent", abort)
        with pytest.raises(RuntimeError, match="abort_publication"):
            producers.derive_project_profile(plain.id)

        rows = _rows(db_session, plain.id)
        assert set(rows) == {DerivativeKind.PROJECT_PROFILE}
        assert rows[DerivativeKind.PROJECT_PROFILE].state == DerivativeState.RUNNING
        assert announced == []


class TestOutcome:
    def test_reports_its_kinds_in_a_stable_order(self) -> None:
        outcome = producers.Outcome(
            {DerivativeKind.THUMBNAIL: "ready", DerivativeKind.METADATA: "failed"}
        )

        assert list(outcome.as_result()["derivatives"]) == [
            DerivativeKind.METADATA,
            DerivativeKind.THUMBNAIL,
        ]


class TestLivePolicy:
    def test_cover_settlement_does_not_nudge_disabled_previews(
        self, db_session, stored, work_engine
    ) -> None:
        from app.modules.derivatives import policy
        from app.modules.work.contracts import PassSubmission
        from app.modules.work.reconciler import run_pass

        policy.update(db_session, {policy.SettingName.PREVIEWS: False})
        artifact = stored("cover-only.stl", content.binary_stl())
        work_engine.reset()
        run_pass(JobKind.DERIVATIVES_MESH)
        work_engine.drain()

        assert (
            _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL].state
            is DerivativeState.READY
        )
        assert not any(
            isinstance(execution.submission, PassSubmission)
            and execution.submission.source is JobKind.DERIVATIVES_PREVIEWS
            for execution in work_engine.executions.values()
        )

    def test_reenabled_previews_find_the_existing_cover(
        self, db_session, stored, work_engine
    ) -> None:
        from app.modules.derivatives import policy

        policy.update(db_session, {policy.SettingName.PREVIEWS: False})
        artifact = stored("views-later.stl", content.binary_stl())
        producers.derive_mesh(artifact.id)
        work_engine.drain()
        assert DerivativeKind.PREVIEWS not in _rows(db_session, artifact.id)

        policy.update(db_session, {policy.SettingName.PREVIEWS: True})
        work_engine.drain()

        preview = _rows(db_session, artifact.id)[DerivativeKind.PREVIEWS]
        assert preview.state is DerivativeState.READY

    def test_reenable_processes_missing_outputs_through_the_source(
        self, db_session, stored, work_engine
    ):
        from app.db.models import JobKind
        from app.modules.derivatives import policy
        from app.modules.work.submission import nudge

        policy.update(db_session, {policy.SettingName.MESH: False})
        artifact = stored("resume.stl", content.binary_stl())
        nudge(JobKind.DERIVATIVES_MESH)
        work_engine.drain()
        assert _rows(db_session, artifact.id) == {}
        policy.update(db_session, {policy.SettingName.MESH: True})
        work_engine.drain()
        assert {row.state for row in _rows(db_session, artifact.id).values()} == {
            DerivativeState.READY
        }

    @pytest.mark.parametrize("disabled", ["gcode", "toolpath"])
    @pytest.mark.bgcode
    def test_binary_groups_produce_independently(
        self, db_session, stored, work_engine, disabled, bgcode_binary
    ):
        from app.db.models import JobKind
        from app.modules.derivatives import policy
        from app.modules.work.submission import nudge

        _overlay["bgcode_executable"] = str(bgcode_binary)
        name = (
            policy.SettingName.GCODE
            if disabled == "gcode"
            else policy.SettingName.TOOLPATH
        )
        policy.update(db_session, {name: False})
        artifact = stored(
            "independent.bgcode",
            (FIXTURES_DIR / "bgcode/prusaslicer.bgcode").read_bytes(),
        )
        for definition in [JobKind.DERIVATIVES_GCODE, JobKind.DERIVATIVES_TOOLPATH]:
            nudge(definition)
        work_engine.drain()
        rows = _rows(db_session, artifact.id)
        if disabled == "gcode":
            assert set(rows) == {DerivativeKind.TOOLPATH}
            assert rows[DerivativeKind.TOOLPATH].state is DerivativeState.READY
        else:
            assert set(rows) == {DerivativeKind.METADATA, DerivativeKind.THUMBNAIL}
            assert rows[DerivativeKind.METADATA].state is DerivativeState.READY


class TestPublishedOutputs:
    def test_disabling_preserves_published_outputs(self, db_session, stored):
        from app.modules.derivatives import policy

        artifact = stored("retained.stl", content.binary_stl())
        producers.derive_mesh(artifact.id)
        db_session.refresh(artifact)
        key = artifact.thumbnail_path
        assert key is not None
        before = get_backend().read_bytes(key)
        metadata = db_session.exec(
            select(Metadata).where(Metadata.file_id == artifact.id)
        ).one()
        policy.update(db_session, {policy.SettingName.MESH: False})
        assert get_backend().read_bytes(key) == before
        db_session.refresh(metadata)
        assert metadata.triangle_count == 12


class TestMeshCancellation:
    @pytest.mark.parametrize("retry", [False, True], ids=["cancel", "immediate-retry"])
    def test_withdrawal_stops_in_flight_native_work(
        self,
        db_session,
        stored,
        make_job,
        make_user,
        work_engine,
        tmp_path,
        monkeypatch,
        retry,
    ):
        original = content.binary_stl()
        artifact = stored("waiting.stl", original)
        owner = make_user()
        job = make_job(
            kind=JobKind.DERIVATIVES_MESH,
            subject=f"file/{artifact.id}",
            owner=owner,
        )
        pids = tmp_path / "pids"
        ready = tmp_path / "temporary"
        withdrawn = runner._withdrawn
        acted = False
        cancelled_at = None

        def cancel_when_started(*args):
            nonlocal acted, cancelled_at
            if ready.exists() and not acted:
                acted = True
                cancelled_at = time.monotonic()
                service.cancel(job.id, actor=owner)
                if retry:
                    service.retry(job.id, actor=owner)
            return withdrawn(*args)

        with monkeypatch.context() as patch:
            _overlay.update({"mesh_worker_timeout_seconds": 15})
            patch.setattr(runner, "_withdrawn", cancel_when_started)
            patch.setattr(
                mesh_isolation,
                "worker_command",
                lambda _module, _args, budget: command(
                    "tests.fakes.mesh_bootstrap_probe",
                    ["tree_wait", str(pids), str(ready)],
                    budget,
                ),
            )
            submit(job.id)
            work_engine.run_one()
            finished = time.monotonic()

        status = jobs.get(job.id)
        assert status is not None
        assert status.state is (JobState.QUEUED if retry else JobState.CANCELLED)
        assert acted
        assert cancelled_at is not None
        assert finished - cancelled_at <= 2
        for pid in json.loads(pids.read_text()):
            assert not Path(f"/proc/{pid}").exists()
        assert not Path(ready.read_text()).exists()
        assert CapacityManager(get_session_factory()).transient_claims() == {}
        db_session.expire_all()
        rows = db_session.exec(
            select(ArtifactDerivative).where(ArtifactDerivative.file_id == artifact.id)
        ).all()
        if retry:
            assert rows == []
        else:
            assert {row.kind: row.state for row in rows} == {
                DerivativeKind.METADATA: DerivativeState.CANCELLED,
                DerivativeKind.THUMBNAIL: DerivativeState.CANCELLED,
            }
        assert get_backend().read_bytes(artifact.path) == original

        _overlay.update({"mesh_worker_timeout_seconds": 300})
        healthy = stored("following.stl", content.binary_stl())
        assert (
            producers.derive_mesh(healthy.id).kinds[DerivativeKind.METADATA]
            is DerivativeState.READY
        )


class TestBegin:
    def test_mesh_claims_share_one_snapshot(self, stored):
        from tests._statements import StatementLog

        artifact = stored("mesh.stl", content.binary_stl())
        with StatementLog().recording() as sql:
            _, attempts = producers.runs.begin(artifact.id, JobKind.DERIVATIVES_MESH)

        assert set(attempts) == {DerivativeKind.METADATA, DerivativeKind.THUMBNAIL}
        assert len({attempt.token for attempt in attempts.values()}) == len(attempts)
        for table in ("artifact_derivatives", "derivative_regenerations"):
            assert sum(f"FROM {table}" in s.sql for s in sql.statements) == 1

    def test_mesh_claim_preserves_an_already_published_output(self, db_session, stored):
        artifact = stored("mesh.stl", content.binary_stl())
        kind = DerivativeKind.METADATA
        recipe = kinds.recipes_for(artifact)[kind]
        row = records.begin(db_session, artifact, kind, recipe, now=utcnow())
        records.mark_ready(
            db_session, records.attempt(db_session, artifact, row), now=utcnow()
        )
        db_session.commit()

        _, attempts = producers.runs.begin(artifact.id, JobKind.DERIVATIVES_MESH)

        assert set(attempts) == {DerivativeKind.THUMBNAIL}
        db_session.refresh(row)
        assert (row.state, row.attempts) == (DerivativeState.READY, 1)

    def test_commits_what_the_caller_adds_with_the_claims(self, db_session, stored):
        artifact = stored("claimed.gcode", content.gcode())

        def rename(session, file, _attempts, _config):
            file.revision_notes = "claimed"
            session.add(file)

        producers.runs.begin(artifact.id, JobKind.DERIVATIVES_GCODE, claimed=rename)

        db_session.refresh(artifact)
        assert artifact.revision_notes == "claimed"

    def test_a_caller_that_fails_leaves_nothing_claimed(self, db_session, stored):
        from app.db.models import ArtifactDerivative

        artifact = stored("refused.gcode", content.gcode())

        def refuse(_session, _file, _attempts, _config):
            raise RuntimeError("continuation unavailable")

        with pytest.raises(RuntimeError, match="continuation unavailable"):
            producers.runs.begin(artifact.id, JobKind.DERIVATIVES_GCODE, claimed=refuse)

        assert db_session.exec(select(ArtifactDerivative)).all() == []

    def test_a_claim_with_its_artifact_is_one_transaction(self, stored, transactions):
        artifact = stored("once.gcode", content.gcode())

        def rename(session, file, _attempts, _config):
            file.revision_notes = "claimed"
            session.add(file)

        transactions.clear()

        begun = producers.runs.begin(
            artifact.id, JobKind.DERIVATIVES_GCODE, claimed=rename
        )

        assert begun is not None
        file, _attempts = begun
        assert (file.revision_notes, file.original_filename, len(transactions)) == (
            "claimed",
            "once.gcode",
            1,
        )

    def test_an_artifact_that_is_gone_claims_nothing(self, db_session):
        called: list[int | None] = []

        begun = producers.runs.begin(
            404,
            JobKind.DERIVATIVES_GCODE,
            claimed=lambda _session, file, _attempts, _config: called.append(file.id),
        )

        assert (begun, called) == (None, [])


class TestAttemptPublication:
    def test_cancelled_thumbnail_keeps_unpublished_bytes_receipted(
        self, db_session, stored
    ):
        from app.core.time import utcnow
        from app.db.models import OwnedStorageObject, StorageObjectState
        from app.modules.derivatives import records
        from app.modules.derivatives.kinds import group

        artifact = stored("cancel.gcode", content.gcode())
        file, attempts = producers.runs.begin(artifact.id, JobKind.DERIVATIVES_GCODE)
        records.cancel(
            db_session,
            artifact,
            group(JobKind.DERIVATIVES_GCODE).recipes_for(artifact.file_type),
            now=utcnow(),
        )
        db_session.commit()

        with pytest.raises(records.AttemptSuperseded):
            producers.covers.publish_thumbnail(
                file,
                content.png(),
                attempt=attempts[DerivativeKind.THUMBNAIL],
                normalize=False,
                strategy="embedded",
                complete=True,
            )

        db_session.expire_all()
        assert db_session.get(File, artifact.id).thumbnail_path is None
        assert db_session.get(Model, artifact.model_id).thumbnail_path is None
        receipt = db_session.exec(
            select(OwnedStorageObject).where(
                OwnedStorageObject.object_kind == "thumbnail"
            )
        ).one()
        assert receipt.state is StorageObjectState.PENDING
        assert get_backend().exists(receipt.key)
        assert receipt.token is not None
        assert (
            _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL].state
            is DerivativeState.CANCELLED
        )

    def test_cancelled_metadata_does_not_publish_slicer_facts(
        self, db_session, stored, monkeypatch
    ):
        from contextlib import contextmanager

        from app.core.time import utcnow
        from app.modules.derivatives import records
        from app.modules.derivatives.kinds import group

        artifact = stored("cancel.gcode", content.gcode())
        backend = get_backend()
        original = backend.local_path

        @contextmanager
        def cancelled_read(key):
            with original(key) as path:
                yield path
            records.cancel(
                db_session,
                artifact,
                group(JobKind.DERIVATIVES_GCODE).recipes_for(artifact.file_type),
                now=utcnow(),
            )
            db_session.commit()

        monkeypatch.setattr(backend, "local_path", cancelled_read)

        assert producers.derive_gcode(artifact.id).kinds == {}

        db_session.expire_all()
        assert (
            db_session.exec(
                select(Metadata).where(Metadata.file_id == artifact.id)
            ).first()
            is None
        )
        assert (
            _rows(db_session, artifact.id)[DerivativeKind.METADATA].state
            is DerivativeState.CANCELLED
        )

    def test_cancelled_mesh_metadata_preserves_published_volume(
        self,
        db_session,
        stored,
        make_metadata,
        make_derivative,
        monkeypatch,
        stale_mesh_measurement_reply,
        emit_mesh_outputs,
    ):
        from app.core.time import utcnow
        from app.modules.derivatives import records
        from app.modules.derivatives.kinds import group

        artifact = stored("cancelled-volume.stl", content.binary_stl())
        published = VolumeMeasured(6e-9)
        metadata = make_metadata(artifact, volume=published)
        make_derivative(artifact, DerivativeKind.METADATA, recipe_version=8)
        make_derivative(artifact, DerivativeKind.THUMBNAIL)

        def cancelled_measurement(request, *, on_output):
            records.cancel(
                db_session,
                artifact,
                group(JobKind.DERIVATIVES_MESH).recipes_for(artifact.file_type),
                now=utcnow(),
            )
            db_session.commit()
            return emit_mesh_outputs(request, stale_mesh_measurement_reply, on_output)

        monkeypatch.setattr(mesh_isolation, "generate", cancelled_measurement)

        outcome = producers.derive_mesh(artifact.id)

        db_session.refresh(metadata)
        assert outcome.kinds == {}
        assert read_volume(metadata) == published
        assert (
            _rows(db_session, artifact.id)[DerivativeKind.METADATA].state
            is DerivativeState.CANCELLED
        )

    @pytest.mark.parametrize(
        "replacement",
        [
            VolumeMeasured(1e-9),
            VolumeUnavailable(VolumeUnavailableCause.NOT_WATERTIGHT),
        ],
        ids=["small-measured-volume", "unavailable-volume"],
    )
    def test_superseded_mesh_metadata_preserves_replacement_volume(
        self,
        db_session,
        stored,
        make_metadata,
        make_derivative,
        monkeypatch,
        stale_mesh_measurement_reply,
        emit_mesh_outputs,
        replacement,
    ):
        from app.core.time import utcnow
        from app.modules.derivatives import records
        from app.modules.derivatives.kinds import group

        artifact = stored("superseded-volume.stl", content.binary_stl())
        metadata = make_metadata(artifact, volume=VolumeMeasured(500.0))
        make_derivative(artifact, DerivativeKind.METADATA, recipe_version=8)
        make_derivative(artifact, DerivativeKind.THUMBNAIL)

        def superseded_measurement(request, *, on_output):
            records.cancel(
                db_session,
                artifact,
                group(JobKind.DERIVATIVES_MESH).recipes_for(artifact.file_type),
                now=utcnow(),
            )
            db_session.commit()
            fresh = records.begin(
                db_session,
                artifact,
                DerivativeKind.METADATA,
                kinds.recipes_for(artifact)[DerivativeKind.METADATA],
                now=utcnow(),
            )
            attempt = records.attempt(db_session, artifact, fresh)
            records.mark_ready(db_session, attempt, now=utcnow())
            apply_volume(metadata, replacement)
            db_session.add(metadata)
            db_session.commit()
            return emit_mesh_outputs(request, stale_mesh_measurement_reply, on_output)

        monkeypatch.setattr(mesh_isolation, "generate", superseded_measurement)

        outcome = producers.derive_mesh(artifact.id)

        db_session.refresh(metadata)
        assert outcome.kinds == {}
        assert read_volume(metadata) == replacement
        assert (
            _rows(db_session, artifact.id)[DerivativeKind.METADATA].state
            is DerivativeState.READY
        )

    def test_replaced_mesh_source_preserves_published_volume(
        self,
        db_session,
        stored,
        make_metadata,
        make_derivative,
        monkeypatch,
        stale_mesh_measurement_reply,
        emit_mesh_outputs,
    ):
        artifact = stored("replaced-source.stl", content.binary_stl())
        published = VolumeMeasured(6e-9)
        metadata = make_metadata(artifact, volume=published)
        make_derivative(artifact, DerivativeKind.METADATA, recipe_version=8)
        make_derivative(artifact, DerivativeKind.THUMBNAIL)

        def replaced_measurement(request, *, on_output):
            artifact.sha256 = "f" * 64
            db_session.add(artifact)
            db_session.commit()
            return emit_mesh_outputs(request, stale_mesh_measurement_reply, on_output)

        monkeypatch.setattr(mesh_isolation, "generate", replaced_measurement)

        outcome = producers.derive_mesh(artifact.id)

        db_session.refresh(metadata)
        assert outcome.kinds == {}
        assert read_volume(metadata) == published

    def test_cancelled_toolpath_retains_only_pending_ownership(
        self, db_session, stored, monkeypatch, tmp_path
    ):
        from app.core.time import utcnow
        from app.db.models import OwnedStorageObject, StorageObjectState
        from app.modules.derivatives import records
        from app.modules.derivatives.kinds import group

        artifact = stored("cancel.bgcode", b"GCDE")

        def converted(_file, directory):
            output = directory / "output.gcode"
            output.write_bytes(content.gcode())
            records.cancel(
                db_session,
                artifact,
                group(JobKind.DERIVATIVES_TOOLPATH).recipes_for(artifact.file_type),
                now=utcnow(),
            )
            db_session.commit()
            return output

        monkeypatch.setattr(toolpath, "convert", converted)

        assert producers.derive_toolpath(artifact.id).kinds == {}

        db_session.expire_all()
        row = _rows(db_session, artifact.id)[DerivativeKind.TOOLPATH]
        assert (row.state, row.storage_key) == (DerivativeState.CANCELLED, None)
        receipt = db_session.exec(
            select(OwnedStorageObject).where(
                OwnedStorageObject.object_kind == "toolpath"
            )
        ).one()
        assert receipt.state is StorageObjectState.PENDING
        assert get_backend().exists(receipt.key)

    def test_announces_committed_metadata_when_thumbnail_is_superseded(
        self, db_session, stored, monkeypatch, announced
    ):
        from app.core.time import utcnow
        from app.modules.derivatives import records
        from app.modules.derivatives.kinds import group

        artifact = stored(
            "spatula.gcode",
            (FIXTURES_DIR / "real_prusa_mk4_spatula.gcode").read_bytes(),
        )
        backend = get_backend()
        create = backend.create_bytes

        def cancel_after_bytes(data, key):
            receipt = create(data, key)
            records.cancel(
                db_session,
                artifact,
                group(JobKind.DERIVATIVES_GCODE).recipes_for(artifact.file_type),
                now=utcnow(),
            )
            db_session.commit()
            return receipt

        monkeypatch.setattr(backend, "create_bytes", cancel_after_bytes)

        outcome = producers.derive_gcode(artifact.id)

        assert outcome.kinds == {DerivativeKind.METADATA: DerivativeState.READY}
        assert len(announced) == 1
        assert announced[0]["kind"] == "metadata"
        assert announced[0]["state"] == "ready"


class TestDeriveViewerStl:
    def test_publishes_converted_stl_without_a_parent_whole_file_buffer(
        self, db_session, stored, monkeypatch
    ):
        import hashlib
        import struct

        from app.core.time import utcnow
        from app.db.models import OwnedStorageObject

        original = b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"
        artifact = stored("streamed.obj", original, viewer_requested_at=utcnow())
        read_bytes = Path.read_bytes

        def refuse_buffered_stl(path: Path) -> bytes:
            if path.suffix.lower() == ".stl":
                raise AssertionError("parent buffered the converted STL")
            return read_bytes(path)

        # The child performs real conversion. This guard applies only to the
        # parent, where the staged output must stay a bounded stream.
        monkeypatch.setattr(Path, "read_bytes", refuse_buffered_stl)

        outcome = producers.derive_viewer_stl(artifact.id)

        assert outcome.kinds == {DerivativeKind.VIEWER_STL: DerivativeState.READY}
        row = _rows(db_session, artifact.id)[DerivativeKind.VIEWER_STL]
        proof = db_session.exec(
            select(OwnedStorageObject).where(
                OwnedStorageObject.object_kind == "viewer_stl"
            )
        ).one()
        assert row.storage_key == proof.key
        size = 0
        digest = hashlib.sha256()
        header = bytearray()
        for chunk in get_backend().stream_chunks(proof.key, chunk_size=64):
            size += len(chunk)
            digest.update(chunk)
            header.extend(chunk[: max(0, 84 - len(header))])
        assert size == 134
        assert proof.size_bytes == size
        assert proof.sha256 == digest.hexdigest()
        assert json.loads(row.output_json)["size"] == size
        assert struct.unpack_from("<I", header, 80)[0] == 1
        assert get_backend().read_bytes(artifact.path) == original
        assert artifact.sha256 == hashlib.sha256(original).hexdigest()

    def test_short_storage_copy_cannot_become_ready(
        self, db_session, stored, monkeypatch
    ):
        from app.core.time import utcnow
        from app.db.models import OwnedStorageObject, StorageObjectState

        artifact = stored(
            "short-copy.obj",
            b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n",
            viewer_requested_at=utcnow(),
        )
        backend = get_backend()
        create_stream = backend.create_stream

        def copy_only_the_remaining_bytes(source, key):
            assert len(source.read(1)) == 1
            return create_stream(source, key)

        monkeypatch.setattr(backend, "create_stream", copy_only_the_remaining_bytes)

        outcome = producers.derive_viewer_stl(artifact.id)

        assert outcome.kinds == {DerivativeKind.VIEWER_STL: DerivativeState.FAILED}
        row = _rows(db_session, artifact.id)[DerivativeKind.VIEWER_STL]
        assert row.storage_key is None
        assert row.failure_reason == ThumbnailFailureReason.STORAGE.value
        assert row.next_attempt_at is not None
        proof = db_session.exec(
            select(OwnedStorageObject).where(
                OwnedStorageObject.object_kind == "viewer_stl"
            )
        ).one()
        assert proof.state is StorageObjectState.PENDING
        assert proof.size_bytes == 133
        assert len(backend.read_bytes(proof.key)) == 133

    def test_changed_output_during_publication_keeps_only_pending_ownership(
        self, db_session, stored, monkeypatch
    ):
        from app.core.time import utcnow
        from app.db.models import OwnedStorageObject, StorageObjectState

        artifact = stored(
            "changed-output.obj",
            b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n",
            viewer_requested_at=utcnow(),
        )
        backend = get_backend()
        create_stream = backend.create_stream
        mutated = False

        def publish_then_mutate(source, key):
            nonlocal mutated
            receipt = create_stream(source, key)
            with Path(f"/proc/self/fd/{source.fileno()}").open("r+b") as output:
                output.seek(84)
                output.write(b"\xff")
            mutated = True
            return receipt

        monkeypatch.setattr(backend, "create_stream", publish_then_mutate)

        outcome = producers.derive_viewer_stl(artifact.id)

        assert mutated
        assert outcome.kinds == {DerivativeKind.VIEWER_STL: DerivativeState.FAILED}
        row = _rows(db_session, artifact.id)[DerivativeKind.VIEWER_STL]
        assert row.storage_key is None
        assert row.failure_reason == ThumbnailFailureReason.WORKER_FAILED.value
        proof = db_session.exec(
            select(OwnedStorageObject).where(
                OwnedStorageObject.object_kind == "viewer_stl"
            )
        ).one()
        assert proof.state is StorageObjectState.PENDING

    def test_stream_storage_failure_is_retryable(self, db_session, stored, monkeypatch):
        from app.core.time import utcnow
        from app.modules.derivatives import records
        from app.modules.derivatives.kinds import group

        original = b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"
        artifact = stored("retry.obj", original, viewer_requested_at=utcnow())
        backend = get_backend()
        create_stream = backend.create_stream

        def unavailable(_source, _key):
            raise OSError("temporary storage outage")

        monkeypatch.setattr(backend, "create_stream", unavailable)

        assert producers.derive_viewer_stl(artifact.id).kinds == {
            DerivativeKind.VIEWER_STL: DerivativeState.FAILED
        }
        row = _rows(db_session, artifact.id)[DerivativeKind.VIEWER_STL]
        assert row.storage_key is None
        assert row.failure_reason == ThumbnailFailureReason.STORAGE.value
        assert row.next_attempt_at is not None
        records.reset(
            db_session,
            artifact,
            group(JobKind.DERIVATIVES_VIEWER_STL).recipes_for(artifact.file_type),
        )
        db_session.commit()
        monkeypatch.setattr(backend, "create_stream", create_stream)

        assert producers.derive_viewer_stl(artifact.id).kinds == {
            DerivativeKind.VIEWER_STL: DerivativeState.READY
        }
        row = _rows(db_session, artifact.id)[DerivativeKind.VIEWER_STL]
        assert row.storage_key is not None
        assert row.failure_reason is None
        assert get_backend().read_bytes(artifact.path) == original

    def test_source_changed_during_publication_cannot_become_ready(
        self, db_session, stored, monkeypatch
    ):
        from app.core.time import utcnow
        from app.db.models import OwnedStorageObject, StorageObjectState

        original = b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"
        changed = b"v 0 0 0\nv 2 0 0\nv 0 1 0\nf 1 2 3\n"
        artifact = stored("changed-source.obj", original, viewer_requested_at=utcnow())
        backend = get_backend()
        create_stream = backend.create_stream
        mutated = False

        def publish_then_replace_source(source, key):
            nonlocal mutated
            receipt = create_stream(source, key)
            source_path = backend.direct_path(artifact.path)
            assert source_path is not None
            source_path.write_bytes(changed)
            mutated = True
            return receipt

        monkeypatch.setattr(backend, "create_stream", publish_then_replace_source)

        outcome = producers.derive_viewer_stl(artifact.id)

        assert mutated
        assert outcome.kinds == {DerivativeKind.VIEWER_STL: DerivativeState.FAILED}
        row = _rows(db_session, artifact.id)[DerivativeKind.VIEWER_STL]
        assert row.storage_key is None
        assert row.failure_reason == ThumbnailFailureReason.SOURCE_CHANGED.value
        proof = db_session.exec(
            select(OwnedStorageObject).where(
                OwnedStorageObject.object_kind == "viewer_stl"
            )
        ).one()
        assert proof.state is StorageObjectState.PENDING
        assert backend.read_bytes(artifact.path) == changed

    def test_reserves_expanded_output_before_native_conversion(
        self, db_session, stored
    ):
        from app.core.time import utcnow

        artifact = stored("compressed.3mf", three_mf(), viewer_requested_at=utcnow())
        assert artifact.size_bytes < 1024 * 1024
        _overlay.update({"mesh_prepared_max_mb": 128})

        outcome = producers.derive_viewer_stl(artifact.id)

        assert outcome.kinds == {DerivativeKind.VIEWER_STL: DerivativeState.FAILED}
        row = _rows(db_session, artifact.id)[DerivativeKind.VIEWER_STL]
        assert row.failure_reason == ThumbnailFailureReason.RESOURCE_LIMIT.value
        assert row.storage_key is None

    @pytest.mark.parametrize("retry", [False, True], ids=["cancel", "retoken"])
    def test_retired_execution_stops_stream_publication(
        self, db_session, stored, make_job, make_user, work_engine, monkeypatch, retry
    ):
        from app.core.cancellation import OperationCancelled, cancellation_scope
        from app.core.time import utcnow
        from app.db.models import Job, OwnedStorageObject, StorageObjectState
        from app.modules.work.contracts import JobExecution

        original = b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"
        artifact = stored("cancel-upload.obj", original, viewer_requested_at=utcnow())
        owner = make_user()
        job = make_job(
            kind=JobKind.DERIVATIVES_VIEWER_STL,
            subject=f"file/{artifact.id}",
            owner=owner,
            state=JobState.RUNNING,
            attempts=1,
        )
        execution = JobExecution(job.id, job.attempts, job.execution_epoch)
        backend = get_backend()
        create_stream = backend.create_stream
        stopped = False

        def withdraw_before_read(source, key):
            nonlocal stopped
            # Start the canonical execution probe at this controlled boundary:
            # the very first real backend read sees the committed withdrawal.
            with cancellation_scope(
                lambda: runner._withdrawn(
                    execution.job_id, execution.attempt, execution.execution_epoch
                )
            ):
                service.cancel(job.id, actor=owner)
                if retry:
                    service.retry(job.id, actor=owner)
                stopped = True
                return create_stream(source, key)

        monkeypatch.setattr(backend, "create_stream", withdraw_before_read)

        with pytest.raises(OperationCancelled):
            producers.derive_viewer_stl(artifact.id, execution=execution)

        assert stopped
        status = jobs.get(job.id)
        assert status is not None
        assert status.state is (JobState.QUEUED if retry else JobState.CANCELLED)
        if retry:
            db_session.expire_all()
            current_job = db_session.get(Job, job.id)
            assert current_job is not None
            assert current_job.execution_epoch != execution.execution_epoch
            assert _rows(db_session, artifact.id) == {}
        else:
            row = _rows(db_session, artifact.id)[DerivativeKind.VIEWER_STL]
            assert row.state is DerivativeState.CANCELLED
            assert row.storage_key is None
        proof = db_session.exec(
            select(OwnedStorageObject).where(
                OwnedStorageObject.object_kind == "viewer_stl"
            )
        ).one()
        assert proof.state is StorageObjectState.PENDING
        assert not backend.exists(proof.key)
        assert backend.read_bytes(artifact.path) == original
        assert CapacityManager(get_session_factory()).transient_claims() == {}

    def test_cancelled_conversion_retains_only_pending_ownership(
        self, db_session, stored, monkeypatch, viewer_conversion
    ):
        from app.core.time import utcnow
        from app.db.models import OwnedStorageObject, StorageObjectState
        from app.modules.derivatives import records
        from app.modules.derivatives.kinds import group

        artifact = stored(
            "cancel.obj",
            b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n",
            viewer_requested_at=utcnow(),
        )

        @contextmanager
        def converted(_path, *, file_type, expected_sha256, workspace):
            records.cancel(
                db_session,
                artifact,
                group(JobKind.DERIVATIVES_VIEWER_STL).recipes_for(artifact.file_type),
                now=utcnow(),
            )
            db_session.commit()
            with viewer_conversion(content.binary_stl(), workspace) as output:
                yield output

        monkeypatch.setattr(
            producers.native_files.stl_isolation, "prepare_stl", converted
        )

        assert producers.derive_viewer_stl(artifact.id).kinds == {}

        row = _rows(db_session, artifact.id)[DerivativeKind.VIEWER_STL]
        assert (row.state, row.storage_key) == (DerivativeState.CANCELLED, None)
        proof = db_session.exec(
            select(OwnedStorageObject).where(
                OwnedStorageObject.object_kind == "viewer_stl"
            )
        ).one()
        assert proof.state is StorageObjectState.PENDING
        assert get_backend().read_bytes(proof.key) == content.binary_stl()

    def test_superseded_conversion_preserves_the_new_viewer_bytes(
        self, db_session, stored, monkeypatch, viewer_conversion
    ):
        from app.core.time import utcnow
        from app.db.models import OwnedStorageObject, StorageObjectState
        from app.modules.derivatives import records
        from app.modules.derivatives.kinds import group

        artifact = stored(
            "replace.obj",
            b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n",
            viewer_requested_at=utcnow(),
        )
        published_key = None
        fresh_bytes = b"new viewer generation"

        @contextmanager
        def converted(_path, *, file_type, expected_sha256, workspace):
            nonlocal published_key
            records.cancel(
                db_session,
                artifact,
                group(JobKind.DERIVATIVES_VIEWER_STL).recipes_for(artifact.file_type),
                now=utcnow(),
            )
            db_session.commit()
            records.reset(
                db_session,
                artifact,
                group(JobKind.DERIVATIVES_VIEWER_STL).recipes_for(artifact.file_type),
            )
            db_session.commit()
            with monkeypatch.context() as patch:
                patch.setattr(
                    producers.native_files.stl_isolation,
                    "prepare_stl",
                    lambda *_args, **kwargs: viewer_conversion(
                        fresh_bytes, kwargs["workspace"]
                    ),
                )
                from concurrent.futures import ThreadPoolExecutor
                from contextvars import copy_context

                # A replacement attempt runs in another executor, with independent
                # resource scopes and sessions, while this one still lives.
                with ThreadPoolExecutor(1) as executor:
                    replacement = executor.submit(
                        copy_context().run, producers.derive_viewer_stl, artifact.id
                    )
                    assert replacement.result(timeout=10).kinds == {
                        DerivativeKind.VIEWER_STL: DerivativeState.READY
                    }
            published_key = _rows(db_session, artifact.id)[
                DerivativeKind.VIEWER_STL
            ].storage_key
            db_session.rollback()
            with viewer_conversion(content.binary_stl(), workspace) as output:
                yield output

        monkeypatch.setattr(
            producers.native_files.stl_isolation, "prepare_stl", converted
        )

        assert producers.derive_viewer_stl(artifact.id).kinds == {}

        row = _rows(db_session, artifact.id)[DerivativeKind.VIEWER_STL]
        assert (row.state, row.storage_key) == (DerivativeState.READY, published_key)
        assert get_backend().read_bytes(published_key) == fresh_bytes
        pending = db_session.exec(
            select(OwnedStorageObject).where(
                OwnedStorageObject.object_kind == "viewer_stl",
                OwnedStorageObject.state == StorageObjectState.PENDING,
            )
        ).one()
        assert pending.key != published_key
        assert get_backend().read_bytes(pending.key) == content.binary_stl()

    def test_superseded_failure_preserves_the_new_ready_viewer(
        self, db_session, stored, monkeypatch, viewer_conversion
    ):
        from app.core.time import utcnow
        from app.modules.derivatives import records
        from app.modules.derivatives.kinds import group
        from app.modules.media.mesh_contracts import ThumbnailFailureReason

        artifact = stored(
            "failed.obj",
            b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n",
            viewer_requested_at=utcnow(),
        )
        fresh_bytes = b"new viewer generation"

        def failed(_path, *, file_type, expected_sha256, workspace):
            records.cancel(
                db_session,
                artifact,
                group(JobKind.DERIVATIVES_VIEWER_STL).recipes_for(artifact.file_type),
                now=utcnow(),
            )
            db_session.commit()
            records.reset(
                db_session,
                artifact,
                group(JobKind.DERIVATIVES_VIEWER_STL).recipes_for(artifact.file_type),
            )
            db_session.commit()
            with monkeypatch.context() as patch:
                patch.setattr(
                    producers.native_files.stl_isolation,
                    "prepare_stl",
                    lambda *_args, **kwargs: viewer_conversion(
                        fresh_bytes, kwargs["workspace"]
                    ),
                )
                from concurrent.futures import ThreadPoolExecutor
                from contextvars import copy_context

                # A replacement attempt runs in another executor, with independent
                # resource scopes and sessions, while this one still lives.
                with ThreadPoolExecutor(1) as executor:
                    replacement = executor.submit(
                        copy_context().run, producers.derive_viewer_stl, artifact.id
                    )
                    assert replacement.result(timeout=10).kinds == {
                        DerivativeKind.VIEWER_STL: DerivativeState.READY
                    }
            db_session.rollback()
            raise mesh_isolation.MeshWorkerError(ThumbnailFailureReason.RESOURCE_LIMIT)

        monkeypatch.setattr(producers.native_files.stl_isolation, "prepare_stl", failed)

        assert producers.derive_viewer_stl(artifact.id).kinds == {}

        row = _rows(db_session, artifact.id)[DerivativeKind.VIEWER_STL]
        assert row.state is DerivativeState.READY
        assert row.failure_reason is None
        assert get_backend().read_bytes(row.storage_key) == fresh_bytes


class TestSourcePreparationAdmission:
    @pytest.mark.parametrize("viewer", [False, True], ids=["mesh", "viewer"])
    def test_oversized_source_records_resource_limit_before_native_work(
        self, db_session, stored, monkeypatch, viewer
    ):
        from app.core.time import utcnow
        from app.modules.media import source_preparation
        from app.runtime.native_admission import Resources

        artifact = stored(
            "cube.obj" if viewer else "cube.stl",
            b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n" if viewer else content.binary_stl(),
            viewer_requested_at=utcnow(),
        )
        monkeypatch.setattr(source_preparation, "capacity", lambda: Resources(1, 1))

        def unexpected(*_args, **_kwargs):
            pytest.fail("oversized source reached native processing")

        monkeypatch.setattr(mesh_isolation, "generate", unexpected)
        monkeypatch.setattr(
            producers.native_files.stl_isolation, "prepare_stl", unexpected
        )
        if viewer:
            result = producers.derive_viewer_stl(artifact.id)
            kinds = {DerivativeKind.VIEWER_STL}
        else:
            result = producers.derive_mesh(artifact.id)
            kinds = {DerivativeKind.METADATA, DerivativeKind.THUMBNAIL}
        assert result.kinds == {kind: DerivativeState.FAILED for kind in kinds}
        rows = _rows(db_session, artifact.id)
        for kind in kinds:
            assert rows[kind].failure_reason == "resource_limit"
            assert rows[kind].next_attempt_at is None


@pytest.fixture
def staged_mesh_outputs():
    from app.modules.media.mesh_protocol import GeometryOutput, ThumbnailOutput

    geometry = GeometryOutput(
        geometry={
            "bbox_x_mm": 10.0,
            "bbox_y_mm": 20.0,
            "bbox_z_mm": 30.0,
            "triangle_count": 4,
            "volume_mm3": 1000.0,
        },
        outcome=GeometryReady(),
        volume=VolumeMeasured(1000.0),
        coverage=MeshCoverage(
            SourceScanState.COMPLETE, GeometryNotLoaded(), PreviewCoverage.NOT_PRODUCED
        ),
        duration_ms=5,
        peak_rss_bytes=None,
    )
    thumbnail = ThumbnailOutput(
        image=content.rendered_thumbnail(
            width=settings.model_thumbnail_width,
            height=round(settings.model_thumbnail_width * 3 / 4),
        ),
        strategy=ThumbnailStrategy.FULL,
        coverage=MeshCoverage(
            SourceScanState.COMPLETE, GeometryNotLoaded(), PreviewCoverage.COMPLETE
        ),
        failure_reason=None,
        duration_ms=10,
        peak_rss_bytes=None,
    )
    return geometry, thumbnail


class TestStagedMeshPublication:
    @pytest.mark.parametrize("file_type", ["stl", "obj", "3mf"])
    def test_retains_one_worker_per_source(
        self, db_session, stored, monkeypatch, file_type
    ):
        import trimesh

        from app.modules.media import native_process, thumbnail_handoff
        from app.runtime.compute import client
        from app.runtime.native_admission import Resources

        monkeypatch.setattr(thumbnail_handoff, "plan", lambda *args: None)
        payload = trimesh.creation.box().export(file_type=file_type)
        if isinstance(payload, str):
            payload = payload.encode()
        artifact = stored(f"mesh.{file_type}", payload)
        monkeypatch.setattr(client, "available", lambda **kwargs: True)
        monkeypatch.setattr(client, "warm_render", lambda: None)
        monkeypatch.setattr(
            native_process, "native_capacity", lambda: Resources(4, 2 * 1024**3)
        )

        executions = []
        supervise = mesh_isolation.supervise_result

        def observe(command, **kwargs):
            executions.append(command)
            return supervise(command, **kwargs)

        monkeypatch.setattr(mesh_isolation, "supervise_result", observe)

        outcome = producers.derive_mesh(artifact.id)

        assert len(executions) == 1
        assert "app.modules.media.mesh_worker" in executions[0]
        assert outcome.kinds == {
            DerivativeKind.METADATA: DerivativeState.READY,
            DerivativeKind.THUMBNAIL: DerivativeState.READY,
        }
        db_session.expire_all()
        assert get_backend().exists(
            _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL].storage_key
        )

    @pytest.mark.parametrize("file_type", ["stl", "obj", "3mf"])
    def test_keeps_basics_ahead_of_optional_analysis(
        self,
        db_session,
        stored,
        make_system_config,
        monkeypatch,
        staged_mesh_outputs,
        file_type,
    ):
        from app.modules.media import thumbnail_handoff
        from tests.factories.geometry import tetrahedron

        payload = tetrahedron().export(file_type=file_type)
        if isinstance(payload, str):
            payload = payload.encode()
        artifact = stored(f"fingerprint-order.{file_type}", payload)
        make_system_config(
            similarity_settings_json=json.dumps(
                {"enabled": True, "fingerprint_on_ingest": True}
            )
        )
        monkeypatch.setattr(extensions, "_derivatives", similarity_ingestion)
        monkeypatch.setattr(
            thumbnail_handoff,
            "plan",
            lambda *a: pytest.fail("optional analysis entered deferred thumbnail path"),
        )

        def worker(request, *, on_output):
            assert request.include_fingerprint
            for frame in staged_mesh_outputs:
                on_output(frame)
            db_session.expire_all()
            assert all(
                row.state is DerivativeState.READY
                for row in _rows(db_session, artifact.id).values()
            )
            raise mesh_isolation.MeshWorkerError(ThumbnailFailureReason.TIMEOUT)

        monkeypatch.setattr(mesh_isolation, "generate", worker)
        outcome = producers.derive_mesh(artifact.id)
        assert outcome.kinds[DerivativeKind.THUMBNAIL] is DerivativeState.READY
        assert get_backend().exists(
            _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL].storage_key
        )

    def test_records_host_admission_expiry(self, db_session, stored, monkeypatch):
        from app.modules.media import thumbnail_handoff
        from app.runtime.native_admission import Resources

        artifact = stored("host-timeout.3mf", three_mf())
        plan = thumbnail_handoff.HandoffPlan(
            640, 480, Resources(1, 100), Resources(4, 400)
        )
        monkeypatch.setattr(thumbnail_handoff, "plan", lambda *a: plan)

        @contextmanager
        def expire(*a, **k):
            raise TimeoutError("thumbnail_deadline")
            yield

        monkeypatch.setattr(thumbnail_handoff, "reserve", expire)
        monkeypatch.setattr(
            mesh_isolation,
            "generate",
            lambda *a, **k: pytest.fail("expired job parsed"),
        )
        outcome = producers.derive_mesh(artifact.id)
        assert outcome.kinds[DerivativeKind.THUMBNAIL] is DerivativeState.FAILED
        assert (
            _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL].failure_reason
            == "timeout"
        )

    def test_drops_result_before_host_release_on_supersession(
        self, stored, monkeypatch, staged_mesh_outputs
    ):
        import weakref

        from app.modules.derivatives import records
        from app.modules.media import thumbnail_handoff
        from app.runtime.native_admission import Resources

        artifact = stored("superseded-owner.3mf", three_mf())
        plan = thumbnail_handoff.HandoffPlan(
            640, 480, Resources(1, 100), Resources(4, 400)
        )
        monkeypatch.setattr(thumbnail_handoff, "plan", lambda *a: plan)
        references = []

        class Result:
            def __init__(self):
                self.image = bytes(1024 * 1024)

            @property
            def fingerprint_result(self):
                raise records.AttemptSuperseded()

        @contextmanager
        def host(*a, **k):
            try:
                yield object()
            finally:
                assert references and references[0]() is None

        monkeypatch.setattr(thumbnail_handoff.preparation_runtime, "reserve_host", host)

        def worker(request, *, on_output, handoff):
            for frame in staged_mesh_outputs:
                on_output(frame)
            result = Result()
            references.append(weakref.ref(result))
            return result

        monkeypatch.setattr(mesh_isolation, "generate", worker)
        outcome = producers.derive_mesh(artifact.id)
        assert outcome.kinds[DerivativeKind.THUMBNAIL] is DerivativeState.READY

    def test_publishes_the_renderer_frame(
        self, db_session, stored, monkeypatch, staged_mesh_outputs
    ):
        artifact = stored("framed.3mf", three_mf())
        geometry, thumbnail = staged_mesh_outputs

        def worker(_request, *, on_output):
            on_output(geometry)
            on_output(thumbnail)
            raise mesh_isolation.MeshWorkerError(ThumbnailFailureReason.TIMEOUT)

        monkeypatch.setattr(mesh_isolation, "generate", worker)

        outcome = producers.derive_mesh(artifact.id)

        assert outcome.kinds[DerivativeKind.THUMBNAIL] is DerivativeState.READY
        db_session.expire_all()
        row = _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL]
        assert get_backend().read_bytes(row.storage_key) == thumbnail.image

    @pytest.mark.parametrize(
        "later_failure",
        [
            ThumbnailFailureReason.TIMEOUT,
            ThumbnailFailureReason.RESOURCE_LIMIT,
            ThumbnailFailureReason.WORKER_FAILED,
        ],
    )
    def test_keeps_committed_basics_after_later_worker_failure(
        self,
        db_session,
        stored,
        announced,
        monkeypatch,
        staged_mesh_outputs,
        later_failure,
    ):
        from app.db.session import get_session_factory

        source = three_mf()
        artifact = stored("staged.3mf", source)
        observed = []

        def worker(_request, *, on_output):
            for frame in staged_mesh_outputs:
                on_output(frame)
                with get_session_factory().scoped_session() as reader:
                    rows = _rows(reader, artifact.id)
                    observed.append({kind: row.state for kind, row in rows.items()})
                    meta = reader.exec(
                        select(Metadata).where(Metadata.file_id == artifact.id)
                    ).one()
                    assert read_volume(meta) == VolumeMeasured(1000.0)
                assert len(announced) == len(observed)
            assert get_backend().exists(
                _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL].storage_key
            )
            raise mesh_isolation.MeshWorkerError(later_failure)

        monkeypatch.setattr(mesh_isolation, "generate", worker)
        outcome = producers.derive_mesh(artifact.id)

        assert observed[0][DerivativeKind.METADATA] is DerivativeState.READY
        assert observed[0][DerivativeKind.THUMBNAIL] is DerivativeState.RUNNING
        assert (
            observed[1]
            == outcome.kinds
            == {
                DerivativeKind.METADATA: DerivativeState.READY,
                DerivativeKind.THUMBNAIL: DerivativeState.READY,
            }
        )
        assert len(announced) == 2
        assert db_session.exec(select(GeometryFingerprint)).all() == []
        assert get_backend().read_bytes(artifact.path) == source

    def test_metadata_commit_contains_pending_fingerprint_intent(
        self,
        db_session,
        stored,
        make_system_config,
        monkeypatch,
        staged_mesh_outputs,
    ):
        from app.db.models import MeshFingerprintContinuation
        from app.db.session import get_session_factory
        from app.modules.media.fingerprints import ALGORITHM_VERSION

        artifact = stored("pending-fingerprint.3mf", three_mf())
        make_system_config(
            similarity_settings_json=json.dumps(
                {"enabled": True, "fingerprint_on_ingest": True}
            )
        )
        monkeypatch.setattr(extensions, "_derivatives", similarity_ingestion)

        def worker(request, *, on_output):
            assert request.include_fingerprint
            on_output(staged_mesh_outputs[0])
            with get_session_factory().scoped_session() as reader:
                pending = reader.exec(select(MeshFingerprintContinuation)).one()
                assert pending.file_id == artifact.id
                assert pending.source_sha256 == artifact.sha256
                assert pending.algorithm_version == ALGORITHM_VERSION
                assert pending.triangle_cap == request.triangle_cap
                assert (
                    _rows(reader, artifact.id)[DerivativeKind.METADATA].state
                    is DerivativeState.READY
                )
            raise mesh_isolation.MeshWorkerError(ThumbnailFailureReason.TIMEOUT)

        monkeypatch.setattr(mesh_isolation, "generate", worker)
        producers.derive_mesh(artifact.id)
        assert (
            _rows(db_session, artifact.id)[DerivativeKind.METADATA].state
            is DerivativeState.READY
        )
        assert (
            db_session.exec(select(MeshFingerprintContinuation)).one().file_id
            == artifact.id
        )
        assert db_session.exec(select(GeometryFingerprint)).all() == []

    def test_keeps_metadata_after_render_timeout(
        self,
        db_session,
        stored,
        announced,
        monkeypatch,
        staged_mesh_outputs,
    ):
        artifact = stored("render-timeout.3mf", three_mf())

        def worker(_request, *, on_output):
            on_output(staged_mesh_outputs[0])
            assert announced[0]["kind"] == "metadata"
            raise mesh_isolation.MeshWorkerError(ThumbnailFailureReason.TIMEOUT)

        monkeypatch.setattr(mesh_isolation, "generate", worker)
        outcome = producers.derive_mesh(artifact.id)

        rows = _rows(db_session, artifact.id)
        assert outcome.kinds == {
            DerivativeKind.METADATA: DerivativeState.READY,
            DerivativeKind.THUMBNAIL: DerivativeState.FAILED,
        }
        assert rows[DerivativeKind.METADATA].state is DerivativeState.READY
        assert rows[DerivativeKind.THUMBNAIL].failure_reason == "timeout"
        assert len([n for n in announced if n["kind"] == "metadata"]) == 1

    def test_aborts_publication_failure_without_retracting_metadata(
        self,
        db_session,
        stored,
        monkeypatch,
        staged_mesh_outputs,
    ):
        artifact = stored("storage-failure.3mf", three_mf())
        fault = RuntimeError("storage publication failed")
        reached_final = []

        def publication(*_args, **_kwargs):
            raise fault

        def worker(_request, *, on_output):
            on_output(staged_mesh_outputs[0])
            on_output(staged_mesh_outputs[1])
            reached_final.append(True)
            raise AssertionError("worker continued after publication failure")

        monkeypatch.setattr(producers.covers, "prepare_thumbnail", publication)
        monkeypatch.setattr(mesh_isolation, "generate", worker)
        with pytest.raises(RuntimeError) as error:
            producers.derive_mesh(artifact.id)

        assert error.value is fault
        assert reached_final == []
        assert (
            _rows(db_session, artifact.id)[DerivativeKind.METADATA].state
            is DerivativeState.READY
        )
        assert db_session.exec(select(GeometryFingerprint)).all() == []

    @pytest.mark.parametrize("withdrawal", ["cancel", "source"])
    def test_rejects_later_output_after_authority_changes(
        self,
        db_session,
        stored,
        announced,
        monkeypatch,
        staged_mesh_outputs,
        withdrawal,
    ):
        from app.core.time import utcnow
        from app.modules.derivatives import records
        from app.modules.derivatives.kinds import group

        artifact = stored("withdrawn.3mf", three_mf())
        accepted = []

        def worker(_request, *, on_output):
            on_output(staged_mesh_outputs[0])
            if withdrawal == "cancel":
                records.cancel(
                    db_session,
                    artifact,
                    group(JobKind.DERIVATIVES_MESH).recipes_for(artifact.file_type),
                    now=utcnow(),
                )
            else:
                db_session.refresh(artifact)
                artifact.sha256 = "b" * 64
                db_session.add(artifact)
            db_session.commit()
            on_output(staged_mesh_outputs[1])
            accepted.append(True)
            raise AssertionError("superseded native output accepted")

        monkeypatch.setattr(mesh_isolation, "generate", worker)
        outcome = producers.derive_mesh(artifact.id)

        assert accepted == []
        assert outcome.kinds == {DerivativeKind.METADATA: DerivativeState.READY}
        assert len(announced) == 1
        assert (
            _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL].state
            is not DerivativeState.READY
        )


class TestSharedMeshSource:
    @pytest.mark.parametrize(
        "failure",
        [None, "analysis", "preview"],
        ids=["both-ready", "analysis-fails", "preview-fails"],
    )
    def test_publishes_outputs_independently(
        self, db_session, stored, monkeypatch, staged_mesh_outputs, failure
    ):
        artifact = stored("independent.stl", content.binary_stl())
        observed = []

        def worker(request, *, on_output, **kwargs):
            assert request.include_thumbnail
            assert request.include_geometry
            observed.append(True)
            geometry, thumbnail = staged_mesh_outputs[:2]
            if failure != "analysis":
                on_output(geometry)
            if failure != "preview":
                on_output(thumbnail)
            if failure is not None:
                raise mesh_isolation.MeshWorkerError(ThumbnailFailureReason.TIMEOUT)
            return ThumbnailResult(
                image=thumbnail.image,
                geometry=geometry.geometry,
                strategy=ThumbnailStrategy.FULL,
                geometry_outcome=geometry.outcome,
                volume=geometry.volume,
                coverage=thumbnail.coverage,
                failure_reason=None,
                duration_ms=10,
                peak_rss_bytes=None,
            )

        monkeypatch.setattr(mesh_isolation, "generate", worker)

        result = producers.derive_mesh(artifact.id)

        expected = {
            None: (DerivativeState.READY, DerivativeState.READY),
            "analysis": (DerivativeState.READY, DerivativeState.FAILED),
            "preview": (DerivativeState.FAILED, DerivativeState.READY),
        }[failure]
        assert observed == [True]
        assert result.kinds == {
            DerivativeKind.THUMBNAIL: expected[0],
            DerivativeKind.METADATA: expected[1],
        }

    def test_preserves_cancellation(self, db_session, stored, monkeypatch):
        from app.core.cancellation import OperationCancelled

        artifact = stored("cancel-visual.stl", content.binary_stl())
        reached = []

        def worker(request, **kwargs):
            reached.append(request.include_geometry)
            raise OperationCancelled()

        monkeypatch.setattr(mesh_isolation, "generate", worker)

        with pytest.raises(OperationCancelled):
            producers.derive_mesh(artifact.id)

        assert reached == [True]
        assert (
            _rows(db_session, artifact.id)[DerivativeKind.METADATA].state
            is DerivativeState.RUNNING
        )

    def test_releases_result_before_host_credit(
        self, db_session, stored, monkeypatch, staged_mesh_outputs
    ):
        import weakref

        from app.modules.media import thumbnail_handoff
        from app.runtime.native_admission import Resources

        artifact = stored("host-release.stl", content.binary_stl())
        plan = thumbnail_handoff.HandoffPlan(
            640, 480, Resources(1, 100), Resources(4, 400)
        )
        monkeypatch.setattr(thumbnail_handoff, "plan", lambda *args: plan)
        released = []
        references = []

        class VisualResult:
            image = bytes(1024 * 1024)
            fingerprint_result = None

        @contextmanager
        def reserve(*args, **kwargs):
            yield object()
            assert references[0]() is None
            released.append(True)

        def worker(request, *, on_output, **kwargs):
            assert request.include_geometry
            assert request.include_thumbnail
            on_output(staged_mesh_outputs[0])
            on_output(staged_mesh_outputs[1])
            result = VisualResult()
            references.append(weakref.ref(result))
            return result

        monkeypatch.setattr(thumbnail_handoff, "reserve", reserve)
        monkeypatch.setattr(mesh_isolation, "generate", worker)

        outcome = producers.derive_mesh(artifact.id)

        assert released == [True]
        assert outcome.kinds == {
            DerivativeKind.THUMBNAIL: DerivativeState.READY,
            DerivativeKind.METADATA: DerivativeState.READY,
        }


class TestDeriveResin:
    @pytest.mark.parametrize("extension", ["ctb", "goo"])
    def test_publishes_resin_derivatives(self, db_session, stored, extension):
        payload = (
            CORE_PACKAGE_ROOT / "tests/fixtures/resin" / f"header.{extension}"
        ).read_bytes()
        artifact = stored(f"slice.{extension}", payload, file_type=FileType.RESIN)

        outcome = producers.derive_gcode(artifact.id)

        assert outcome.kinds == {
            DerivativeKind.METADATA: DerivativeState.READY,
            DerivativeKind.THUMBNAIL: DerivativeState.READY,
        }
        meta = db_session.exec(
            select(Metadata).where(Metadata.file_id == artifact.id)
        ).one()
        assert meta.layer_count == 120
        assert meta.layer_height_mm == pytest.approx(0.05)
        assert meta.exposure_time_s == 2.5
        assert meta.resin_volume_ml == 2.5
        assert meta.estimated_time_s == 600
        assert meta.material_type == "Resin"
        assert meta.filament_weight_g is None
        db_session.refresh(artifact)
        assert artifact.thumbnail_path is not None
        backend = get_backend()
        assert backend.read_bytes(artifact.thumbnail_path)[:4] == b"RIFF"
        assert backend.read_bytes(artifact.path) == payload

    def test_bad_preview_keeps_valid_metadata(self, db_session, stored):
        import struct

        payload = bytearray(
            (CORE_PACKAGE_ROOT / "tests/fixtures/resin/header.ctb").read_bytes()
        )
        struct.pack_into("<I", payload, 160, 0)
        artifact = stored("broken.ctb", bytes(payload), file_type=FileType.RESIN)

        outcome = producers.derive_gcode(artifact.id)

        assert outcome.kinds == {
            DerivativeKind.METADATA: DerivativeState.READY,
            DerivativeKind.THUMBNAIL: DerivativeState.FAILED,
        }
        row = _rows(db_session, artifact.id)[DerivativeKind.THUMBNAIL]
        assert row.failure_reason == "invalid_source"
        assert row.next_attempt_at is None

    def test_bad_metadata_keeps_valid_preview(self, db_session, stored):
        import struct

        payload = bytearray(
            (CORE_PACKAGE_ROOT / "tests/fixtures/resin/header.ctb").read_bytes()
        )
        struct.pack_into("<f", payload, 32, float("nan"))
        artifact = stored("broken.ctb", bytes(payload), file_type=FileType.RESIN)

        outcome = producers.derive_gcode(artifact.id)

        assert outcome.kinds == {
            DerivativeKind.METADATA: DerivativeState.FAILED,
            DerivativeKind.THUMBNAIL: DerivativeState.READY,
        }
        row = _rows(db_session, artifact.id)[DerivativeKind.METADATA]
        assert row.failure_reason == "invalid_source"
        assert row.next_attempt_at is None

    def test_absent_preview_is_skipped(self, db_session, stored):
        payload = bytearray(
            (CORE_PACKAGE_ROOT / "tests/fixtures/resin/header.ctb").read_bytes()
        )
        payload[60:64] = bytes(4)
        artifact = stored("no-preview.ctb", bytes(payload), file_type=FileType.RESIN)
        assert producers.derive_gcode(artifact.id).kinds == {
            DerivativeKind.METADATA: DerivativeState.READY,
            DerivativeKind.THUMBNAIL: DerivativeState.SKIPPED,
        }
