"""Shared frame contract for the disposable conversion workers."""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from app.modules.media import native_packages
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError
from app.modules.media.stl_isolation import STLManifest, encode_manifest

SOURCE = b"solid source\nendsolid source\n"
OUTPUT = b"converted package"


def _frame(
    monkeypatch, tmp_path: Path, main: Callable[[list[str]], int], spec
) -> bytes:
    """Run a worker in this process with its stdout pointed at a file."""
    frame = tmp_path / "frame"
    with frame.open("wb") as stdout:
        monkeypatch.setattr(sys, "stdout", stdout)
        assert main([json.dumps({"overrides": {}, **spec})]) == 0
    return frame.read_bytes()


def _source(tmp_path: Path) -> Path:
    path = tmp_path / "source.stl"
    path.write_bytes(SOURCE)
    return path


def _spec(path: Path, tmp_path: Path, **extra) -> dict:
    output = tmp_path / "output"
    output.mkdir(exist_ok=True)
    return {
        "path": str(path),
        "expected_sha256": hashlib.sha256(SOURCE).hexdigest(),
        "output_directory": str(output),
        "max_output_bytes": 1024,
        **extra,
    }


def _write(destination: Path) -> None:
    destination.write_bytes(OUTPUT)


def _change(source: Path) -> None:
    source.write_bytes(SOURCE + b"appended while converting\n")


class WorkerFrameContract:
    """Each worker reports its output, or one refusal, as a single stdout frame."""

    run: Callable[[list[str]], int]
    owner: object
    attribute: str
    output_name: str
    extra: dict[str, str]

    def failure(self, reason: ThumbnailFailureReason) -> bytes:
        raise NotImplementedError

    @pytest.fixture(autouse=True)
    def _memory_ceiling(self, monkeypatch):
        # The real ceiling exists only inside a capped worker process.
        monkeypatch.setattr(native_packages, "worker_memory_bytes", lambda: 1 << 30)

    def test_reports_the_written_output(self, monkeypatch, tmp_path):
        path = _source(tmp_path)
        monkeypatch.setattr(
            self.owner,
            self.attribute,
            lambda _path, _kind, destination, **_: _write(destination),
        )

        frame = _frame(
            monkeypatch, tmp_path, self.run, _spec(path, tmp_path, **self.extra)
        )

        assert frame == encode_manifest(
            STLManifest(len(OUTPUT), hashlib.sha256(OUTPUT).hexdigest())
        )
        assert (tmp_path / "output" / self.output_name).read_bytes() == OUTPUT

    def test_reports_an_unreadable_source_as_storage(self, monkeypatch, tmp_path):
        spec = _spec(tmp_path / "missing.stl", tmp_path, **self.extra)

        frame = _frame(monkeypatch, tmp_path, self.run, spec)

        assert frame == self.failure(ThumbnailFailureReason.STORAGE)

    def test_refuses_a_source_that_is_not_the_reviewed_one(self, monkeypatch, tmp_path):
        spec = {
            **_spec(_source(tmp_path), tmp_path, **self.extra),
            "expected_sha256": "0" * 64,
        }

        frame = _frame(monkeypatch, tmp_path, self.run, spec)

        assert frame == self.failure(ThumbnailFailureReason.SOURCE_CHANGED)

    def test_reports_a_missing_output_as_storage(self, monkeypatch, tmp_path):
        path = _source(tmp_path)
        monkeypatch.setattr(self.owner, self.attribute, lambda *_args, **_kwargs: None)

        frame = _frame(
            monkeypatch, tmp_path, self.run, _spec(path, tmp_path, **self.extra)
        )

        assert frame == self.failure(ThumbnailFailureReason.STORAGE)

    def test_refuses_a_source_changed_during_conversion(self, monkeypatch, tmp_path):
        path = _source(tmp_path)

        def convert(source, _kind, destination, **_kwargs):
            _write(destination)
            _change(source)

        monkeypatch.setattr(self.owner, self.attribute, convert)

        frame = _frame(
            monkeypatch, tmp_path, self.run, _spec(path, tmp_path, **self.extra)
        )

        assert frame == self.failure(ThumbnailFailureReason.SOURCE_CHANGED)

    def test_reports_a_native_refusal(self, monkeypatch, tmp_path):
        path = _source(tmp_path)

        def refuse(*_args, **_kwargs):
            raise MeshWorkerError(ThumbnailFailureReason.RESOURCE_LIMIT)

        monkeypatch.setattr(self.owner, self.attribute, refuse)

        frame = _frame(
            monkeypatch, tmp_path, self.run, _spec(path, tmp_path, **self.extra)
        )

        assert frame == self.failure(ThumbnailFailureReason.RESOURCE_LIMIT)
