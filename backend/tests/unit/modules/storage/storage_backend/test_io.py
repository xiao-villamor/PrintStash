"""Local streams publish whole or not at all, and files skip the upload spool."""

from io import BytesIO
from pathlib import Path

import pytest

from app.core import cancellation
from app.modules.storage.storage_backend.io import (
    _copy_stream_create_only,
    file_backed_size,
)


class TestCopyStream:
    def test_withdrawal_cleans_staged_download(self, tmp_path, monkeypatch):
        now = [0.0]
        monkeypatch.setattr(cancellation.time, "monotonic", lambda: now[0])

        class WithdrawnStream(BytesIO):
            def read(self, size=-1):
                data = super().read(size)
                now[0] += 1
                return data

        destination = tmp_path / "copy.stl"
        source = WithdrawnStream(bytes(3 * 1024**2))
        with cancellation.cancellation_scope(lambda: now[0] >= 1):
            with pytest.raises(cancellation.OperationCancelled):
                _copy_stream_create_only(source, destination)
        assert list(tmp_path.iterdir()) == []


class TestFileBackedSize:
    def test_measures_what_is_left_of_a_file(self, tmp_path: Path) -> None:
        staged = tmp_path / "staged.bin"
        staged.write_bytes(b"0123456789")
        with staged.open("rb") as handle:
            handle.seek(4)

            assert file_backed_size(handle) == 6

    def test_has_no_size_for_an_in_memory_stream(self) -> None:
        assert file_backed_size(BytesIO(b"payload")) is None
