"""The native canonical 3MF writer as the conversion worker calls it."""

from __future__ import annotations

import zipfile

import pytest

from app.modules.media import canonical_3mf
from app.modules.media.canonical_3mf import SourceFormat
from app.modules.media.mesh_contracts import ThumbnailFailureReason
from app.modules.media.mesh_isolation import MeshWorkerError
from tests.paths import TESTDATA_DIR

CUBE = TESTDATA_DIR / "Calibration Cube.stl"
LIMITS = {
    "max_faces": 2_000_000,
    "max_xml_bytes": 256 << 20,
    "max_memory_bytes": 256 << 20,
    "timeout_seconds": 60.0,
}

pytestmark = pytest.mark.usefixtures("canonical_3mf_writer")


class TestWrite:
    def test_writes_a_package_within_its_output_limit(self, tmp_path):
        destination = tmp_path / "cube.3mf"

        canonical_3mf.write(
            CUBE,
            SourceFormat.STL,
            destination,
            max_output_bytes=canonical_3mf.output_limit(CUBE.stat().st_size),
            **LIMITS,
        )

        assert zipfile.ZipFile(destination).testzip() is None

    def test_refuses_to_pass_its_output_limit(self, tmp_path):
        destination = tmp_path / "cube.3mf"

        with pytest.raises(MeshWorkerError) as refused:
            canonical_3mf.write(
                CUBE, SourceFormat.STL, destination, max_output_bytes=512, **LIMITS
            )

        assert refused.value.reason is ThumbnailFailureReason.RESOURCE_LIMIT
        assert not destination.exists()

    def test_refuses_a_memory_ceiling_below_the_mesh(self, tmp_path):
        destination = tmp_path / "cube.3mf"

        with pytest.raises(MeshWorkerError) as refused:
            canonical_3mf.write(
                CUBE,
                SourceFormat.STL,
                destination,
                max_output_bytes=1 << 20,
                **{**LIMITS, "max_memory_bytes": 1024},
            )

        assert refused.value.reason is ThumbnailFailureReason.RESOURCE_LIMIT
        assert not destination.exists()

    def test_never_replaces_an_existing_file(self, tmp_path):
        destination = tmp_path / "cube.3mf"
        destination.write_bytes(b"kept")

        with pytest.raises(MeshWorkerError) as refused:
            canonical_3mf.write(
                CUBE, SourceFormat.STL, destination, max_output_bytes=1 << 20, **LIMITS
            )

        assert refused.value.reason is ThumbnailFailureReason.STORAGE
        assert destination.read_bytes() == b"kept"
