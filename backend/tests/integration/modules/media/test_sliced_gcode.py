"""A stored sliced Revision must identify one real plate before dispatch."""

import tempfile
import zipfile
from io import BytesIO
from pathlib import Path
from random import Random

import pytest

from app.core.config import _overlay
from app.core.errors import OperationError
from app.db.models import FileType
from app.modules.media.sliced_gcode import plate_toolpath, selected_plate
from app.modules.media.three_mf_preview import EmbeddedGcodeError, preview_capacity
from app.modules.storage.storage_backend.runtime import get_backend
from tests.fixtures.three_mf_projects import build_sliced_project


@pytest.fixture
def sliced(make_model, make_file):
    content = build_sliced_project(plate_numbers=(2, 10))
    backend = get_backend()
    key = "sliced/part.gcode.3mf"
    backend.write_bytes(content, key)
    return make_file(
        make_model(),
        filename="part.gcode.3mf",
        file_type=FileType.GCODE,
        path=key,
        size_bytes=len(content),
    )


class TestSelectedPlate:
    def test_selects_a_real_plate(self, sliced):
        assert selected_plate(sliced, 10) == 10

    def test_requires_multiplate_selection(self, sliced):
        with pytest.raises(OperationError, match="plate_selection_required"):
            selected_plate(sliced, None)

    def test_refuses_absent_plate(self, sliced):
        with pytest.raises(OperationError, match="embedded_gcode_not_found"):
            selected_plate(sliced, 1)

    def test_resolves_the_only_plate(self, sliced):
        Path(get_backend().direct_path(sliced.path)).write_bytes(
            build_sliced_project(plate_numbers=(10,))
        )
        assert selected_plate(sliced, None) == 10

    def test_refuses_malformed_archive(self, sliced):
        Path(get_backend().direct_path(sliced.path)).write_bytes(b"invalid archive")
        with pytest.raises(OperationError, match="embedded_gcode_malformed"):
            selected_plate(sliced, 2)

    def test_refuses_unsliced_archive(self, sliced):
        Path(get_backend().direct_path(sliced.path)).write_bytes(
            build_sliced_project(plate_numbers=())
        )
        with pytest.raises(OperationError, match="plate_selection_required"):
            selected_plate(sliced, None)

    def test_refuses_a_missing_archive(self, sliced):
        Path(get_backend().direct_path(sliced.path)).unlink()
        with pytest.raises(OperationError, match="file_blob_unavailable"):
            selected_plate(sliced, 2)

    def test_refuses_plate_selection_on_text(self, make_model, make_file):
        file = make_file(make_model(), file_type=FileType.GCODE)
        with pytest.raises(OperationError, match="plate_not_supported"):
            selected_plate(file, 1)

    def test_text_does_not_need_a_plate(self, make_model, make_file):
        file = make_file(make_model(), file_type=FileType.GCODE)
        assert selected_plate(file, None) is None


class TestPlateToolpath:
    def test_extracts_only_selected_plate(self, sliced):
        with get_backend().local_path(sliced.path) as source:
            with plate_toolpath(source, 10) as path:
                content = path.read_text()
                assert "plate 10\n" in content
                assert "plate 2\n" not in content
                assert path.suffix == ".gcode"
            assert not path.exists()

    def test_cleans_up_after_a_transport_failure(self, sliced):
        paths: list[Path] = []
        with get_backend().local_path(sliced.path) as source:
            with pytest.raises(OSError, match="transport"):
                with plate_toolpath(source, 2) as path:
                    paths.append(path)
                    raise OSError("transport")
        assert not paths[0].exists()

    def test_obeys_decompression_limit(self, sliced, monkeypatch):
        monkeypatch.setitem(_overlay, "three_mf_preview_max_uncompressed_mb", 0.000001)
        with get_backend().local_path(sliced.path) as source:
            with pytest.raises(EmbeddedGcodeError, match="embedded_gcode_too_large"):
                with plate_toolpath(source, 2):
                    pytest.fail("Oversized plate was exposed")

    @pytest.mark.parametrize("size", [0, 1, 512 * 1024 + 17, 1024 * 1024])
    def test_copies_plate_bytes(self, tmp_path, monkeypatch, size):
        monkeypatch.setitem(_overlay, "three_mf_preview_max_uncompressed_mb", 1)
        source = tmp_path / "sliced.3mf"
        content = Random(42).randbytes(size)
        with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("Metadata/plate_7.gcode", content)
        with plate_toolpath(source, 7) as path:
            assert path.name == "plate_7.gcode"
            assert path.read_bytes() == content

    def test_releases_capacity_before_transfer(self, sliced, monkeypatch):
        monkeypatch.setitem(_overlay, "three_mf_preview_max_concurrent", 1)
        with get_backend().local_path(sliced.path) as source:
            with plate_toolpath(source, 2) as path, preview_capacity():
                assert path.is_file()

    def test_refuses_busy_extraction(self, sliced, monkeypatch):
        monkeypatch.setitem(_overlay, "three_mf_preview_max_concurrent", 1)
        with get_backend().local_path(sliced.path) as source, preview_capacity():
            with pytest.raises(EmbeddedGcodeError, match="embedded_gcode_busy"):
                with plate_toolpath(source, 2):
                    pytest.fail("Busy extraction was admitted")

    def test_discards_corrupt_plate(self, tmp_path, monkeypatch):
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
        monkeypatch.setitem(_overlay, "three_mf_preview_max_concurrent", 1)
        source = tmp_path / "sliced.3mf"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("Metadata/plate_2.gcode", b"x" * (512 * 1024) + b"END")
        source.write_bytes(source.read_bytes().replace(b"END", b"BAD", 1))
        with pytest.raises(EmbeddedGcodeError, match="embedded_gcode_malformed"):
            with plate_toolpath(source, 2):
                pytest.fail("Corrupt plate was exposed")
        with preview_capacity():
            assert list(tmp_path.iterdir()) == [source]

    def test_preserves_write_error(self, sliced, monkeypatch):
        monkeypatch.setitem(_overlay, "three_mf_preview_max_concurrent", 1)
        original_open = Path.open

        def fail_write(chunk):
            raise OSError("disk full")

        def fail_destination(path, mode="r", *args, **kwargs):
            stream = original_open(path, mode, *args, **kwargs)
            if path.name == "plate_2.gcode" and mode == "wb":
                monkeypatch.setattr(stream, "write", fail_write)
            return stream

        with get_backend().local_path(sliced.path) as source:
            monkeypatch.setattr(Path, "open", fail_destination)
            with pytest.raises(OSError, match="disk full"):
                with plate_toolpath(source, 2):
                    pytest.fail("Failed copy was exposed")
            with preview_capacity():
                assert source.is_file()

    def test_streams_bounded_reads(self, tmp_path, monkeypatch):
        source = tmp_path / "sliced.3mf"
        content = Random(42).randbytes(1024 * 1024)
        with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("Metadata/plate_2.gcode", content)
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
        read = zipfile.ZipExtFile.read

        def bounded_read(stream, n=-1):
            assert 0 < n <= 256 * 1024
            if stream.tell() >= len(content) // 2:
                (target,) = tmp_path.glob("*/plate_2.gcode")
                assert target.stat().st_size > 0
            return read(stream, n)

        monkeypatch.setattr(zipfile.ZipExtFile, "read", bounded_read)
        with plate_toolpath(source, 2) as path:
            assert path.read_bytes() == content

    @pytest.mark.parametrize(
        ("length", "code"),
        [
            (1024 * 1024 + 1, "embedded_gcode_too_large"),
            (1, "embedded_gcode_malformed"),
        ],
    )
    def test_refuses_wrong_stream_size(self, sliced, monkeypatch, length, code):
        monkeypatch.setitem(_overlay, "three_mf_preview_max_uncompressed_mb", 1)
        data = BytesIO(b"x" * length)
        with get_backend().local_path(sliced.path) as source:
            monkeypatch.setattr(
                zipfile.ZipExtFile, "read", lambda stream, n: data.read(n)
            )
            with pytest.raises(EmbeddedGcodeError, match=code):
                with plate_toolpath(source, 2):
                    pytest.fail("Incorrectly sized plate was exposed")
