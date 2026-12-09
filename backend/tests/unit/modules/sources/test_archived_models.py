"""When an indexed archive is current, and what is read as one."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.modules.sources import archived_models
from app.modules.sources.archived_models import ArchiveSignature
from app.modules.sources.source_archives import MTIME_TOLERANCE_S


def _row(size=100, mtime: float | None = 1000.0, etag: str | None = None):
    return SimpleNamespace(indexed_size=size, indexed_mtime=mtime, indexed_etag=etag)


class TestIndexedAt:
    def test_an_unrecorded_archive_is_not_indexed(self) -> None:
        assert not archived_models.indexed_at(None, ArchiveSignature(100, 1000.0))

    def test_a_resized_archive_is_not_current(self) -> None:
        assert not archived_models.indexed_at(_row(), ArchiveSignature(101, 1000.0))

    def test_a_matching_size_and_time_is_current(self) -> None:
        signature = ArchiveSignature(100, 1000.0 + MTIME_TOLERANCE_S)

        assert archived_models.indexed_at(_row(), signature)

    @pytest.mark.parametrize("recorded", [None, 900.0], ids=["unrecorded", "older"])
    def test_a_modified_archive_is_not_current(self, recorded) -> None:
        signature = ArchiveSignature(100, 1000.0)

        assert not archived_models.indexed_at(_row(mtime=recorded), signature)

    def test_an_archive_with_another_etag_is_not_current(self) -> None:
        signature = ArchiveSignature(100, None, etag="new")

        assert not archived_models.indexed_at(_row(etag="old"), signature)

    def test_a_matching_etag_is_current_without_a_time(self) -> None:
        signature = ArchiveSignature(100, None, etag="same")

        assert archived_models.indexed_at(_row(etag="same"), signature)

    def test_a_signature_without_time_or_etag_is_always_read(self) -> None:
        assert not archived_models.indexed_at(_row(), ArchiveSignature(100, None))


class TestReadArchive:
    def test_refuses_a_key_that_names_no_archive(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="does not name an archive"):
            archived_models.read_archive(tmp_path / "model.3mf", "parts/model.3mf")
