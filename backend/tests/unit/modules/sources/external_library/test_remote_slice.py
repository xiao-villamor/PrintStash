"""How much of one remote page a single Job processes."""

from __future__ import annotations

import pytest

from app.modules.sources.external_library import remote_slice
from app.modules.sources.external_library.remote_slice import take_slice
from app.modules.sources.library_source import (
    LibrarySourceError,
    SourceEntry,
    SourcePage,
)

LIMIT = 10


@pytest.fixture(autouse=True)
def byte_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(remote_slice, "SLICE_MAX_BYTES", LIMIT)


def _page(*entries: tuple[str, int], resumable: bool = True) -> SourcePage:
    return SourcePage(
        tuple(SourceEntry(key, size) for key, size in entries),
        "next-page",
        True,
        1,
        entry_cursors=tuple(key for key, _size in entries) if resumable else (),
    )


class TestTakeSlice:
    def test_a_page_that_fits_exactly_is_taken_whole(self) -> None:
        page = _page(("a.stl", 4), ("b.stl", 6))

        taken = take_slice(page, indexing=False)

        assert taken.page is page
        assert [entry.key for entry in taken.to_read] == ["a.stl", "b.stl"]
        assert taken.bytes_to_read == LIMIT

    def test_a_page_one_byte_over_ends_before_the_object(self) -> None:
        taken = take_slice(
            _page(("a.stl", 4), ("notes.txt", 99), ("b.stl", 7)), indexing=False
        )

        assert (taken.page.complete, taken.page.next_cursor) == (False, "notes.txt")
        assert [entry.key for entry in taken.seen] == ["a.stl", "notes.txt"]
        assert [entry.key for entry in taken.to_read] == ["a.stl"]
        assert "b.stl" in taken.listed_keys

    @pytest.mark.parametrize(
        "page",
        [
            pytest.param(_page(("a.stl", LIMIT + 1)), id="first-object-too-large"),
            pytest.param(
                _page(("a.stl", 4), ("b.stl", 7), resumable=False), id="not-resumable"
            ),
        ],
    )
    def test_a_page_no_slice_could_pass_is_refused(self, page: SourcePage) -> None:
        with pytest.raises(LibrarySourceError, match="remote_scan_slice_byte_limit"):
            take_slice(page, indexing=False)

    @pytest.mark.parametrize(
        ("indexing", "read"),
        [
            pytest.param(True, ["small.zip"], id="indexing"),
            pytest.param(False, [], id="listing"),
        ],
    )
    def test_only_an_archive_that_fits_is_read(
        self, indexing: bool, read: list[str]
    ) -> None:
        taken = take_slice(
            _page(("huge.zip", LIMIT + 1), ("small.zip", 3)), indexing=indexing
        )

        assert [entry.key for entry in taken.to_read] == read
        assert [entry.key for entry in taken.oversized_archives] == ["huge.zip"]
        assert [entry.key for entry in taken.archives] == ["huge.zip", "small.zip"]
