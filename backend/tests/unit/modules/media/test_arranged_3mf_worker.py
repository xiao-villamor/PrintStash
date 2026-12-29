"""The arranged 3MF worker replies with bounds or one package frame."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

from app.modules.media import arranged_3mf, arranged_3mf_worker, native_packages
from app.modules.media.arranged_3mf import ArrangedPart, MeshBounds, MeshInput
from app.modules.media.canonical_3mf import SourceFormat
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError
from app.modules.media.stl_isolation import FAILURE_MAGIC, STLManifest, encode_manifest

SOURCE = b"solid source\nendsolid source\n"
OUTPUT = b"arranged package"
UNIT_CUBE = MeshBounds((0.0, 0.0, 0.0), (1.0, 1.0, 1.0))


@pytest.fixture(autouse=True)
def _memory_ceiling(monkeypatch):
    monkeypatch.setattr(native_packages, "worker_memory_bytes", lambda: 1 << 30)


@pytest.fixture
def source(tmp_path: Path) -> MeshInput:
    path = tmp_path / "source.stl"
    path.write_bytes(SOURCE)
    return MeshInput(path, SourceFormat.STL, hashlib.sha256(SOURCE).hexdigest())


@pytest.fixture
def reply(monkeypatch, tmp_path: Path):
    """Run one request in this process and return what it wrote to stdout."""

    def run(request: dict) -> bytes:
        output = tmp_path / "output"
        output.mkdir()
        request_file = tmp_path / "request.json"
        request_file.write_text(json.dumps(request))
        measuring = "measure" in request
        step = arranged_3mf.MEASURE if measuring else arranged_3mf.PACKAGE
        spec = {
            "overrides": {},
            step: str(request_file),
            "output_directory": str(output),
        }
        frame = tmp_path / "frame"
        with frame.open("wb") as stdout:
            monkeypatch.setattr(sys, "stdout", stdout)
            assert arranged_3mf_worker.main([json.dumps(spec)]) == 0
        return frame.read_bytes()

    return run


def _parts(source: MeshInput) -> dict:
    copy = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]]
    return {
        "parts": [{"source": source.as_spec(), "name": "Leg", "copies": [copy]}],
        "max_output_bytes": 1024,
    }


def _failure(reason: ThumbnailFailureReason) -> bytes:
    return FAILURE_MAGIC + reason.value.encode("ascii")


class TestMeasure:
    def test_one_refused_source_leaves_the_others_measured(
        self, monkeypatch, source, reply
    ):
        monkeypatch.setattr(arranged_3mf, "bounds", lambda *_args, **_limits: UNIT_CUBE)
        missing = MeshInput(source.path.with_name("gone.stl"), SourceFormat.STL, "0")

        measured = json.loads(reply({"measure": [missing.as_spec(), source.as_spec()]}))

        assert measured == [
            {"reason": "storage"},
            {"minimum": [0, 0, 0], "maximum": [1, 1, 1]},
        ]

    def test_refuses_a_source_that_is_not_the_recorded_one(self, source, reply):
        other = MeshInput(source.path, SourceFormat.STL, "0" * 64)

        measured = json.loads(reply({"measure": [other.as_spec()]}))

        assert measured == [{"reason": "source_changed"}]


class TestWrite:
    def test_reports_the_written_package(self, monkeypatch, source, reply):
        written: list[ArrangedPart] = []

        def write(destination, parts, **_limits):
            written.extend(parts)
            destination.write_bytes(OUTPUT)

        monkeypatch.setattr(arranged_3mf, "write", write)

        frame = reply(_parts(source))

        assert frame == encode_manifest(
            STLManifest(len(OUTPUT), hashlib.sha256(OUTPUT).hexdigest())
        )
        assert [(part.source, part.name) for part in written] == [(source, "Leg")]

    def test_reports_a_native_refusal(self, monkeypatch, source, reply):
        def refuse(*_args, **_limits):
            raise MeshWorkerError(ThumbnailFailureReason.RESOURCE_LIMIT)

        monkeypatch.setattr(arranged_3mf, "write", refuse)

        assert reply(_parts(source)) == _failure(ThumbnailFailureReason.RESOURCE_LIMIT)

    def test_refuses_a_changed_source(self, source, reply):
        source.path.write_bytes(SOURCE + b"changed\n")

        assert reply(_parts(source)) == _failure(ThumbnailFailureReason.SOURCE_CHANGED)

    def test_reports_a_missing_package_as_storage(self, monkeypatch, source, reply):
        monkeypatch.setattr(arranged_3mf, "write", lambda *_args, **_limits: None)

        assert reply(_parts(source)) == _failure(ThumbnailFailureReason.STORAGE)
