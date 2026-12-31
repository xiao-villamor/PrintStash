"""What counts as an archive, and a download that serves exactly its bytes.

A source file is an archive by its name alone (the scan never opens it). A
download yields exactly the size the scan recorded and refuses a file that
ends early or runs long, so a changed archive is never served as complete.
"""

from __future__ import annotations

import io

import pytest

from app.core.errors import OperationError
from app.modules.ingestion.archive_formats import ArchiveFormat
from app.modules.sources import source_archives


class TestArchiveFormat:
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("kit.zip", ArchiveFormat.ZIP),
            ("parts/kit.7z", ArchiveFormat.SEVEN_ZIP),
            ("KIT.RAR", ArchiveFormat.RAR),
            ("kit.tar.gz", ArchiveFormat.TAR),
            ("kit.tgz", ArchiveFormat.TAR),
        ],
    )
    def test_names_the_format_from_the_file_name(
        self, name: str, expected: ArchiveFormat
    ) -> None:
        assert source_archives.archive_format(name) is expected

    @pytest.mark.parametrize("name", ["model.3mf", "notes.gz", "kit.zip.part"])
    def test_names_no_format_for_another_file(self, name: str) -> None:
        assert source_archives.archive_format(name) is None


class TestReadExactly:
    def test_yields_the_recorded_size(self) -> None:
        payload = b"x" * (source_archives.CHUNK_BYTES + 5)

        chunks = list(source_archives.read_exactly(io.BytesIO(payload), len(payload)))

        assert b"".join(chunks) == payload

    def test_refuses_a_file_that_ends_early(self) -> None:
        with pytest.raises(OperationError, match="source_archive_changed"):
            list(source_archives.read_exactly(io.BytesIO(b"short"), 10))

    def test_refuses_a_file_that_runs_long(self) -> None:
        with pytest.raises(OperationError, match="source_archive_changed"):
            list(source_archives.read_exactly(io.BytesIO(b"longer"), 3))


class TestForgetAbsent:
    def test_needs_exactly_one_kind_of_evidence(self) -> None:
        with pytest.raises(ValueError):
            source_archives.forget_absent(None, 1)  # type: ignore[arg-type]
