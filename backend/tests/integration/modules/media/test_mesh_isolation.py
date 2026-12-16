"""The isolated worker answers exactly as the in-process engine would.

Moving geometry work into a child changes where it runs, not what it produces:
the image, the measured geometry and the similarity fingerprint have to survive
the process boundary unchanged, or every model would quietly change on upgrade.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest
import trimesh
from PIL import Image
from printstash_core.mesh.measurements import VolumeMeasured

from app.core.config import _overlay
from app.modules.media import mesh_isolation
from app.modules.media.fingerprints import ALGORITHM_VERSION, FingerprintResultState
from app.modules.media.mesh_contracts import (
    GeometryNotLoaded,
    GeometryReady,
    GeometryRefused,
    PreviewCoverage,
    SourceScanState,
    ThumbnailFailureReason,
    ThumbnailRequest,
    ThumbnailStrategy,
)
from app.modules.media.mesh_telemetry import WorkerExitCause
from app.modules.media.thumbnail_engine import ThumbnailEngine
from tests.factories import content
from tests.factories.geometry import three_mf
from tests.paths import BACKEND_DIR, TESTDATA_DIR


def _request(path, **overrides) -> ThumbnailRequest:
    values = dict(
        path=path,
        file_type="stl",
        include_geometry=True,
        include_thumbnail=True,
        include_fingerprint=True,
        output_format="WEBP",
        reason="derivative",
    )
    values.update(overrides)
    return ThumbnailRequest(**values)


class TestGenerate:
    def test_small_3mf_remains_available_with_half_gibibyte_native_budget(
        self, tmp_path, monkeypatch
    ):
        source = tmp_path / "small.3mf"
        source.write_bytes(three_mf())
        monkeypatch.setattr(
            mesh_isolation, "memory_budget_bytes", lambda: 512 * 1024**2
        )

        result = mesh_isolation.generate(
            _request(source, file_type="3mf", include_fingerprint=False)
        )

        assert result.geometry["triangle_count"] == 4
        assert result.image is not None

    @pytest.mark.parametrize("slots", [1, 2, 4], ids=["slots-1", "slots-2", "slots-4"])
    @pytest.mark.parametrize("file_type", ["stl", "3mf"])
    def test_matches_the_in_process_engine(
        self, tmp_path, monkeypatch, slots, file_type
    ):
        import fcntl
        import time

        from app.bootstrap.native_resources import configure
        from app.modules.media.native_process import native_capacity
        from app.runtime.native_runtime import admit

        path = tmp_path / f"cube.{file_type}"
        mesh = trimesh.creation.box(extents=[10, 20, 30])
        original = (
            mesh.export(file_type="stl")
            if file_type == "stl"
            else three_mf(meshes={1: mesh})
        )
        path.write_bytes(original)
        monkeypatch.setitem(_overlay, "max_render_jobs", slots)
        configure(tmp_path)
        assert native_capacity().slots == slots
        request = _request(path, file_type=file_type, width=64, height=48)
        direct = ThumbnailEngine().generate(request)

        # Identical input under concurrent demand: the configured admission
        # width may change completion order, never the quality of each result.
        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = [
                executor.submit(mesh_isolation.generate, request) for _ in range(4)
            ]
            isolated_results = [future.result(timeout=60) for future in futures]

        for isolated in isolated_results:
            assert isolated.image == direct.image
            assert isolated.image is not None
            with Image.open(io.BytesIO(isolated.image)) as image:
                image.load()
                assert image.size == (64, 48)
            assert isolated.geometry == direct.geometry
            assert isolated.geometry["triangle_count"] == 12
            assert isolated.geometry["volume_mm3"] == 6000.0
            assert isolated.strategy == direct.strategy
            assert isolated.coverage == direct.coverage
            assert isolated.failure_reason == direct.failure_reason
            assert isolated.fingerprint_result == direct.fingerprint_result
            assert isolated.fingerprint_result is not None
            assert isolated.fingerprint_result.state is FingerprintResultState.READY
        assert path.read_bytes() == original
        pool_directory = tmp_path / "runtime" / "native"
        retired_tickets = list(pool_directory.glob("*.ticket"))
        assert retired_tickets

        def assert_released(ticket):
            descriptor = os.open(ticket, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
            try:
                # Closed receipts can remain until the next admission. The flock,
                # rather than the filename, determines whether credits are live.
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(descriptor)

        for ticket in retired_tickets:
            assert_released(ticket)
        deadline = time.monotonic() + 5

        def checkpoint():
            if time.monotonic() >= deadline:
                raise TimeoutError("native credits were not released")

        capacity = native_capacity()
        with admit(capacity, capacity, checkpoint=checkpoint) as permit:
            assert permit.resources == capacity
            assert all(not ticket.exists() for ticket in retired_tickets)
            assert list(pool_directory.glob("*.ticket")) == [permit.path]
            descriptor = os.open(permit.path, os.O_RDONLY | os.O_CLOEXEC)
            try:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(descriptor)
        assert_released(permit.path)

    def test_renders_real_benchy_webp_with_its_full_source_envelope(self, monkeypatch):
        source = TESTDATA_DIR / "benchy" / "3dbenchy.stl"
        original_sha = hashlib.sha256(source.read_bytes()).hexdigest()
        monkeypatch.setitem(_overlay, "model_thumbnail_width", 640)
        ceilings = []
        original_command = mesh_isolation.worker_command

        def command(module, arguments, budget):
            ceilings.append(budget)
            return original_command(module, arguments, budget)

        monkeypatch.setattr(mesh_isolation, "worker_command", command)
        result = mesh_isolation.generate(
            _request(source, include_fingerprint=False, output_format="WEBP")
        )

        assert ceilings == [902_824_000]
        assert result.strategy is ThumbnailStrategy.FULL
        assert result.coverage.source_scan is SourceScanState.COMPLETE
        assert result.coverage.preview is PreviewCoverage.COMPLETE
        assert result.geometry["triangle_count"] == 225_706
        assert result.fingerprint_result is None
        assert result.failure_reason is None
        assert result.image is not None
        assert result.image.startswith(b"RIFF")
        assert result.image[8:12] == b"WEBP"
        with Image.open(io.BytesIO(result.image)) as image:
            assert image.format == "WEBP"
            assert image.size == (640, 480)
        assert hashlib.sha256(source.read_bytes()).hexdigest() == original_sha

    def test_finds_a_source_given_as_a_path_relative_to_the_caller(
        self, tmp_path, monkeypatch
    ):
        """A relative path only means something to the process that holds it.

        Storage hands back paths relative to the API's working directory. The
        worker starts elsewhere, so an unresolved path is a missing file there,
        and a missing file reads as a mesh too big to size: a healthy model
        would be recorded as over the resource limit.
        """
        (tmp_path / "model-1").mkdir()
        (tmp_path / "model-1" / "cube.stl").write_bytes(content.binary_stl())
        monkeypatch.chdir(tmp_path)

        result = mesh_isolation.generate(
            _request(Path("model-1/cube.stl"), include_fingerprint=False)
        )

        assert result.failure_reason is None
        assert result.image is not None

    def test_renders_at_the_width_an_administrator_configured(
        self, tmp_path, monkeypatch
    ):
        """Runtime configuration lives in the API process; the worker must honour it.

        The thumbnail width is set in the admin UI and applied to an in-process
        overlay. A worker that read only its environment would render at the
        default and the derivative would be resized from the wrong source.
        """
        monkeypatch.setitem(_overlay, "model_thumbnail_width", 320)
        path = tmp_path / "cube.stl"
        path.write_bytes(content.binary_stl())

        result = mesh_isolation.generate(
            _request(path, include_geometry=False, include_fingerprint=False)
        )

        assert result.image is not None
        with Image.open(io.BytesIO(result.image)) as image:
            assert image.size == (320, 240)

    def test_reports_the_workers_own_peak_memory(self, tmp_path):
        """The parent's high-water mark says nothing about this file."""
        path = tmp_path / "cube.stl"
        path.write_bytes(content.binary_stl())

        result = mesh_isolation.generate(_request(path, include_fingerprint=False))

        assert result.peak_rss_bytes is not None and result.peak_rss_bytes > 0

    def test_repeated_3mf_preserves_measurements_when_worker_refuses_preview(
        self, tmp_path, monkeypatch
    ):
        """The runtime render cap binds preview while retained measurements survive."""
        monkeypatch.setitem(_overlay, "mesh_max_render_triangles", 1000)
        monkeypatch.setitem(_overlay, "mesh_memory_budget_fraction", 0)
        path = tmp_path / "instanced.3mf"
        # 400 placements share a four-face resource:1600 placed faces exceed
        # the render cap, while unique source measurements remain admitted.
        placements = tuple((1, f"1 0 0 0 1 0 0 0 1 {i * 5} 0 0") for i in range(400))
        path.write_bytes(three_mf(build=placements))

        result = mesh_isolation.generate(
            _request(path, file_type="3mf", include_fingerprint=False)
        )

        assert result.image is None
        assert result.failure_reason is ThumbnailFailureReason.RESOURCE_LIMIT
        assert isinstance(result.geometry_outcome, GeometryReady)
        assert result.geometry == {
            "triangle_count": 1600,
            "bbox_x_mm": 2005.0,
            "bbox_y_mm": 20.0,
            "bbox_z_mm": 30.0,
            "volume_mm3": 400000.0,
        }
        assert result.volume == VolumeMeasured(400000.0)
        assert result.coverage.source_scan is SourceScanState.COMPLETE
        assert isinstance(result.coverage.geometry, GeometryNotLoaded)
        assert result.coverage.preview is PreviewCoverage.NOT_PRODUCED
        assert result.supervision is not None
        assert result.supervision.exit_cause is WorkerExitCause.EXITED_ZERO

    def test_a_worker_over_its_memory_budget_raises_instead_of_dying_with_it(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(mesh_isolation, "memory_budget_bytes", lambda: 8 * 1024**2)
        path = tmp_path / "cube.stl"
        path.write_bytes(content.binary_stl())

        with pytest.raises(mesh_isolation.MeshWorkerError) as raised:
            mesh_isolation.generate(_request(path))

        assert raised.value.reason is ThumbnailFailureReason.RESOURCE_LIMIT


class TestGeometryMeasurements:
    def test_preserves_native_hull_descriptor(self, tmp_path):
        mesh = trimesh.creation.box(extents=[10, 10, 10])
        path = tmp_path / "hull.stl"
        path.write_bytes(mesh.export(file_type="stl"))

        result = mesh_isolation.generate(_request(path))

        assert result.fingerprint_result.algorithm_version == ALGORITHM_VERSION
        values = result.fingerprint_result.records[0].values
        assert values["hull_ratio"] == pytest.approx(1)
        assert not any(name == "hull_ratio" for name, _ in values["unavailable"])

    @pytest.mark.parametrize(
        "strategy", [ThumbnailStrategy.STREAMING, ThumbnailStrategy.FALLBACK]
    )
    def test_preserves_small_streamed_bounds(self, tmp_path, monkeypatch, strategy):
        import numpy as np

        from app.modules.media import stl_streaming

        mesh = trimesh.creation.box(extents=[0.001, 0.002, 0.003])
        mesh.faces = np.tile(mesh.faces, (100, 1))
        _overlay["mesh_max_render_triangles"] = 1000
        path = tmp_path / "small-many-faces.stl"
        path.write_bytes(mesh.export(file_type="stl"))
        if strategy is ThumbnailStrategy.FALLBACK:
            monkeypatch.setattr(
                stl_streaming,
                "render_stl_preview_isolated",
                lambda *args, **kwargs: None,
            )

        result = ThumbnailEngine().generate(
            ThumbnailRequest(
                path, file_type="stl", triangle_cap=1000, width=32, height=32
            )
        )

        assert result.strategy is strategy
        assert tuple(
            result.geometry[f"bbox_{axis}_mm"] for axis in ("x", "y", "z")
        ) == pytest.approx((0.001, 0.002, 0.003), rel=1e-6, abs=0)

    @pytest.mark.parametrize("source", ["stl", "millimeter", "micron"])
    def test_preserves_small_physical_measurements(self, tmp_path, source):
        edge = 1.0 if source == "micron" else 0.001
        mesh = trimesh.creation.box(extents=[edge, edge, edge])
        path = tmp_path / ("tiny.stl" if source == "stl" else "tiny.3mf")
        path.write_bytes(
            mesh.export(file_type="stl")
            if source == "stl"
            else three_mf(meshes={1: mesh}, unit=source)
        )

        result = mesh_isolation.generate(
            ThumbnailRequest(path, include_thumbnail=False)
        )

        for axis in ("x", "y", "z"):
            assert result.geometry[f"bbox_{axis}_mm"] == pytest.approx(
                0.001, rel=1e-6, abs=0
            )
        assert result.geometry["volume_mm3"] == pytest.approx(1e-9, rel=1e-6, abs=0)

    @pytest.mark.parametrize("file_type", ["stl", "3mf"], ids=["stl", "3mf"])
    def test_refuses_volume_with_inconsistent_winding(self, tmp_path, file_type):
        mesh = trimesh.creation.box(extents=[10, 10, 10])
        mesh.faces[0] = mesh.faces[0][::-1]
        path = tmp_path / f"inconsistent.{file_type}"
        encoded = {
            "stl": mesh.export(file_type="stl"),
            "3mf": three_mf(meshes={1: mesh}),
        }[file_type]
        path.write_bytes(encoded)

        result = mesh_isolation.generate(
            _request(path, file_type=file_type, include_fingerprint=False)
        )

        assert result.geometry["volume_mm3"] is None

    def test_preserves_other_measurements_with_inconsistent_winding(self, tmp_path):
        mesh = trimesh.creation.box(extents=[10, 10, 10])
        mesh.faces[0] = mesh.faces[0][::-1]
        path = tmp_path / "inconsistent.stl"
        path.write_bytes(mesh.export(file_type="stl"))

        result = mesh_isolation.generate(_request(path, include_fingerprint=False))

        assert result.geometry["bbox_x_mm"] == 10.0
        assert result.geometry["bbox_y_mm"] == 10.0
        assert result.geometry["bbox_z_mm"] == 10.0
        assert result.geometry["triangle_count"] == 12

    @pytest.mark.parametrize(
        "transform", [None, "-1 0 0 0 1 0 0 0 1 0 0 0"], ids=["original", "reflected"]
    )
    def test_preserves_consistently_oriented_cube_volume(self, tmp_path, transform):
        mesh = trimesh.creation.box(extents=[10, 10, 10])
        path = tmp_path / "cube.3mf"
        path.write_bytes(three_mf(meshes={1: mesh}, build=((1, transform),)))

        result = mesh_isolation.generate(
            _request(path, file_type="3mf", include_fingerprint=False)
        )

        assert result.geometry["volume_mm3"] == pytest.approx(1000)

    def test_keeps_negative_metadata_volume_unknown(self, tmp_path):
        mesh = trimesh.creation.box(extents=[10, 10, 10])
        mesh.invert()
        path = tmp_path / "reversed.stl"
        path.write_bytes(mesh.export(file_type="stl"))

        result = mesh_isolation.generate(_request(path, include_fingerprint=False))

        assert result.geometry["volume_mm3"] is None

    def test_preserves_reversed_fingerprint_volume_magnitude(self, tmp_path):
        mesh = trimesh.creation.box(extents=[10, 10, 10])
        mesh.invert()
        path = tmp_path / "reversed.stl"
        path.write_bytes(mesh.export(file_type="stl"))

        result = mesh_isolation.generate(_request(path))

        assert result.fingerprint_result.records[0].values["volume"] == pytest.approx(
            1000
        )

    def test_preserves_fingerprint_winding_diagnosis(self, tmp_path):
        mesh = trimesh.creation.box(extents=[10, 10, 10])
        mesh.faces[0] = mesh.faces[0][::-1]
        path = tmp_path / "inconsistent.stl"
        path.write_bytes(mesh.export(file_type="stl"))

        result = mesh_isolation.generate(_request(path))

        values = result.fingerprint_result.records[0].values
        assert values["volume"] is None
        assert values["volume_reason"] == "inconsistent_winding"

    def test_open_mesh_keeps_unknown_volume_without_refusing_geometry(self, tmp_path):
        from app.modules.media.mesh_contracts import GeometryReady

        path = tmp_path / "open.obj"
        path.write_text("v 0 0 1\nv 10 0 1\nv 0 10 1\nf 1 2 3\n")
        result = mesh_isolation.generate(
            _request(path, file_type="obj", include_fingerprint=False)
        )
        assert isinstance(result.geometry_outcome, GeometryReady)
        assert result.geometry["triangle_count"] == 1
        assert result.geometry["volume_mm3"] is None

    def test_closed_stl_retains_its_solid_volume(self, tmp_path):
        from app.modules.media.mesh_contracts import GeometryReady
        from tests.factories.geometry import tetrahedron

        path = tmp_path / "closed.stl"
        path.write_bytes(tetrahedron().export(file_type="stl"))
        result = mesh_isolation.generate(
            _request(path, file_type="stl", include_fingerprint=False)
        )
        assert isinstance(result.geometry_outcome, GeometryReady)
        assert result.geometry["volume_mm3"] == pytest.approx(1000.0)


class TestEarlyDocumentThumbnail:
    def test_a_3mf_publishes_its_slicer_picture_before_its_geometry(
        self, tmp_path, monkeypatch
    ):
        from app.modules.media.mesh_contracts import ThumbnailStrategy
        from app.modules.media.mesh_protocol import GeometryOutput, ThumbnailOutput
        from tests.factories.content import png

        monkeypatch.setitem(_overlay, "prefer_rendered_3mf_preview", False)
        path = tmp_path / "plate.3mf"
        path.write_bytes(three_mf(extras={"Metadata/thumbnail.png": png()}))
        outputs = []

        mesh_isolation.generate(
            _request(path, file_type="3mf", include_fingerprint=False),
            on_output=outputs.append,
        )

        assert (
            [type(output) for output in outputs],
            outputs[0].strategy,
        ) == ([ThumbnailOutput, GeometryOutput], ThumbnailStrategy.EMBEDDED)


class TestWarmLaunch:
    @staticmethod
    def _launched(monkeypatch) -> list[type]:
        kinds: list[type] = []
        launch = mesh_isolation.worker_launch.launch

        def recorded(*args, **kwargs):
            worker = launch(*args, **kwargs)
            kinds.append(type(worker))
            return worker

        monkeypatch.setattr(mesh_isolation.worker_launch, "launch", recorded)
        return kinds

    def test_a_mesh_worker_is_forked_from_the_template(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            mesh_isolation, "memory_budget_bytes", lambda: 2048 * 1024**2
        )
        path = tmp_path / "part.3mf"
        path.write_bytes(three_mf())
        kinds = self._launched(monkeypatch)

        result = mesh_isolation.generate(
            _request(path, file_type="3mf", include_fingerprint=False)
        )

        assert (kinds, result.geometry["triangle_count"]) == (
            [mesh_isolation.worker_launch.ForkedWorker],
            4,
        )

    @pytest.mark.parametrize(
        ("template_mib", "worker_type"),
        [
            pytest.param(425, "ForkedWorker", id="room-for-measurements"),
            pytest.param(480, "Popen", id="too-little-room"),
        ],
    )
    def test_geometry_only_3mf_reuses_the_template_if_it_has_room(
        self, tmp_path, monkeypatch, template_mib, worker_type
    ):
        monkeypatch.setattr(
            mesh_isolation, "memory_budget_bytes", lambda: 512 * 1024**2
        )
        path = tmp_path / "pictured.3mf"
        path.write_bytes(three_mf(extras={"Metadata/thumbnail.png": content.png()}))
        launcher = mesh_isolation.worker_launch
        current = launcher._current

        def measured_size(*args):
            template = current(*args)
            assert template is not None
            # Exercise launch policy at a fixed measured size across runners.
            return replace(template, virtual_size=template_mib * 1024**2)

        monkeypatch.setattr(launcher, "_current", measured_size)
        launched = self._launched(monkeypatch)

        result = mesh_isolation.generate(
            _request(
                path,
                file_type="3mf",
                include_thumbnail=False,
                check_embedded_3mf_preview=False,
                include_fingerprint=False,
            )
        )

        assert (
            [kind.__name__ for kind in launched],
            result.geometry["triangle_count"],
        ) == (
            [worker_type],
            4,
        )

    def test_a_forked_worker_produces_what_a_spawned_one_does(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(
            mesh_isolation, "memory_budget_bytes", lambda: 2048 * 1024**2
        )
        path = tmp_path / "part.3mf"
        path.write_bytes(three_mf())
        request = _request(path, file_type="3mf", include_fingerprint=False)
        forked = mesh_isolation.generate(request)
        monkeypatch.setitem(_overlay, "mesh_worker_template_enabled", False)

        spawned = mesh_isolation.generate(request)

        assert (forked.image, forked.geometry, forked.volume) == (
            spawned.image,
            spawned.geometry,
            spawned.volume,
        )

    def test_the_template_can_be_turned_off(self, tmp_path, monkeypatch):
        import subprocess

        monkeypatch.setattr(
            mesh_isolation, "memory_budget_bytes", lambda: 2048 * 1024**2
        )
        monkeypatch.setitem(_overlay, "mesh_worker_template_enabled", False)
        path = tmp_path / "part.3mf"
        path.write_bytes(three_mf())
        kinds = self._launched(monkeypatch)

        mesh_isolation.generate(
            _request(path, file_type="3mf", include_fingerprint=False)
        )

        assert kinds == [subprocess.Popen]


class TestStepCapacityOwnership:
    def test_fingerprint_worker_does_not_access_application_database(
        self, db_session, monkeypatch
    ):

        from app.db.session import get_session_factory
        from app.modules.storage.capacity import CapacityManager
        from tests.paths import FIXTURES_DIR

        monkeypatch.setitem(
            _overlay, "db_url", "sqlite:////missing-worker-db/worker.sqlite"
        )
        result = mesh_isolation.generate(
            _request(FIXTURES_DIR / "cascadio_material.stp", file_type="step")
        )
        assert result.geometry["triangle_count"] > 0
        assert result.fingerprint_result is not None
        assert result.fingerprint_result.state is FingerprintResultState.READY
        assert CapacityManager(get_session_factory()).transient_claims() == {}

    def test_parent_releases_capacity_after_worker_refusal(
        self, db_session, monkeypatch
    ):

        from app.db.session import get_session_factory
        from app.modules.storage.capacity import CapacityManager
        from tests.paths import FIXTURES_DIR

        admitted = []
        original = mesh_isolation.worker_launch.launch

        def launch(*args, **kwargs):
            admitted.extend(CapacityManager(get_session_factory()).transient_claims())
            return original(*args, **kwargs)

        monkeypatch.setattr(mesh_isolation.worker_launch, "launch", launch)
        monkeypatch.setattr(mesh_isolation, "memory_budget_bytes", lambda: 8 * 1024**2)
        with pytest.raises(mesh_isolation.MeshWorkerError):
            mesh_isolation.generate(
                _request(FIXTURES_DIR / "cascadio_material.stp", file_type="step")
            )
        db_session.expire_all()
        assert CapacityManager(get_session_factory()).transient_claims() == {}
        assert len(admitted) == 1
        assert admitted[0].startswith("step-tessellation:")


GIB = 1024**3
STEP_FIXTURE = "cascadio_material.stp"


@pytest.fixture
def pool(monkeypatch):
    """A 4 GiB native pool: room for the optimistic STEP claim and more."""
    monkeypatch.setattr(mesh_isolation, "memory_budget_bytes", lambda: 4 * GIB)


@pytest.fixture
def attempts(monkeypatch):
    """Record each worker attempt's claim and answer it from a script.

    Each scripted step is either an exception the undersized worker raised or
    a result, with the outputs the attempt streamed before it ended.
    """
    calls: list[object] = []
    script: list[tuple[list[object], object]] = []

    def attempt(request, *, on_output, handoff, amount=None):
        calls.append(amount)
        outputs, outcome = script.pop(0)
        for output in outputs:
            if on_output is not None:
                on_output(output)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(mesh_isolation, "_generate_once", attempt)
    return calls, script


@pytest.fixture
def step_result():
    from tests.paths import FIXTURES_DIR

    return ThumbnailEngine().generate(
        _request(
            FIXTURES_DIR / STEP_FIXTURE, file_type="step", include_fingerprint=False
        )
    )


def _step_request(**overrides):
    from tests.paths import FIXTURES_DIR

    return _request(
        FIXTURES_DIR / STEP_FIXTURE,
        **{"file_type": "step", "include_fingerprint": False, **overrides},
    )


def _refused(result, reason: ThumbnailFailureReason):
    """*result* with its geometry refused for *reason*, as a worker reports it."""
    import dataclasses

    from printstash_core.mesh.measurements import (
        VolumeNotCalculated,
        VolumeNotCalculatedCause,
    )

    from app.modules.media.mesh_contracts import MeshMeasurements

    return dataclasses.replace(
        result,
        geometry=MeshMeasurements.unavailable().geometry,
        geometry_outcome=GeometryRefused(reason),
        volume=VolumeNotCalculated(VolumeNotCalculatedCause.GEOMETRY_UNAVAILABLE),
    )


class TestStepEscalation:
    def test_refuses_held_outputs_after_cancellation(self, pool, attempts, step_result):
        from app.core.cancellation import OperationCancelled, cancellation_scope

        _calls, script = attempts
        script.append((["geometry", "thumbnail"], step_result))
        published = []

        with cancellation_scope(lambda: True), pytest.raises(OperationCancelled):
            mesh_isolation.generate(_step_request(), on_output=published.append)

        assert published == []

    def test_checks_cancellation_between_held_outputs(
        self, pool, attempts, step_result
    ):
        from app.core.cancellation import OperationCancelled, cancellation_scope

        _calls, script = attempts
        script.append((["geometry", "thumbnail"], step_result))
        published = []

        with (
            cancellation_scope(lambda: bool(published)),
            pytest.raises(OperationCancelled),
        ):
            mesh_isolation.generate(_step_request(), on_output=published.append)

        assert published == ["geometry"]

    def test_admits_a_step_derivative_under_the_optimistic_claim(self, pool, caplog):
        from app.modules.media.native_budget import STEP_OPTIMISTIC_MEMORY

        caplog.set_level(logging.INFO, logger="app.modules.media.mesh_observability")

        result = mesh_isolation.generate(_step_request())

        requested = [
            json.loads(record.getMessage().removeprefix("mesh_admission "))[
                "requested_bytes"
            ]
            for record in caplog.records
            if record.getMessage().startswith("mesh_admission ")
        ]
        assert result.geometry["triangle_count"] > 0
        assert requested == [STEP_OPTIMISTIC_MEMORY]

    def test_publishes_an_optimistic_attempts_outputs_once(self, pool):
        published = []

        result = mesh_isolation.generate(_step_request(), on_output=published.append)

        assert [type(output).__name__ for output in published] == [
            "GeometryOutput",
            "ThumbnailOutput",
        ]
        assert result.image is not None

    @pytest.mark.parametrize(
        "reason",
        [ThumbnailFailureReason.RESOURCE_LIMIT, ThumbnailFailureReason.WORKER_FAILED],
        ids=["memory-refusal", "allocation-crash"],
    )
    def test_escalates_an_undersized_worker_to_the_whole_pool(
        self, pool, attempts, step_result, reason
    ):
        from app.modules.media.native_budget import STEP_OPTIMISTIC_MEMORY
        from app.runtime.native_admission import Resources

        calls, script = attempts
        script.extend([([], mesh_isolation.MeshWorkerError(reason)), ([], step_result)])

        result = mesh_isolation.generate(_step_request())

        assert calls == [Resources(1, STEP_OPTIMISTIC_MEMORY), Resources(1, 4 * GIB)]
        assert result is step_result

    def test_escalates_a_result_refused_for_memory(self, pool, attempts, step_result):
        calls, script = attempts
        refused = _refused(step_result, ThumbnailFailureReason.RESOURCE_LIMIT)
        script.extend([([], refused), ([], step_result)])

        result = mesh_isolation.generate(_step_request())

        assert len(calls) == 2
        assert result is step_result

    def test_discards_the_outputs_of_an_escalated_attempt(
        self, pool, attempts, step_result
    ):
        calls, script = attempts
        script.extend(
            [
                (
                    ["optimistic geometry"],
                    mesh_isolation.MeshWorkerError(
                        ThumbnailFailureReason.RESOURCE_LIMIT
                    ),
                ),
                (["whole-pool geometry", "whole-pool thumbnail"], step_result),
            ]
        )
        published = []

        mesh_isolation.generate(_step_request(), on_output=published.append)

        assert published == ["whole-pool geometry", "whole-pool thumbnail"]

    def test_logs_the_escalation(self, pool, attempts, step_result, caplog):
        calls, script = attempts
        script.extend(
            [
                (
                    [],
                    mesh_isolation.MeshWorkerError(
                        ThumbnailFailureReason.WORKER_FAILED
                    ),
                ),
                ([], step_result),
            ]
        )
        caplog.set_level(logging.INFO, logger="app.modules.media.mesh_observability")

        mesh_isolation.generate(_step_request())

        assert any(
            record.getMessage().startswith("mesh_escalation ")
            and '"reason":"worker_failed"' in record.getMessage()
            for record in caplog.records
        )

    def test_refuses_after_one_escalation(self, pool, attempts):
        calls, script = attempts
        script.extend(
            [
                (
                    [],
                    mesh_isolation.MeshWorkerError(
                        ThumbnailFailureReason.RESOURCE_LIMIT
                    ),
                ),
                (
                    [],
                    mesh_isolation.MeshWorkerError(
                        ThumbnailFailureReason.RESOURCE_LIMIT
                    ),
                ),
            ]
        )

        with pytest.raises(mesh_isolation.MeshWorkerError) as raised:
            mesh_isolation.generate(_step_request())

        assert raised.value.reason is ThumbnailFailureReason.RESOURCE_LIMIT
        assert len(calls) == 2

    def test_does_not_escalate_a_timeout(self, pool, attempts):
        calls, script = attempts
        script.append(
            ([], mesh_isolation.MeshWorkerError(ThumbnailFailureReason.TIMEOUT))
        )

        with pytest.raises(mesh_isolation.MeshWorkerError):
            mesh_isolation.generate(_step_request())

        assert len(calls) == 1

    def test_does_not_escalate_an_invalid_source(self, pool, attempts, step_result):
        calls, script = attempts
        invalid = _refused(step_result, ThumbnailFailureReason.INVALID_SOURCE)
        script.append(([], invalid))

        result = mesh_isolation.generate(_step_request())

        assert len(calls) == 1
        assert result is invalid

    def test_keeps_the_estimate_for_another_format(self, pool, attempts, step_result):
        calls, script = attempts
        script.append(([], step_result))

        mesh_isolation.generate(_request(Path("part.stl"), include_fingerprint=False))

        assert calls == [None]

    def test_keeps_the_estimate_for_fingerprint_analysis(
        self, pool, attempts, step_result
    ):
        calls, script = attempts
        script.append(([], step_result))

        mesh_isolation.generate(_step_request(include_fingerprint=True))

        assert calls == [None]

    def test_keeps_an_admitted_callers_permit(self, pool, attempts, step_result):
        from app.runtime.native_admission import Resources
        from app.runtime.native_runtime import admit

        calls, script = attempts
        script.append(([], step_result))

        with admit(Resources(1, GIB), Resources(2, 4 * GIB), checkpoint=lambda: None):
            mesh_isolation.generate(_step_request())

        assert calls == [None]

    def test_keeps_the_estimate_when_the_pool_is_no_larger(
        self, monkeypatch, attempts, step_result
    ):
        calls, script = attempts
        script.append(([], step_result))
        monkeypatch.setattr(mesh_isolation, "memory_budget_bytes", lambda: GIB)

        mesh_isolation.generate(_step_request())

        assert calls == [None]


class TestTelemetry:
    def test_metadata_only_preserves_phase_stats(self, tmp_path: Path) -> None:
        path = tmp_path / "cube.stl"
        path.write_bytes(content.binary_stl())

        result = mesh_isolation.generate(
            _request(path, include_thumbnail=False, include_fingerprint=False)
        )

        phases = {stat.phase.value: stat for stat in result.phase_stats}
        assert phases["load"].input_bytes == path.stat().st_size
        assert phases["measurements"].triangle_count == 12
        assert phases["measurements"].elapsed_ns > 0
        assert "render" not in phases

    def test_exposes_parent_resource_cost(self, tmp_path: Path) -> None:
        path = tmp_path / "cube.stl"
        path.write_bytes(content.binary_stl())

        result = mesh_isolation.generate(_request(path, include_fingerprint=False))

        assert result.supervision is not None
        assert result.supervision.elapsed_ns > 0
        assert result.supervision.peak_tree_rss_bytes > 0
        assert result.supervision.reply_bytes > len(result.image)
        assert result.supervision.exit_cause.value == "exited_zero"

    def test_parent_exports_metadata_only_phases(self, tmp_path: Path) -> None:
        from app.core.metrics import registry

        path = tmp_path / "cube.stl"
        path.write_bytes(content.binary_stl())
        labels = {"phase": "measurements", "outcome": "completed"}
        before = (
            registry.get_sample_value(
                "printstash_mesh_phase_duration_seconds_count", labels
            )
            or 0
        )

        mesh_isolation.generate(
            _request(path, include_thumbnail=False, include_fingerprint=False)
        )

        assert (
            registry.get_sample_value(
                "printstash_mesh_phase_duration_seconds_count", labels
            )
            == before + 1
        )


def _three_mf_reader(result):
    from app.modules.media.mesh_telemetry import MeshPhase

    (load,) = (stage for stage in result.phase_stats if stage.phase is MeshPhase.LOAD)
    return load.reader


def _part_package() -> bytes:
    """A root placing an object, twice, from a part the root links."""
    import zipfile

    from tests.factories.geometry import tetrahedron

    with zipfile.ZipFile(
        io.BytesIO(three_mf(meshes={7: tetrahedron()}, build=(), unit="centimeter"))
    ) as source:
        part = source.read("3D/3dmodel.model")
    return three_mf(
        meshes={},
        assemblies={2: [(7, "1 0 0 0 1 0 0 0 1 5 0 0")]},
        build=((2, None), (2, "1 0 0 0 1 0 0 0 1 0 30 0")),
        external_paths={7: "/3D/Objects/part.model"},
        unit="centimeter",
        extras={
            "3D/Objects/part.model": part,
            "3D/_rels/3dmodel.model.rels": (
                b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                b'<Relationship Id="part" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"'
                b' Target="/3D/Objects/part.model"/></Relationships>'
            ),
        },
    )


class TestAdmittedThreeMFPreflight:
    """Admission's 3MF preflight answer crosses the real worker boundary."""

    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param(lambda: three_mf(unit="inch"), id="inch"),
            pytest.param(
                lambda: three_mf(
                    assemblies={2: [(1, "1 0 0 0 1 0 0 0 1 20 0 0")]},
                    build=((2, "0 1 0 -1 0 0 0 0 1 0 40 0"), (1, None)),
                ),
                id="placed-components",
            ),
        ],
    )
    def test_the_worker_reuses_it_with_unchanged_outputs(
        self, tmp_path, monkeypatch, payload
    ):
        from app.modules.media.mesh_telemetry import NativePreflight, ThreeMFReader

        monkeypatch.setattr(
            mesh_isolation, "memory_budget_bytes", lambda: 2048 * 1024**2
        )
        path = tmp_path / "part.3mf"
        original = payload()
        path.write_bytes(original)
        request = _request(
            path, file_type="3mf", width=64, height=48, include_fingerprint=False
        )
        scanned = ThumbnailEngine().generate(request)

        isolated = mesh_isolation.generate(request)

        assert _three_mf_reader(scanned).preflight is NativePreflight.WORKER
        reader = _three_mf_reader(isolated)
        assert (reader.reader, reader.preflight) == (
            ThreeMFReader.LIB3MF,
            NativePreflight.ADMISSION,
        )
        assert isolated.image is not None
        assert isolated.image == scanned.image
        assert isolated.geometry == scanned.geometry
        assert isolated.volume == scanned.volume
        assert path.read_bytes() == original

    def test_the_worker_scans_a_package_with_several_model_parts(
        self, tmp_path, monkeypatch
    ):
        from app.modules.media.mesh_telemetry import NativePreflight, ThreeMFReader

        monkeypatch.setattr(
            mesh_isolation, "memory_budget_bytes", lambda: 2048 * 1024**2
        )
        path = tmp_path / "parts.3mf"
        path.write_bytes(_part_package())
        request = _request(path, file_type="3mf", include_fingerprint=False)

        isolated = mesh_isolation.generate(request)

        reader = _three_mf_reader(isolated)
        assert (reader.reader, reader.preflight) == (
            ThreeMFReader.LIB3MF,
            NativePreflight.WORKER,
        )
        assert isolated.geometry == ThumbnailEngine().generate(request).geometry

    def test_the_worker_scans_a_build_too_large_to_carry(self, tmp_path, monkeypatch):
        # One printable placement among more items than the worker's argument
        # carries: lib3mf still reads it, after the worker's own scan.
        import zipfile

        from app.modules.media import three_mf_native
        from app.modules.media.mesh_telemetry import NativePreflight, ThreeMFReader

        monkeypatch.setattr(
            mesh_isolation, "memory_budget_bytes", lambda: 2048 * 1024**2
        )
        count = three_mf_native.MAX_ADMITTED_ITEMS + 1
        payload = three_mf(build=((1, None),) * count)
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            entries = {name: archive.read(name) for name in archive.namelist()}
        entries["3D/3dmodel.model"] = entries["3D/3dmodel.model"].replace(
            b"<item ", b'<item printable="0" ', count - 1
        )
        path = tmp_path / "unprinted.3mf"
        path.write_bytes(content.zip_bytes(entries))
        request = _request(path, file_type="3mf", include_fingerprint=False)

        isolated = mesh_isolation.generate(request)

        reader = _three_mf_reader(isolated)
        assert (reader.reader, reader.preflight) == (
            ThreeMFReader.LIB3MF,
            NativePreflight.WORKER,
        )
        assert isolated.geometry == ThumbnailEngine().generate(request).geometry
        assert isolated.geometry["triangle_count"] == 4


@pytest.fixture
def abandoned_caller_output(tmp_path):
    import subprocess
    import sys
    import time

    from app.modules.media.worker_bootstrap import reap_descendants
    from tests.paths import BACKEND_DIR

    directory = tmp_path / "printstash-mesh-caller"
    directory.mkdir()
    ready, pids = tmp_path / "ready", tmp_path / "pids"
    script = (
        "from pathlib import Path; "
        "from app.modules.media.mesh_isolation import supervise_result; "
        "from app.modules.media.worker_bootstrap import command, WorkerLifecycle; "
        f"supervise_result(command('tests.fakes.mesh_bootstrap_probe', "
        f"['tree_wait', {str(pids)!r}, {str(ready)!r}], 268435456), "
        "memory_budget=268435456, timeout_seconds=60, "
        f"temporary_directory=Path({str(directory)!r}), lifecycle=WorkerLifecycle.GUARDED)"
    )
    parent = subprocess.Popen([sys.executable, "-c", script], cwd=BACKEND_DIR)

    def await_ready():
        deadline = time.monotonic() + 15
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert ready.exists(), "fault worker did not announce its caller-owned outputs"

    def abandon():
        parent.kill()
        parent.wait()
        deadline = time.monotonic() + 5
        while directory.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        return directory.exists()

    try:
        await_ready()
        yield directory, abandon
    finally:
        if parent.poll() is None:
            parent.kill()
        parent.wait()
        if pids.exists():
            import json

            reap_descendants(json.loads(pids.read_text())[0])


class TestSuperviseResult:
    @pytest.mark.parametrize("limit", [0, -1, True, 32 * 1024**2 + 1])
    def test_rejects_invalid_reply_budget(self, limit):
        with pytest.raises(ValueError, match="reply limit"):
            mesh_isolation.supervise_result(
                ["/not-a-worker"],
                memory_budget=1024**3,
                timeout_seconds=5,
                reply_limit=limit,
            )

    def test_enforces_caller_reply_budget(self):
        import sys

        from app.modules.media.mesh_telemetry import WorkerExitCause

        with pytest.raises(mesh_isolation.MeshWorkerError) as raised:
            mesh_isolation.supervise_result(
                [sys.executable, "-c", "import os; os.write(1,bytes(128))"],
                memory_budget=1024**3,
                timeout_seconds=5,
                reply_limit=64,
            )
        assert raised.value.supervision is not None
        assert raised.value.supervision.exit_cause is WorkerExitCause.REPLY_LIMIT

    @pytest.mark.parametrize(
        "code", [3, 4, 7], ids=["face-cap", "invalid", "unavailable"]
    )
    def test_preserves_accepted_domain_exit(self, code):
        import sys

        result = mesh_isolation.supervise_result(
            [sys.executable, "-c", f"raise SystemExit({code})"],
            memory_budget=128 * 1024**2,
            timeout_seconds=5,
            accepted_exit_codes=frozenset({0, 3, 4, 7}),
        )

        assert result.returncode == code
        assert result.stats.exit_cause.value == "exited_nonzero"

    def test_keeps_caller_output_for_decoding(self, tmp_path):
        import sys

        output = tmp_path / "result.bin"
        result = mesh_isolation.supervise_result(
            [
                sys.executable,
                "-c",
                "import os; from pathlib import Path; "
                "Path(os.environ['TMPDIR'], 'result.bin').write_bytes(b'native-output')",
            ],
            memory_budget=128 * 1024**2,
            timeout_seconds=5,
            temporary_directory=tmp_path,
        )

        assert result.payload == b""
        assert output.read_bytes() == b"native-output"
        assert tmp_path.is_dir()

    def test_refuses_unaccepted_domain_exit(self):
        import sys

        with pytest.raises(mesh_isolation.MeshWorkerError) as error:
            mesh_isolation.supervise_result(
                [sys.executable, "-c", "raise SystemExit(3)"],
                memory_budget=128 * 1024**2,
                timeout_seconds=5,
            )

        assert error.value.reason is ThumbnailFailureReason.WORKER_FAILED

    def test_abandonment_cleans_caller_output(self, abandoned_caller_output):
        directory, abandon = abandoned_caller_output
        assert (directory / "partial.stl").read_bytes() == b"partial native output"

        remains = abandon()

        assert remains is False

    @pytest.mark.parametrize(
        "codes",
        [
            frozenset(),
            frozenset({-9}),
            frozenset({mesh_isolation.RESOURCE_EXIT}),
            frozenset({True}),
        ],
        ids=["empty", "signal", "bootstrap-resource", "boolean"],
    )
    def test_rejects_invalid_domain_exit_policy(self, codes):
        with pytest.raises(ValueError, match="accepted worker exit codes"):
            mesh_isolation.supervise_result(
                [],
                memory_budget=128 * 1024**2,
                timeout_seconds=5,
                accepted_exit_codes=codes,
            )


class TestPreparedWorkerResult:
    def test_releases_native_permit_before_publication(self, tmp_path, monkeypatch):
        import hashlib
        import os

        from app.modules.media import stl_isolation
        from app.runtime.native_runtime import current_permit

        source = tmp_path / "cube.obj"
        source.write_bytes(b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
        source_sha = hashlib.sha256(source.read_bytes()).hexdigest()
        supervise = mesh_isolation.supervise_result
        permits = []

        def observed(command, **kwargs):
            permit = kwargs["permit"]
            assert current_permit() is permit
            permits.append(permit)
            assert os.fstat(permit.fileno).st_size > 0
            return supervise(command, **kwargs)

        monkeypatch.setattr(mesh_isolation, "supervise_result", observed)
        with stl_isolation.prepare_stl(
            source, file_type="obj", expected_sha256=source_sha, workspace=tmp_path
        ) as prepared:
            assert current_permit() is None
            assert len(permits) == 1
            with pytest.raises(ValueError, match="closed"):
                _ = permits[0].fileno
            assert len(prepared.stream.read()) == prepared.size
            prepared.verify()
            assert prepared.path.exists()
        assert current_permit() is None
        assert not prepared.path.exists()

    def test_does_not_release_a_borrowed_native_permit(self, tmp_path):
        import hashlib
        import os

        from app.modules.media import stl_isolation
        from app.modules.media.native_execution import admission
        from app.runtime.native_admission import Resources
        from app.runtime.native_runtime import current_permit

        source = tmp_path / "borrowed.obj"
        source.write_bytes(b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
        source_sha = hashlib.sha256(source.read_bytes()).hexdigest()
        capacity = Resources(1, mesh_isolation.memory_budget_bytes())
        with admission(capacity, capacity, checkpoint=lambda: None) as parent:
            descriptor = parent.fileno
            with stl_isolation.prepare_stl(
                source, file_type="obj", expected_sha256=source_sha, workspace=tmp_path
            ) as prepared:
                assert current_permit() is parent
                assert os.fstat(descriptor).st_size > 0
                assert len(prepared.stream.read()) == prepared.size
                prepared.verify()
            assert current_permit() is parent
            assert os.fstat(descriptor).st_size > 0
        assert current_permit() is None
        with pytest.raises(ValueError, match="closed"):
            _ = parent.fileno

    def test_refuses_directory_replacement(self, tmp_path, monkeypatch):
        import hashlib
        import shutil

        from app.modules.media.native_budget import GeometryWork, MeshSource

        source = tmp_path / "cube.obj"
        source.write_bytes(b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
        supervise = mesh_isolation.supervise_result

        def replaced(command, **kwargs):
            reply = supervise(command, **kwargs)
            directory = kwargs["temporary_directory"]
            retained = directory.with_name(directory.name + "-retained")
            directory.rename(retained)
            directory.mkdir()
            shutil.copyfile(retained / "mesh.stl", directory / "mesh.stl")
            return reply

        monkeypatch.setattr(mesh_isolation, "supervise_result", replaced)
        spec = {
            "path": str(source),
            "file_type": "obj",
            "expected_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        }

        with pytest.raises(mesh_isolation.MeshWorkerError) as error:
            with mesh_isolation.prepared_worker_result(
                "app.modules.media.stl_worker",
                spec,
                workspace=tmp_path,
                sources=(MeshSource(source, "obj"),),
                work=GeometryWork(),
            ):
                pytest.fail("replacement directory yielded")

        assert error.value.reason is ThumbnailFailureReason.WORKER_FAILED


class TestFreshWorkerDependencies:
    @pytest.fixture(autouse=True)
    def child_application_dependencies(self, tmp_path, monkeypatch, request):
        """An external import refusal affects fresh children, never the parent."""
        blocked = (
            "app.modules.media.mesh_observability",
            "sqlalchemy",
            *getattr(request, "param", ()),
        )
        boundary = tmp_path / "child-import-boundary"
        boundary.mkdir()
        (boundary / "sitecustomize.py").write_text(
            "import importlib.abc\n"
            "import sys\n"
            "class ParentOnlyDependencies(importlib.abc.MetaPathFinder):\n"
            "    def find_spec(self, fullname, path=None, target=None):\n"
            f"        if fullname in {blocked!r}:\n"
            "            raise ImportError('parent_only_application_dependency_in_child')\n"
            "        return None\n"
            "sys.meta_path.insert(0, ParentOnlyDependencies())\n"
        )
        monkeypatch.setenv(
            "PYTHONPATH",
            os.pathsep.join(
                (str(boundary), str(BACKEND_DIR), os.environ.get("PYTHONPATH", ""))
            ),
        )
        monkeypatch.setenv("OPENBLAS_NUM_THREADS", "1")
        monkeypatch.setenv("OMP_NUM_THREADS", "1")
        monkeypatch.setitem(_overlay, "mesh_worker_timeout_seconds", 20)

    @pytest.fixture
    def startup_source(self, tmp_path, file_type):
        mesh = trimesh.creation.box(extents=[10, 20, 30])
        payload = (
            three_mf(meshes={1: mesh})
            if file_type == "3mf"
            else mesh.export(file_type=file_type)
        )
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        source = tmp_path / f"cube.{file_type}"
        source.write_bytes(payload)
        return source

    @pytest.mark.parametrize("file_type", ["stl", "3mf"], ids=["stl", "3mf"])
    def test_preserves_mesh_outputs_without_parent_dependencies(
        self, startup_source, file_type, caplog
    ):
        original = startup_source.read_bytes()
        request = _request(
            startup_source,
            file_type=file_type,
            include_fingerprint=False,
            width=64,
            height=48,
        )
        expected = ThumbnailEngine().generate(request)
        caplog.set_level(logging.INFO, logger="app.modules.media.mesh_observability")
        caplog.clear()

        actual = mesh_isolation.generate(request)

        assert isinstance(actual.geometry_outcome, GeometryReady)
        assert actual.geometry == expected.geometry
        assert actual.geometry == {
            "triangle_count": 12,
            "bbox_x_mm": 10.0,
            "bbox_y_mm": 20.0,
            "bbox_z_mm": 30.0,
            "volume_mm3": 6000.0,
        }
        assert actual.volume == expected.volume == VolumeMeasured(6000.0)
        assert actual.image is not None
        assert actual.image == expected.image
        assert actual.coverage == expected.coverage
        assert actual.failure_reason is None
        assert startup_source.read_bytes() == original
        records = {
            prefix: [
                json.loads(record.getMessage().removeprefix(prefix + " "))
                for record in caplog.records
                if record.getMessage().startswith(prefix + " ")
            ]
            for prefix in ("mesh_admission", "mesh_supervision", "mesh_phases")
        }
        assert len(records["mesh_admission"]) == 1
        assert records["mesh_admission"][0]["outcome"] == "admitted"
        assert len(records["mesh_supervision"]) == 1
        assert records["mesh_supervision"][0]["reply_bytes"] > 0
        assert len(records["mesh_phases"]) == 1
        assert records["mesh_phases"][0]["stages"]
        assert all(
            entry["process_id"] == os.getpid()
            for entries in records.values()
            for entry in entries
        )

    @pytest.mark.parametrize("file_type", ["stl", "obj"])
    @pytest.mark.parametrize(
        "child_application_dependencies",
        [
            (
                "printstash_core.inference",
                "printstash_core.mesh.similarity.descriptors",
                "printstash_core.mesh.similarity.verification",
                "app.modules.media.stl_streaming",
                "app.modules.media.scene_measurements",
            )
        ],
        indirect=True,
        ids=["optional-dependencies-unavailable"],
    )
    def test_preserves_simple_mesh_outputs_without_optional_dependencies(
        self, startup_source, file_type
    ):
        original = startup_source.read_bytes()
        request = _request(
            startup_source,
            file_type=file_type,
            include_fingerprint=False,
            width=64,
            height=48,
        )
        expected = ThumbnailEngine().generate(request)

        actual = mesh_isolation.generate(request)

        assert actual.geometry == expected.geometry
        assert actual.geometry["triangle_count"] == 12
        assert actual.volume == expected.volume == VolumeMeasured(6000.0)
        assert actual.image is not None
        assert actual.image == expected.image
        assert actual.coverage == expected.coverage
        assert actual.fingerprint_result is None
        assert actual.failure_reason is None
        assert startup_source.read_bytes() == original

    @pytest.mark.parametrize("file_type", ["stl", "3mf"], ids=["stl", "3mf"])
    def test_keeps_following_work_available_after_typed_refusal(
        self, startup_source, file_type, tmp_path
    ):
        malformed = tmp_path / "malformed.stl"
        damaged = content.binary_stl(triangles=2) + b"unframed trailing bytes"
        malformed.write_bytes(damaged)
        original = startup_source.read_bytes()

        refused = mesh_isolation.generate(
            _request(malformed, include_fingerprint=False, width=64, height=48)
        )
        following = mesh_isolation.generate(
            _request(
                startup_source,
                file_type=file_type,
                include_fingerprint=False,
                width=64,
                height=48,
            )
        )

        assert refused.geometry_outcome == GeometryRefused(
            ThumbnailFailureReason.INVALID_SOURCE
        )
        assert refused.image is None
        assert refused.failure_reason is ThumbnailFailureReason.INVALID_SOURCE
        assert isinstance(following.geometry_outcome, GeometryReady)
        assert following.volume == VolumeMeasured(6000.0)
        assert following.geometry["triangle_count"] == 12
        assert following.image is not None
        assert following.failure_reason is None
        assert malformed.read_bytes() == damaged
        assert startup_source.read_bytes() == original


class TestComputeStartupPlacement:
    @pytest.mark.parametrize(
        "thumbnail,fingerprint,expected_starts",
        [
            (False, False, 0),
            (True, False, 1),
            (False, True, 1),
        ],
        ids=["metadata-only", "thumbnail", "visual-analysis"],
    )
    def test_warms_render_owner_only_for_visual_work(
        self, tmp_path, monkeypatch, thumbnail, fingerprint, expected_starts
    ):
        from app.runtime.compute import client

        path = tmp_path / "cube.stl"
        path.write_bytes(trimesh.creation.box().export(file_type="stl"))
        starts = []
        monkeypatch.setattr(client, "warm_render", lambda: starts.append(True))
        result = mesh_isolation.generate(
            _request(
                path,
                include_thumbnail=thumbnail,
                include_fingerprint=fingerprint,
                width=64,
                height=48,
            )
        )

        assert len(starts) == expected_starts
        assert result.geometry["triangle_count"] == 12
        assert (result.image is not None) is thumbnail
