"""The viewer mesh worker reports its encoding or one refusal as a frame.

The encoder is optional native code, so a stand-in answers for it here. What
these tests hold is the worker's side: what it hands over, how it maps each
refusal, and that it never reports a mesh for bytes it was not asked about.
"""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.modules.media import viewer_mesh, viewer_mesh_worker
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.stl_isolation import (
    FAILURE_MAGIC,
    STLManifest,
    encode_manifest,
)
from app.modules.media.three_mf_viewer_color import STL_COLOR_PREFIX
from tests.unit.modules.media._worker_frames import _frame

ENCODED = b"encoded viewer mesh"
CORNERS = (0.0, 0.0, 0.0, 10.0, 0.0, 0.0, 0.0, 10.0, 0.0)


def _stl(corners: tuple[float, ...] = CORNERS) -> bytes:
    header = (STL_COLOR_PREFIX + b"\xe5\x30\x42").ljust(80, b"\0")
    facet = struct.pack("<12fH", 0.0, 0.0, 1.0, *corners, 0)
    return header + struct.pack("<I", 1) + facet


def _failure(reason: ThumbnailFailureReason) -> bytes:
    return FAILURE_MAGIC + reason.value.encode("ascii")


@pytest.fixture
def encoder(monkeypatch):
    """Install a stand-in for the native module; a test picks its behaviour."""

    def install(encode) -> None:
        native = SimpleNamespace(encode_viewer_mesh=encode)
        monkeypatch.setattr(viewer_mesh.ENCODER, "module", lambda: native)

    return install


@pytest.fixture
def report(monkeypatch, tmp_path):
    """Run the worker over one STL and return the frame it wrote."""
    path = tmp_path / "source.stl"
    path.write_bytes(_stl())
    (tmp_path / "output").mkdir()

    def run(source: Path = path, payload: bytes | None = None, **overrides) -> bytes:
        if payload is not None:
            source.write_bytes(payload)
        reviewed = path.read_bytes()
        spec = {
            "path": str(source),
            "expected_sha256": hashlib.sha256(reviewed).hexdigest(),
            "output_directory": str(tmp_path / "output"),
            **overrides,
        }
        return _frame(monkeypatch, tmp_path, viewer_mesh_worker.main, spec)

    return run


class TestEncoding:
    def test_reports_the_written_mesh(self, encoder, report, tmp_path):
        encoder(lambda _triangles, _color: ENCODED)

        assert report() == encode_manifest(
            STLManifest(len(ENCODED), hashlib.sha256(ENCODED).hexdigest())
        )
        written = tmp_path / "output" / viewer_mesh.OUTPUT_NAME
        assert written.read_bytes() == ENCODED

    def test_hands_the_encoder_the_geometry_in_its_colour(self, encoder, report):
        handed = []

        def encode(triangles, color):
            handed.append((triangles.reshape(-1).tolist(), triangles.dtype, color))
            return ENCODED

        encoder(encode)
        report()

        assert handed == [(list(CORNERS), "float32", (0xE5, 0x30, 0x42))]


class TestRefusal:
    def test_reports_a_server_built_without_the_encoder(self, monkeypatch, report):
        monkeypatch.setattr(viewer_mesh.ENCODER, "module", lambda: None)

        assert report() == _failure(ThumbnailFailureReason.UNSUPPORTED_CAPABILITY)

    def test_reports_an_unparsable_source(self, encoder, report):
        encoder(lambda _triangles, _color: ENCODED)

        assert report(payload=b"not a mesh") == _failure(
            ThumbnailFailureReason.INVALID_SOURCE
        )

    @pytest.mark.parametrize(
        ("refusal", "reason"),
        [
            ("no_geometry", ThumbnailFailureReason.NO_GEOMETRY),
            ("invalid_shape", ThumbnailFailureReason.RESOURCE_LIMIT),
            ("non_finite", ThumbnailFailureReason.INVALID_SOURCE),
            ("something new", ThumbnailFailureReason.WORKER_FAILED),
        ],
    )
    def test_maps_each_encoder_refusal(self, encoder, report, refusal, reason):
        def refuse(_triangles, _color):
            raise ValueError(refusal)

        encoder(refuse)

        assert report() == _failure(reason)

    def test_refuses_a_mesh_over_the_limit(
        self, monkeypatch, encoder, report, tmp_path
    ):
        # The source has to stay under the same limit, so only the mesh exceeds it.
        limit = len(_stl())
        monkeypatch.setattr(viewer_mesh_worker, "MAX_VIEWER_MESH_BYTES", limit)
        encoder(lambda _triangles, _color: b"x" * (limit + 1))

        assert report() == _failure(ThumbnailFailureReason.RESOURCE_LIMIT)
        assert not (tmp_path / "output" / viewer_mesh.OUTPUT_NAME).exists()


class TestSourceCustody:
    def test_reports_a_missing_source_as_storage(self, report, tmp_path):
        frame = report(source=tmp_path / "missing.stl")

        assert frame == _failure(ThumbnailFailureReason.STORAGE)

    def test_refuses_a_source_that_is_not_the_reviewed_one(self, report):
        frame = report(expected_sha256="0" * 64)

        assert frame == _failure(ThumbnailFailureReason.SOURCE_CHANGED)

    def test_refuses_a_source_changed_during_encoding(self, encoder, report, tmp_path):
        def encode(_triangles, _color):
            (tmp_path / "source.stl").write_bytes(_stl() + b"appended")
            return ENCODED

        encoder(encode)

        assert report() == _failure(ThumbnailFailureReason.SOURCE_CHANGED)

    def test_reports_a_source_removed_during_encoding(self, encoder, report, tmp_path):
        def encode(_triangles, _color):
            (tmp_path / "source.stl").unlink()
            return ENCODED

        encoder(encode)

        # The colour is read before the encoder runs, so only the last check sees it.
        assert report() == _failure(ThumbnailFailureReason.STORAGE)
