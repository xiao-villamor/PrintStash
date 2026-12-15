"""The mesh worker writes requested basic outputs before its terminal frame."""

from __future__ import annotations

import io
import json

import pytest
from PIL import Image
from printstash_core.mesh.measurements import VolumeUnavailable, VolumeUnavailableCause

from app.core.config import _overlay
from app.modules.media import mesh_worker
from tests.factories import content


@pytest.fixture
def run_worker(tmp_path, monkeypatch):
    source = tmp_path / "cube.stl"
    source.write_bytes(content.binary_stl())
    destination = tmp_path / "reply"

    def execute(**overrides):
        spec = {
            "overrides": {},
            "path": str(source),
            "staging": None,
            "file_type": "stl",
            "width": None,
            "height": None,
            "include_geometry": True,
            "include_thumbnail": True,
            "check_embedded_3mf_preview": True,
            "include_fingerprint": False,
            "triangle_cap": 2_000_000,
            "output_format": "WEBP",
            "reason": "derivative",
            # The supervisor always says whether this pass renders views.
            "views": None,
        }
        spec.update(overrides)
        # An owned descriptor stands in for stdout; main still duplicates and
        # redirects it itself, exactly as in the actual child process.
        with destination.open("w") as output:
            with monkeypatch.context() as patch:
                patch.setattr(mesh_worker.sys, "stdout", output)
                status = mesh_worker.main([json.dumps(spec)])
        return status, destination.read_bytes()

    return execute


class TestMain:
    @pytest.mark.parametrize("job_priority", ["interactive", "backfill"], ids=str)
    def test_derivative_frames_use_batchable_compute_dispatch(
        self, run_worker, monkeypatch, job_priority
    ):
        import struct

        from app.core.work_priority import WorkPriority, priority_scope
        from app.modules.media import compute_render
        from app.runtime.compute.protocol import Priority

        observed = []
        monkeypatch.setattr(compute_render.client, "available", lambda **kw: True)

        def exchange(request, body, **kw):
            observed.append((request.priority, bool(body)))
            return (
                b"\x01"
                + struct.pack("!III", 16, 12, 1)
                + bytes([20, 40, 60, 255]) * 192
            )

        monkeypatch.setattr(compute_render.client, "exchange_render", exchange)
        with priority_scope(WorkPriority(job_priority)):
            status, reply = run_worker(width=16, height=12)

        from pathlib import Path

        from app.modules.media.mesh_contracts import ThumbnailRequest
        from app.modules.media.mesh_protocol import FrameDecoder, ThumbnailOutput

        decoder = FrameDecoder(ThumbnailRequest(Path("cube.stl"), width=16, height=12))
        frames = list(decoder.feed(reply))
        decoder.finish()
        thumbnail = next(
            frame for frame in frames if isinstance(frame, ThumbnailOutput)
        )
        assert status == 0
        assert thumbnail.image is not None
        assert observed == [(Priority.BACKGROUND, True)]

    def test_writes_requested_basics_before_terminal_frame(self, run_worker):
        from pathlib import Path

        from app.modules.media.mesh_contracts import ThumbnailRequest
        from app.modules.media.mesh_protocol import (
            FingerprintFinal,
            FrameDecoder,
            GeometryOutput,
            ThumbnailOutput,
        )

        status, reply = run_worker()
        decoder = FrameDecoder(ThumbnailRequest(Path("source.stl")))
        frames = list(decoder.feed(reply))
        final = decoder.finish()

        assert status == 0
        assert tuple(type(frame) for frame in frames) == (
            GeometryOutput,
            ThumbnailOutput,
            FingerprintFinal,
        )
        assert frames[0].geometry["triangle_count"] == 12
        assert frames[0].volume == VolumeUnavailable(
            VolumeUnavailableCause.NOT_WATERTIGHT
        )
        assert frames[1].image is not None
        assert final is frames[2]
        assert final.fingerprint is None

    def test_adopts_the_parents_runtime_overrides_before_reading_a_setting(
        self, run_worker, monkeypatch
    ):
        # Registering the key first makes monkeypatch restore the shared overlay
        # after main() has written to it.
        monkeypatch.setitem(_overlay, "model_thumbnail_width", 640)

        status, reply = run_worker(overrides={"model_thumbnail_width": 320})

        assert status == 0
        from pathlib import Path

        from app.modules.media.mesh_contracts import ThumbnailRequest
        from app.modules.media.mesh_protocol import FrameDecoder, ThumbnailOutput

        decoder = FrameDecoder(ThumbnailRequest(Path("source.stl"), width=320))
        frames = list(decoder.feed(reply))
        decoder.finish()
        image = next(
            frame.image for frame in frames if isinstance(frame, ThumbnailOutput)
        )
        assert image is not None
        with Image.open(io.BytesIO(image)) as decoded:
            assert decoded.size == (320, 240)


def _load_reader(reply: bytes, path):
    from app.modules.media.mesh_contracts import ThumbnailRequest
    from app.modules.media.mesh_protocol import FrameDecoder
    from app.modules.media.mesh_telemetry import MeshPhase

    decoder = FrameDecoder(
        ThumbnailRequest(path, file_type="3mf", include_thumbnail=False)
    )
    list(decoder.feed(reply))
    final = decoder.finish()
    (load,) = (stage for stage in final.phase_stats if stage.phase is MeshPhase.LOAD)
    return load.reader


class TestAdmittedThreeMFPreflight:
    """The supervisor's admission answer reaches the worker's 3MF reader."""

    @pytest.fixture
    def package(self, tmp_path):
        from tests.factories.geometry import three_mf

        path = tmp_path / "part.3mf"
        path.write_bytes(three_mf(unit="inch"))
        return path

    def _admitted(self, path):
        from app.modules.media import three_mf_bounds, three_mf_native

        measured = three_mf_bounds.bounds(
            path,
            face_cap=2_000_000,
            max_model_bytes=three_mf_native.max_model_bytes(),
            wall_seconds=60.0,
            cpu_seconds=60.0,
        )
        assert measured is not None and measured.preflight is not None
        return measured.preflight.encode()

    def _spec(self, path, **extra):
        return {
            "path": str(path),
            "file_type": "3mf",
            "include_thumbnail": False,
            "check_embedded_3mf_preview": False,
            **extra,
        }

    def test_reads_with_the_answer_instead_of_scanning(
        self, run_worker, package, monkeypatch
    ):
        from app.modules.media import three_mf_native
        from app.modules.media.mesh_telemetry import NativePreflight, ThreeMFReader

        admitted = self._admitted(package)

        def scanned(_path):
            raise AssertionError("the worker scanned a package admission proved")

        monkeypatch.setattr(three_mf_native, "_preflight", scanned)

        status, reply = run_worker(**self._spec(package, three_mf_preflight=admitted))

        reader = _load_reader(reply, package)
        assert status == 0
        assert (reader.reader, reader.preflight) == (
            ThreeMFReader.LIB3MF,
            NativePreflight.ADMISSION,
        )

    def test_produces_the_geometry_of_its_own_scan(self, run_worker, package):
        from app.modules.media.mesh_protocol import FrameDecoder, GeometryOutput

        def geometry(reply):
            from app.modules.media.mesh_contracts import ThumbnailRequest

            decoder = FrameDecoder(
                ThumbnailRequest(package, file_type="3mf", include_thumbnail=False)
            )
            frames = list(decoder.feed(reply))
            decoder.finish()
            (output,) = (f for f in frames if isinstance(f, GeometryOutput))
            return output.geometry, output.volume

        _status, scanned = run_worker(**self._spec(package))
        _status, admitted = run_worker(
            **self._spec(package, three_mf_preflight=self._admitted(package))
        )

        assert geometry(admitted) == geometry(scanned)
        assert geometry(admitted)[0]["triangle_count"] == 4

    def test_scans_without_an_answer(self, run_worker, package):
        from app.modules.media.mesh_telemetry import NativePreflight

        _status, reply = run_worker(**self._spec(package))

        assert _load_reader(reply, package).preflight is NativePreflight.WORKER

    def test_scans_a_package_changed_after_admission(self, run_worker, package):
        from app.modules.media.mesh_telemetry import NativePreflight
        from tests.factories.geometry import three_mf

        admitted = self._admitted(package)
        package.write_bytes(three_mf(unit="millimeter"))

        _status, reply = run_worker(**self._spec(package, three_mf_preflight=admitted))

        assert _load_reader(reply, package).preflight is NativePreflight.WORKER

    def test_refuses_a_malformed_answer(self, run_worker, package):
        admitted = {**self._admitted(package), "unit": "parsec"}

        with pytest.raises(ValueError, match="admitted preflight"):
            run_worker(**self._spec(package, three_mf_preflight=admitted))
