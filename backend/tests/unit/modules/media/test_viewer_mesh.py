"""What the compact viewer mesh takes from its STL, and which output it trusts.

A converted 3MF writes its colour into the binary STL header; anything else,
including text that merely starts with the same words, carries no colour. The
worker is another process, so its mesh is published only when the bytes match
the manifest it reported.
"""

from __future__ import annotations

import hashlib
import struct
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.modules.media import mesh_isolation, viewer_mesh
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError
from app.modules.media.stl_isolation import (
    FileIdentity,
    PreparedSTL,
    STLManifest,
    encode_manifest,
)
from app.modules.media.three_mf_viewer_color import STL_COLOR_PREFIX
from app.modules.media.viewer_mesh import embedded_color

MESH = b"encoded viewer mesh"
TRIANGLE = struct.pack("<12fH", *([0.0] * 12), 0)


def binary_stl(header: bytes, triangles: int, *, extra: bytes = b"") -> bytes:
    return (
        header.ljust(80, b"\0")
        + struct.pack("<I", triangles)
        + TRIANGLE * triangles
        + extra
    )


class TestEmbeddedColor:
    def test_reads_the_colour_a_converted_project_wrote(self, tmp_path):
        path = tmp_path / "mesh.stl"
        path.write_bytes(binary_stl(STL_COLOR_PREFIX + b"\xe5\x30\x42", 2))

        assert embedded_color(path) == (0xE5, 0x30, 0x42)

    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param(binary_stl(b"plain binary", 1), id="other header"),
            pytest.param(
                binary_stl(STL_COLOR_PREFIX + b"\x01\x02\x03", 1, extra=b"x"),
                id="size disagrees with the triangle count",
            ),
            pytest.param(
                STL_COLOR_PREFIX + b"\x01\x02\x03", id="shorter than a header"
            ),
            pytest.param(b"", id="empty"),
        ],
    )
    def test_carries_no_colour_otherwise(self, tmp_path, payload):
        path = tmp_path / "mesh.stl"
        path.write_bytes(payload)

        assert embedded_color(path) is None


@pytest.fixture
def stl(tmp_path):
    path = tmp_path / "mesh.stl"
    path.write_bytes(binary_stl(b"plain binary", 1))
    with path.open("rb") as stream:
        identity = FileIdentity.of(path.stat())
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        yield PreparedSTL(path, identity.size, digest, stream, identity, path, identity)


@pytest.fixture
def worker(monkeypatch, tmp_path):
    """Answer for the disposable worker with a manifest and the file it left."""
    monkeypatch.setattr(viewer_mesh.ENCODER, "module", lambda: SimpleNamespace())

    def answer(manifest: STLManifest) -> None:
        @contextmanager
        def result(_module, _spec, **_kwargs):
            (tmp_path / viewer_mesh.OUTPUT_NAME).write_bytes(MESH)
            yield SimpleNamespace(payload=encode_manifest(manifest)), tmp_path

        monkeypatch.setattr(mesh_isolation, "prepared_worker_result", result)

    return answer


def refusal(stl: PreparedSTL, workspace) -> ThumbnailFailureReason:
    with pytest.raises(MeshWorkerError) as refused:
        with viewer_mesh.prepare_viewer_mesh(stl, workspace=workspace):
            pytest.fail("an unverified mesh was handed over")
    return refused.value.reason


class TestPrepareViewerMesh:
    def test_hands_over_the_verified_mesh(self, stl, worker, tmp_path):
        digest = hashlib.sha256(MESH).hexdigest()
        worker(STLManifest(len(MESH), digest))

        with viewer_mesh.prepare_viewer_mesh(stl, workspace=tmp_path) as mesh:
            assert (mesh.size, mesh.sha256) == (len(MESH), digest)
            assert mesh.stream.read() == MESH

    def test_refuses_without_the_encoder(self, monkeypatch, stl, tmp_path):
        monkeypatch.setattr(viewer_mesh.ENCODER, "module", lambda: None)

        assert refusal(stl, tmp_path) is ThumbnailFailureReason.UNSUPPORTED_CAPABILITY

    def test_refuses_a_mesh_reported_over_the_limit(self, stl, worker, tmp_path):
        worker(STLManifest(viewer_mesh.MAX_VIEWER_MESH_BYTES + 1, "0" * 64))

        assert refusal(stl, tmp_path) is ThumbnailFailureReason.RESOURCE_LIMIT

    @pytest.mark.parametrize(
        "manifest",
        [
            pytest.param(STLManifest(len(MESH), "0" * 64), id="other bytes"),
            pytest.param(
                STLManifest(len(MESH) + 1, hashlib.sha256(MESH).hexdigest()),
                id="other size",
            ),
        ],
    )
    def test_refuses_a_mesh_that_is_not_the_reported_one(
        self, stl, worker, tmp_path, manifest
    ):
        worker(manifest)

        assert refusal(stl, tmp_path) is ThumbnailFailureReason.WORKER_FAILED
